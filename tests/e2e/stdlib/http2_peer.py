"""Test installed HTTP and HTTP/2 clients and servers with independent local peers."""
from contextlib import contextmanager
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest

from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.events import (ConnectionTerminated, DataReceived, PingAckReceived,
                       RequestReceived, ResponseReceived, StreamEnded, StreamReset, TrailersReceived)
from h2.settings import SettingCodes

from http2_engine_peer import PREFACE, exact, frame, receive
from tls_interop import identity, server_process


PAYLOAD = bytes(range(256)) * 4096


def channel(conn, client=False):
    h = H2Connection(config=H2Configuration(client_side=client, header_encoding="utf-8"))
    h.initiate_connection()
    h.update_settings({SettingCodes.INITIAL_WINDOW_SIZE: 16384})
    conn.sendall(h.data_to_send())
    return h


def events(h, conn):
    data = conn.recv(65536)
    if not data:
        raise EOFError("HTTP/2 connection ended early")
    batch = h.receive_data(data)
    for event in batch:
        if isinstance(event, DataReceived):
            h.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
    pending = h.data_to_send()
    if pending:
        conn.sendall(pending)
    return batch


def headers(path, method="GET", scheme="http"):
    return [(":method", method), (":scheme", scheme), (":authority", "localhost"), (":path", path)]


def upload(h, conn, sid, payload, trailer=False):
    offset = 0
    while offset < len(payload):
        size = min(h.local_flow_control_window(sid), h.max_outbound_frame_size, len(payload) - offset)
        if not size:
            yield from events(h, conn)
            continue
        h.send_data(sid, payload[offset:offset + size], end_stream=offset + size == len(payload) and not trailer)
        conn.sendall(h.data_to_send())
        offset += size
    if trailer:
        h.send_headers(sid, [("x-size", str(offset))], end_stream=True)
        conn.sendall(h.data_to_send())


