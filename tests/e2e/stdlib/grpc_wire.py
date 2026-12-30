"""Drive Run's gRPC transport with individual HTTP/2 frames over loopback."""
from contextlib import contextmanager
import socket
import struct
import subprocess
import sys
import unittest

from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.events import (
    DataReceived, RequestReceived, ResponseReceived, StreamEnded,
    StreamReset, TrailersReceived,
)
from h2.settings import SettingCodes

from http2_engine_peer import frame, receive
from tls_interop import server_process


def envelope(payload, compressed=0):
    return struct.pack(">BI", compressed, len(payload)) + payload


def send(sock, conn):
    pending = conn.data_to_send()
    if pending:
        sock.sendall(pending)


def read(sock, conn, until=(StreamEnded, StreamReset)):
    headers = []
    data = bytearray()
    while True:
        raw = sock.recv(65536)
        if not raw:
            raise AssertionError(("unexpected connection close", headers, len(data)))
        for event in conn.receive_data(raw):
            if isinstance(event, (RequestReceived, ResponseReceived, TrailersReceived)):
                headers.extend(event.headers)
            if isinstance(event, DataReceived):
                data.extend(event.data)
                conn.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
            if isinstance(event, until):
                # A coalesced SETTINGS and request must be acknowledged
                # even when the test intentionally withholds a response.
                if isinstance(event, StreamEnded) and not conn.config.client_side:
                    send(sock, conn)
                return event, headers, bytes(data)
        send(sock, conn)


def start(sock, client, settings=None):
    sock.settimeout(5)
    conn = H2Connection(config=H2Configuration(client_side=client, header_encoding="utf-8"))
    conn.initiate_connection()
    if settings:
        conn.update_settings(settings)
    send(sock, conn)
    return conn


HEAD = [(":status", "200"), ("content-type", "application/grpc+proto")]
OK = [("grpc-status", "0")]
REQUEST = [(":method", "POST"), (":scheme", "http"), (":path", "/test.Echo/Unary"),
           (":authority", "localhost"), ("content-type", "application/grpc"), ("te", "trailers")]