@contextmanager
def secure_server(app, root):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        addr = probe.getsockname()
    with subprocess.Popen([app, "tls", f"{addr[0]}:{addr[1]}", root / "ec.chain", root / "ec.raw"],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            for _ in range(200):
                if proc.poll() is not None:
                    raise AssertionError(proc.communicate())
                try:
                    socket.create_connection(addr, timeout=1).close()
                    break
                except ConnectionRefusedError:
                    time.sleep(0.01)
            yield proc, addr
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def accept(listener, root, protocol):
    conn, _ = listener.accept()
    conn.settimeout(12)
    if protocol:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(root / "ec.chain", root / "ec.raw")
        context.set_alpn_protocols([protocol])
        conn = context.wrap_socket(conn, server_side=True)
    return conn


class HTTP2(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        identity(cls.root, ("ec",))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def client(self, mode, protocol=None):
        env = dict(os.environ, SSL_CERT_FILE=str(self.root / "root.pem"), SSL_CERT_DIR="")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(4)
            listener.settimeout(10)
            scheme = "https" if protocol else "http"
            target = f"{scheme}://127.0.0.1:{listener.getsockname()[1]}"
            with subprocess.Popen([APP, mode, target], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) as proc:
                try:
                    if mode != "blocked":
                        for i in range(2 if mode == "goaway" else 1):
                            with accept(listener, self.root, protocol) as conn:
                                if mode == "goaway" and i == 0:
                                    self.refuse(conn)
                                elif protocol == "http/1.1":
                                    self.http1(conn, mode)
                                elif mode == "ping":
                                    self.pings(conn)
                                else:
                                    self.respond(conn, mode, scheme)
                    out, err = proc.communicate(timeout=12)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=5)
                    if proc.returncode != 0:
                        stdout, stderr = proc.communicate()
                        raise AssertionError((mode, proc.returncode, stdout[:200], stderr[:300]))
                self.assertEqual(err, b"")
                return out.decode().splitlines()

    def refuse(self, conn):
        h = channel(conn)
        while True:
            for event in events(h, conn):
                if isinstance(event, StreamEnded):
                    h.close_connection(last_stream_id=0)
                    conn.sendall(h.data_to_send())
                    return

    def http1(self, conn, mode):
        if mode == "forced":
            self.assertIsNone(conn.selected_alpn_protocol())
            self.assertEqual(conn.recv(30), b"")
            return
        self.assertEqual(conn.selected_alpn_protocol(), "http/1.1")
        request = b""
        while b"\r\n\r\n" not in request:
            part = conn.recv(1024)
            self.assertTrue(part)
            request += part
        self.assertTrue(request.startswith(b"GET /fast HTTP/1.1\r\n"))
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nConnection: close\r\n\r\nold")

    def pings(self, conn):
        self.assertEqual(exact(conn, len(PREFACE)), PREFACE)
        self.assertEqual(receive(conn)[:3], (4, 0, 0))
        conn.sendall(frame(4) + frame(4, 1))
        tokens = set()
        while len(tokens) < 2:
            kind, flags, sid, data = receive(conn)
            if kind == 4:
                self.assertEqual((flags, data), (1, b""))
                continue
            self.assertEqual((kind, flags, sid, len(data)), (6, 0, 0, 8))
            self.assertNotIn(data, tokens)
            tokens.add(data)
            wrong = bytes([data[0] ^ 1]) + data[1:]
            conn.sendall(frame(6, 1, data=wrong))
            # The reader may acknowledge SETTINGS while ping is pending.
            conn.settimeout(0.05)
            while True:
                try:
                    header = conn.recv(9)
                except socket.timeout:
                    break
                self.assertTrue(header)
                self.assertEqual(header + exact(conn, 9 - len(header)), frame(4, 1))
            conn.settimeout(4)
            conn.sendall(frame(6, 1, data=data))
        self.assertEqual(receive(conn), (7, 0, 0, bytes(8)))

    def respond(self, conn, mode, scheme):
        h = channel(conn)
        requests = {}
        completed = []
        expected = 100 if mode == "many" else 2 if mode in ("reuse", "cancel") else 1
        buf = bytearray()
        answered = False
        cancelled = False
        while True:
            try:
                batch = events(h, conn)
            except (EOFError, ConnectionResetError):
                self.assertTrue(answered or (mode == "timeout" and cancelled))
                break
            for event in batch:
                if isinstance(event, RequestReceived):
                    fields = dict(event.headers)
                    self.assertEqual(fields[":scheme"], scheme)
                    self.assertTrue(fields[":authority"].startswith("127.0.0.1:"))
                    requests[event.stream_id] = fields[":path"]
                    if mode in ("upload", "reject"):
                        self.assertEqual(fields["expect"], "100-continue")
                        self.assertEqual(fields[":method"], "POST")
                        self.assertEqual(fields["x-test"], "request")
                        self.assertEqual(int(fields["content-length"]), len(PAYLOAD))
                        if mode == "reject":
                            h.send_headers(event.stream_id, [(":status", "417")], end_stream=True)
                            answered = True
                        else:
                            h.send_headers(event.stream_id, [(":status", "100")])
                        conn.sendall(h.data_to_send())
                elif isinstance(event, DataReceived):
                    buf += event.data
                elif isinstance(event, StreamReset):
                    self.assertEqual(event.error_code, 8)
                    cancelled = True
                    if mode == "reject":
                        self.assertFalse(buf)
                elif isinstance(event, StreamEnded):
                    sid = event.stream_id
                    path = requests[sid]
                    completed.append(sid)
                    if mode == "reject":
                        self.assertFalse(buf)
                        continue
                    if mode == "timeout" or path == "/hold":
                        continue
                    if mode == "many" and len(completed) < expected:
                        continue
                    if mode == "upload":
                        self.assertEqual(buf, PAYLOAD)
                        h.send_headers(sid, [(":status", "201")])
                        for other in upload(h, conn, sid, PAYLOAD, trailer=True):
                            self.assertNotIsInstance(other, (StreamReset, ConnectionTerminated))
                    else:
                        for key in (reversed(completed) if mode == "many" else [sid]):
                            fields = [(":status", "200"), ("x-test", "ok")]
                            if mode == "limit":
                                fields.append(("x-too-long", "x" * 400))
                            h.send_headers(key, fields)
                            h.send_data(key, requests[key].encode())
                            h.send_headers(key, [("x-end", "done")], end_stream=True)
                        conn.sendall(h.data_to_send())
                    answered = True
                elif isinstance(event, ConnectionTerminated):
                    self.assertEqual(event.error_code, 9 if mode == "limit" else 0)
                    self.assertEqual(len(requests), expected)
                    if mode in ("cancel", "timeout"):
                        self.assertTrue(cancelled)
                    return
        self.assertEqual(len(requests), expected)

    def test_client(self):
        success = "HTTP/2.0|200|/fast|done"
        for mode, expected in [
            ("blocked", ["Http2Error.connectError"]),
            ("ping", ["pong pong Http2Error.streamClosed"]),
            ("forced", [success]), ("reuse", [success, "HTTP/2.0|200|/slow|done"]),
            ("cancel", ["HttpError.timeout", success]), ("timeout", ["HttpError.timeout"]),
            ("upload", ["HTTP/2.0 201 1048576 1048576"]), ("reject", ["HTTP/2.0 417 0 "]),
            ("goaway", [success]), ("many", ["100 responses"]),
            ("limit", ["Http2Error.compressionError"]),
        ]:
            with self.subTest(mode=mode):
                self.assertEqual(self.client(mode), expected)

    def test_delayed_body_length(self):
        # Let the handler finish on one stream while another request is
        # still missing its declared body. The second stream must remain
        # usable after each protocol error.
        with server_process([APP, "config", "127.0.0.1:0"]) as (_, addr), self.connect(addr, False) as conn:
            h = channel(conn, client=True)
            for size, chunks, valid in [(1, [b"test", b"test"], False), (5, [b"ab", b"cd"], False),
                                        (4, [b"ab", b"cd"], True)]:
                sid = h.get_next_available_stream_id()
                h.send_headers(sid, headers("/fast", "POST") + [("content-length", str(size))])
                other = h.get_next_available_stream_id()
                h.send_headers(other, headers("/slow"), end_stream=True)
                conn.sendall(h.data_to_send())
                done = False
                while not done:
                    for event in events(h, conn):
                        self.assertNotIsInstance(event, (ConnectionTerminated, StreamReset))
                        if isinstance(event, (ResponseReceived, DataReceived, StreamEnded)):
                            self.assertEqual(event.stream_id, other, "premature success before request body")
                            if isinstance(event, StreamEnded):
                                done = True
                for i, data in enumerate(chunks):
                    h.send_data(sid, data, end_stream=i == len(chunks) - 1)
                conn.sendall(h.data_to_send())
                done = False
                reply = bytearray()
                while not done:
                    for event in events(h, conn):
                        self.assertNotIsInstance(event, ConnectionTerminated)
                        if isinstance(event, (ResponseReceived, DataReceived, StreamEnded, StreamReset)):
                            self.assertEqual(event.stream_id, sid)
                            self.assertEqual(isinstance(event, StreamReset), not valid)
                        if isinstance(event, StreamReset):
                            self.assertEqual(event.error_code, 1)  # PROTOCOL_ERROR
                            done = True
                        elif isinstance(event, ResponseReceived):
                            self.assertEqual(dict(event.headers)[":status"], "200")
                        elif isinstance(event, DataReceived):
                            reply += event.data
                        elif isinstance(event, StreamEnded):
                            self.assertEqual(reply, b"answer:/fast")
                            done = True

    def test_pending_stream_error(self):
        with server_process([APP, "config", "127.0.0.1:0"]) as (_, addr), self.connect(addr, False) as conn:
            h = channel(conn, client=True)
            h.send_headers(1, headers("/fast"))
            h.send_headers(3, headers("/slow"), end_stream=True)
            conn.sendall(h.data_to_send())
            while True:
                for event in events(h, conn):
                    self.assertNotIsInstance(event, (ConnectionTerminated, StreamReset))
                    if isinstance(event, (ResponseReceived, DataReceived, StreamEnded)):
                        self.assertEqual(event.stream_id, 3)
                    if isinstance(event, StreamEnded):
                        conn.sendall(frame(8, stream=1, data=bytes(4)))
                        reset = receive(conn)
                        self.assertEqual(reset, (3, 0, 1, bytes.fromhex("00000001")))
                        return

    def test_request_body_timeout(self):
        with server_process([APP, "read-timeout", "127.0.0.1:0"]) as (_, addr), self.connect(addr, False) as conn:
            h = channel(conn, client=True)
            request = headers("/fast", "POST") + [("content-length", "2")]
            h.send_headers(1, request)
            h.send_data(1, b"x")
            conn.sendall(h.data_to_send())
            reset = False
            while not reset:
                for event in events(h, conn):
                    self.assertNotIsInstance(event, (ConnectionTerminated, ResponseReceived, StreamEnded))
                    if isinstance(event, StreamReset):
                        self.assertEqual((event.stream_id, event.error_code), (1, 8))
                        reset = True
            h.send_headers(3, request)
            h.send_data(3, b"xy", end_stream=True)
            conn.sendall(h.data_to_send())
            reply = bytearray()
            while True:
                for event in events(h, conn):
                    self.assertNotIsInstance(event, (ConnectionTerminated, StreamReset))
                    if isinstance(event, DataReceived):
                        reply += event.data
                    elif isinstance(event, StreamEnded):
                        self.assertEqual((event.stream_id, reply), (3, b"answer:/fast"))
                        return

    def test_server(self):
        for mode in ("serve", "config", "tls"):
            secure = mode == "tls"
            service = secure_server(APP, self.root) if secure else server_process([APP, mode, "127.0.0.1:0"])
            with self.subTest(mode=mode), service as (proc, addr):
                with self.connect(addr, secure, "http/1.1") as sock:
                    # Split a prefix that could start either protocol.
                    sock.sendall(b"P")
                    sock.sendall(b"OST /fast HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
                    self.assertIn(b"answer:/fast", sock.makefile("rb").read())
                with self.connect(addr, secure) as sock:
                    h = channel(sock, client=True)
                    self.concurrent(h, sock, secure, mode == "config")
                    self.body_limits(h, sock, secure)
                    self.continuations(h, sock, secure)
                    self.transfer(h, sock, secure)
                with self.connect(addr, secure) as sock:
                    self.drain(sock, secure)
                self.assertEqual(proc.communicate(timeout=8), (b"", b""))
                self.assertEqual(proc.returncode, 0)

    def connect(self, addr, secure, protocol="h2"):
        sock = socket.create_connection(addr, timeout=12)
        if not secure:
            return sock
        ctx = ssl.create_default_context(cafile=str(self.root / "root.pem"))
        ctx.set_alpn_protocols([protocol])
        sock = ctx.wrap_socket(sock, server_hostname="localhost")
        self.assertEqual(sock.selected_alpn_protocol(), protocol)
        return sock

    def concurrent(self, h, conn, secure, custom):
        scheme = "https" if secure else "http"
        h.ping(b"12345678")
        ids = {}
        payloads = {}
        for i in range(100):
            sid = h.get_next_available_stream_id()
            # Hold the echo upload open until a different stream finishes.
            # A serialized server will time out regardless of machine speed.
            path = "/echo" if i == 0 else f"/fast?i={i}"
            ids[sid] = path
            payloads[sid] = bytearray()
            request = headers(path, "POST" if i == 0 else "GET", scheme)
            h.send_headers(sid, request + [("cookie", "id=7"), ("cookie", "v=1")], end_stream=i != 0)
        conn.sendall(h.data_to_send())
        done = []
        acknowledged = False
        while len(done) < len(ids) or not acknowledged:
            for event in events(h, conn):
                if isinstance(event, PingAckReceived):
                    self.assertEqual(event.ping_data, b"12345678")
                    acknowledged = True
                elif isinstance(event, ResponseReceived):
                    fields = dict(event.headers)
                    self.assertEqual(fields[":status"], "201" if event.stream_id == 1 else "200")
                    self.assertEqual(fields["x-cookie"], "id=7; v=1")
                    self.assertEqual(fields["x-host"], "localhost")
                    self.assertEqual(fields["x-protocol"], "HTTP/2.0")
                    self.assertNotIn("connection", fields)
                    self.assertNotIn("transfer-encoding", fields)
                elif isinstance(event, DataReceived):
                    payloads[event.stream_id] += event.data
                elif isinstance(event, StreamEnded):
                    if not done:
                        self.assertNotEqual(event.stream_id, 1)
                        h.send_data(1, b"answer:/echo", end_stream=True)
                        conn.sendall(h.data_to_send())
                    done.append(event.stream_id)
                elif isinstance(event, (ConnectionTerminated, StreamReset)):
                    self.fail(str(event))
        self.assertCountEqual(done, ids.keys())
        for k, path in ids.items():
            self.assertEqual(payloads[k], b"answer:" + path.encode())
        self.assertEqual(h.remote_settings.max_concurrent_streams, 125 if custom else 250)
        self.assertEqual(h.remote_settings.max_frame_size, 16384 if custom else 1048576)

    def body_limits(self, h, conn, secure):
        head = headers("/limited", "POST", "https" if secure else "http")
        expected = {}
        for payload, status, body in [(b"12345", "413", b"HttpError.bodyTooLarge\n"),
                                      (b"abcd", "200", b"abcd")]:
            sid = h.get_next_available_stream_id()
            h.send_headers(sid, head)
            h.send_data(sid, payload, end_stream=True)
            expected[sid] = (status, body)
        conn.sendall(h.data_to_send())
        replies = {}
        data = {sid: bytearray() for sid in expected}
        while expected:
            for event in events(h, conn):
                if isinstance(event, ResponseReceived):
                    fields = dict(event.headers)
                    self.assertNotIn("connection", fields)
                    replies[event.stream_id] = fields[":status"]
                elif isinstance(event, DataReceived):
                    data[event.stream_id] += event.data
                elif isinstance(event, StreamEnded):
                    sid = event.stream_id
                    self.assertEqual((replies[sid], data[sid]), expected.pop(sid))
                elif isinstance(event, (StreamReset, ConnectionTerminated)):
                    self.fail(str(event))

    def continuations(self, h, conn, secure):
        sid = h.get_next_available_stream_id()
        h.send_headers(sid, headers("/large", scheme="https" if secure else "http"), end_stream=True)
        conn.sendall(h.data_to_send())
        large = None
        while True:
            for event in events(h, conn):
                if isinstance(event, ResponseReceived):
                    large = dict(event.headers).get("x-long")
                if isinstance(event, StreamEnded):
                    self.assertEqual(large, "abcdef0123456789" * 2048)
                    return
                self.assertNotIsInstance(event, (StreamReset, ConnectionTerminated))

    def transfer(self, h, conn, secure):
        sid = h.get_next_available_stream_id()
        head = headers("/echo", "POST", "https" if secure else "http")
        h.send_headers(sid, head + [("content-length", str(len(PAYLOAD)))])
        for event in upload(h, conn, sid, PAYLOAD):
            self.assertNotIsInstance(event, (StreamReset, ConnectionTerminated))
        received = bytearray()
        size = -1
        status = None
        while True:
            for event in events(h, conn):
                if isinstance(event, ResponseReceived):
                    status = dict(event.headers)[":status"]
                elif isinstance(event, DataReceived):
                    received += event.data
                elif isinstance(event, TrailersReceived):
                    size = int(dict(event.headers)["x-size"])
                elif isinstance(event, StreamEnded):
                    self.assertEqual(status, "201")
                    self.assertEqual(size, len(PAYLOAD))
                    self.assertEqual(received, PAYLOAD)
                    return
                elif isinstance(event, (ConnectionTerminated, StreamReset)):
                    self.fail(str(event))

    def drain(self, sock, secure):
        h = channel(sock, client=True)
        # Finish the handshake before switching to a raw reader. The
        # Python state machine stops consuming frames after the first
        # GOAWAY, before the final response on an existing stream.
        while h.remote_settings.max_concurrent_streams >= 1000:
            events(h, sock)
        h.send_headers(1, headers("/stop", scheme="https" if secure else "http"), end_stream=True)
        sock.sendall(h.data_to_send())
        away = []
        data = b""
        ended = False
        while len(away) < 2 or not ended:
            kind, flags, sid, content = receive(sock)
            if kind == 7:
                self.assertEqual(content[4:8], bytes(4))
                away.append(int.from_bytes(content[:4], "big"))
            if kind == 0:
                self.assertEqual(sid, 1)
                data += content
                ended = flags & 1
        self.assertEqual(away, [(1 << 31) - 1, 1])
        self.assertEqual(data, b"drained")

    def test_negotiation(self):
        for mode, protocol, expected in [
            ("auto", "http/1.1", ["HTTP/1.1|200|old|"]),
            ("forced", "http/1.1", ["HttpError.protocolError"]),
            ("auto", "h2", ["HTTP/2.0|200|/fast|done"]),
            ("ping", "h2", ["pong pong Http2Error.streamClosed"]),
            ("reuse", "h2", ["HTTP/2.0|200|/fast|done", "HTTP/2.0|200|/slow|done"]),
            ("upload", "h2", ["HTTP/2.0 201 1048576 1048576"]),
        ]:
            with self.subTest(mode=mode, protocol=protocol):
                self.assertEqual(self.client(mode, protocol), expected)


if __name__ == "__main__":
    APP = sys.argv.pop(1)
    unittest.main()