class Server(unittest.TestCase):
    def request(self, data, extra=(), replace=None, status=200, code=0, result=b"", end=True, window=None):
        fields = [(key, (replace or {}).get(key, value)) for key, value in REQUEST]
        fields = [(k, v) for k, v in fields if v is not None] + list(extra)
        with server_process([SERVER, "serve"]) as (proc, addr), socket.create_connection(addr, timeout=3) as sock:
            settings = None if window is None else {SettingCodes.INITIAL_WINDOW_SIZE: window}
            conn = start(sock, True, settings)
            conn.send_headers(1, fields)
            conn.send_data(1, data, end_stream=end)
            send(sock, conn)
            event, headers, payload = read(sock, conn)
            self.assertIsInstance(event, StreamEnded, headers)
            self.assertEqual(event.stream_id, 1)
            self.assertEqual(dict(headers).get(":status"), str(status), headers)
            self.assertEqual(dict(headers).get("grpc-status"), str(code), headers)
            self.assertEqual(payload, result)
            self.assertIsNone(proc.poll())
            return dict(headers)

    def test_payload(self):
        data = envelope(b"\0\xff\x01")
        for content in ("application/grpc", "application/grpc+proto", "application/grpc+json; charset=utf-8"):
            with self.subTest(content=content):
                self.request(data, replace={"content-type": content}, result=data)
        for content in (None, "text/plain", "application/grpc-web", "application/grpc+"):
            with self.subTest(content=content):
                self.request(data, replace={"content-type": content}, status=415, code=13)
        self.request(data, replace={"te": None}, code=13)
        self.request(data, replace={":method": "GET"}, code=13)
        self.request(data, replace={":path": "/test.Echo/Missing"}, code=12)
        self.request(data, extra=[("bad-bin", "!?")], code=3)
        self.request(data, extra=[("ok-bin", "AQ==,Ag,Aw==")], result=data)
        self.request(envelope(b"3"), replace={":path": "/test.Echo/Status"}, code=3)
        self.request(envelope(b"x", 1), extra=[("grpc-encoding", "unknown")], code=12)
        self.request(struct.pack(">BI", 0, 4194305), code=8)
        for bad in (b"", data * 2, data[:4], data[:-1], envelope(b"x", 1), envelope(b"", 2)):
            with self.subTest(bad=bad):
                self.request(bad, code=13)

    def test_timeout(self):
        for timeout in ("-1m", "100000000m", "3s", "12", "1", "xH", "1.5S"):
            with self.subTest(timeout=timeout):
                self.request(envelope(b"x"), extra=[("grpc-timeout", timeout)], code=3)
        self.request(envelope(b"x"), extra=[("grpc-timeout", "0n")], code=4)
        self.request(envelope(b"x"), extra=[("grpc-timeout", "1S")] * 2, code=3)

    def test_blocked_read(self):
        # Do not close the upload. A conforming server enforces its own
        # deadline without waiting for the peer to cancel the stream.
        self.request(b"\0", extra=[("grpc-timeout", "100m")], code=4, end=False)

    def test_blocked_write(self):
        # A zero stream window stalls DATA, but not final status HEADERS.
        self.request(envelope(b"x"), extra=[("grpc-timeout", "100m")], code=4, window=0)

    def test_early_reply_with_delayed_close(self):
        # A handler can reply after reading the message while closeSend's
        # empty DATA is still in flight. Hold that frame back until the
        # server has released its stream to make the ordering deterministic.
        with server_process([SERVER, "serve"]) as (proc, addr), socket.create_connection(addr, timeout=3) as sock:
            conn = start(sock, True)
            headers = [(k, "/test.Echo/Metadata" if k == ":path" else v) for k, v in REQUEST]
            conn.send_headers(1, headers + [("test-id", "start"), ("test-id", "next"), ("test-bin", "AH+A/w==")])
            conn.send_data(1, envelope(b"first"))
            # Keep a second call active across the early reply.
            conn.send_headers(3, REQUEST)
            send(sock, conn)
            event, fields, body = read(sock, conn, until=(StreamReset,))
            self.assertEqual((event.stream_id, event.error_code), (1, 0))
            self.assertEqual(body, envelope(b"first"))
            self.assertEqual(dict(fields).get("done"), "ok")
            self.assertEqual(dict(fields).get("grpc-status"), "0")
            sock.sendall(frame(0, 1, 1) + frame(6, data=b"complete"))
            self.assertEqual(receive(sock), (6, 1, 0, b"complete"))
            for sid, payload in ((3, b"neighbor"), (5, b"next")):
                if sid == 5:
                    conn.send_headers(sid, REQUEST)
                conn.send_data(sid, envelope(payload), end_stream=True)
                send(sock, conn)
                event, fields, body = read(sock, conn)
                self.assertIsInstance(event, StreamEnded)
                self.assertEqual((event.stream_id, body, dict(fields).get("grpc-status")), (sid, envelope(payload), "0"))
            self.assertIsNone(proc.poll())


@contextmanager
def connected(mode):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.settimeout(6)
        listener.listen()
        target = f"127.0.0.1:{listener.getsockname()[1]}"
        with subprocess.Popen([CLIENT, target, mode], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                with listener.accept()[0] as sock:
                    yield target, proc, sock, listener
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)


@contextmanager
def serving(mode):
    with connected(mode) as (target, proc, sock, listener):
        conn = start(sock, False)
        event, fields, body = read(sock, conn)
        if not isinstance(event, StreamEnded) or event.stream_id != 1:
            raise AssertionError(event)
        yield target, proc, sock, conn, fields, body, listener


def reply(sock, conn, head=HEAD, data=None, trailers=OK):
    conn.send_headers(1, head, end_stream=data is None)
    if data is not None:
        # Chop the prefix and payload into distinct DATA frames.
        for b in data:
            conn.send_data(1, bytes([b]))
        if trailers:
            conn.send_headers(1, trailers, end_stream=True)
        else:
            conn.send_data(1, b"", end_stream=True)
    send(sock, conn)


class Client(unittest.TestCase):
    def lines(self, proc):
        out, err = proc.communicate(timeout=7)
        self.assertEqual((proc.returncode, err), (0, b""), out[:200])
        return out.decode().splitlines()

    def case(self, **kwargs):
        with serving("wire") as (target, proc, sock, conn, headers, body, _):
            self.assertEqual(body, envelope(b"wire"))
            fields = dict(headers)
            timeout = fields.pop("grpc-timeout")
            self.assertRegex(timeout, r"^\d{1,8}[numSMH]$")
            units = dict(n=1e-9, u=1e-6, m=1e-3, S=1, M=60, H=3600)
            duration = int(timeout[:-1]) * units[timeout[-1]]
            self.assertTrue(0 < duration <= 8.001, duration)
            expected = dict(REQUEST)
            expected[":authority"] = target
            expected["grpc-accept-encoding"] = "identity"
            self.assertRegex(fields.pop("user-agent"), r"^run-grpc/\d+(\.\d+)*$")
            self.assertEqual(fields, expected)
            self.assertEqual(len(headers), len(fields) + 2)
            reply(sock, conn, **kwargs)
            result, = self.lines(proc)
            return result

    def test_good(self):
        for value in (b"", b"\xff\0", b"regular reply"):
            self.assertEqual(self.case(data=envelope(value)), "ok " + value.hex())
        self.assertEqual(self.case(head=HEAD + [("grpc-status", "5"), ("grpc-message", "%ce%bb%25%0A%xx")]),
                         "error 5 " + "λ%\n%xx".encode().hex())
        with serving("details") as (_, proc, sock, conn, _, body, _):
            self.assertEqual(body, envelope(b"details"))
            reply(sock, conn, HEAD + [("grpc-status", "3"), ("grpc-message", "invalid"),
                                      ("grpc-status-details-bin", "AQID/w==")])
            self.assertEqual(self.lines(proc), ["error 3 " + b"invalid".hex(), "010203ff"])

    def test_protocol(self):
        packet = envelope(b"hello")
        for kwargs, code in [
            (dict(head=HEAD), 13),
            (dict(head=HEAD + OK), 13),
            (dict(head=[(":status", "200"), ("content-type", "application/text")], data=packet), 13),
            (dict(data=packet, trailers=[]), 13),
            (dict(data=packet, trailers=OK * 2), 13),
            (dict(data=packet, trailers=[("grpc-status", "2z")]), 13),
            (dict(data=packet, trailers=[("grpc-status", "17")]), 2),
            (dict(data=packet, trailers=[("grpc-status", "14")]), 14),
            (dict(data=packet, trailers=OK + [("bad-bin", "!")]), 13),
            (dict(data=packet * 2), 13),
            (dict(data=packet[:-1]), 13),
            (dict(data=packet[:4]), 13),
            (dict(data=envelope(b"", 2)), 13),
            (dict(data=envelope(b"", 1)), 13),
            (dict(data=envelope(b"", 1), head=HEAD + [("grpc-encoding", "bogus")]), 12),
            (dict(data=struct.pack(">BI", 0, 4194305)), 8),
        ]:
            with self.subTest(kwargs=kwargs):
                result = self.case(**kwargs)
                self.assertTrue(result.startswith(f"error {code} "), result)

    def test_http_fallback(self):
        for http, expected in [(400, 13), (401, 16), (403, 7), (404, 12), (429, 14),
                               (502, 14), (503, 14), (504, 14), (500, 2)]:
            with self.subTest(http=http):
                line = self.case(head=[(":status", str(http))])
                self.assertEqual(line, f"error {expected} " + f"HTTP status {http}".encode().hex())

    def test_reset(self):
        for rst, expected in [(7, 14), (8, 1), (11, 8), (12, 7), (2, 13)]:
            with self.subTest(rst=rst), serving("wire") as (_, proc, sock, conn, _, _, _):
                conn.reset_stream(1, rst)
                send(sock, conn)
                result, = self.lines(proc)
                self.assertTrue(result.startswith(f"error {expected} "), result)

    def test_cancellation(self):
        for mode, code in (("cancel", 1), ("deadline", 4)):
            with self.subTest(mode=mode), serving(mode) as (_, proc, sock, conn, _, body, _):
                self.assertEqual(body, envelope(mode.encode()))
                event, _, _ = read(sock, conn, (StreamReset,))
                self.assertEqual((event.stream_id, event.error_code), (1, 8))
                result, = self.lines(proc)
                self.assertTrue(result.startswith(f"error {code} "), result)

    def test_handshake_cancellation(self):
        for mode, codes in (("cancelTls", [1]), ("closeTls", [14, 14])):
            with self.subTest(mode=mode), connected(mode) as (_, proc, sock, _):
                # Read the first ClientHello octet and never respond. Both
                # operations must interrupt the 3 s handshake timeout.
                sock.settimeout(2)
                self.assertEqual(sock.recv(1), b"\x16")
                out, err = proc.communicate(timeout=2)
                self.assertEqual((proc.returncode, err), (0, b""))
                self.assertEqual([int(line.split()[1]) for line in out.splitlines()], codes)

    def test_late_settings_ack(self):
        with connected("delayedAck") as (_, proc, sock, _):
            conn = start(sock, False)
            ended = []
            reset = []
            body = {}
            while 3 not in ended:
                raw = sock.recv(65536)
                self.assertTrue(raw, "connection closed before the second RPC")
                for event in conn.receive_data(raw):
                    if isinstance(event, DataReceived):
                        body.setdefault(event.stream_id, bytearray()).extend(event.data)
                    if isinstance(event, StreamEnded):
                        ended.append(event.stream_id)
                    if isinstance(event, StreamReset):
                        reset.append((event.stream_id, event.error_code))
                # Keep SETTINGS outstanding past the first call's deadline.
                if reset:
                    send(sock, conn)
            self.assertEqual(ended, [1, 3])
            self.assertEqual(reset, [(1, 8)])
            self.assertEqual(body, {1: envelope(b"deadline"), 3: envelope(b"next")})
            conn.send_headers(3, HEAD)
            conn.send_data(3, body[3])
            conn.send_headers(3, OK, end_stream=True)
            send(sock, conn)
            first, second = self.lines(proc)
            self.assertTrue(first.startswith("error 4 "), first)
            self.assertEqual(second, "ok 6e657874")

    def test_reconnect(self):
        with serving("reconnect") as (_, proc, sock, _, _, body, listener):
            self.assertEqual(body, envelope(b"one"))
            sock.close()
            with listener.accept()[0] as second:
                conn = start(second, False)
                event, _, body = read(second, conn)
                self.assertIsInstance(event, StreamEnded)
                self.assertEqual(body, envelope(b"two"))
                reply(second, conn, data=body)
                lost, ok = self.lines(proc)
                self.assertTrue(lost.startswith("error 14 "), lost)
                self.assertEqual(ok, "ok 74776f")

    def test_metadata_limit(self):
        with serving("headers") as (_, proc, sock, conn, _, body, _):
            self.assertEqual(body, envelope(b"short"))
            reply(sock, conn, data=body)
            self.assertEqual(self.lines(proc), ["error 8 " + b"GrpcError.headerListTooLarge".hex(), "ok 73686f7274"])


class Native(unittest.TestCase):
    def test_two_native_peers(self):
        with server_process([SERVER, "serve"]) as (proc, (host, port)):
            for op, expected in [
                ("unary", ["ok 68656c6c6f", "ok "]),
                ("streams", ["received 1000", "joined 290 0,1, 98,99,", "duplex 64"]),
                ("metadata", ["error 9 " + b"send after closeSend".hex(), "a,b 01ff00 0", "first", "ok 7f0080"]),
                ("many", ["concurrent 64"]),
            ]:
                with self.subTest(op=op):
                    result = subprocess.run([CLIENT, f"{host}:{port}", op], capture_output=True, timeout=15)
                    self.assertEqual((result.returncode, result.stderr), (0, b""))
                    self.assertEqual(result.stdout.decode().splitlines(), expected)
                    self.assertIsNone(proc.poll())


if __name__ == "__main__":
    CLIENT = sys.argv.pop(1)
    SERVER = sys.argv.pop(1)
    unittest.main()
