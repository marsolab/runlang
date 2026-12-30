"""HTTP/2 connection-level tests using a wire peer independent of the SDK."""
from contextlib import contextmanager
import socket
import struct
import subprocess
import sys
import time
import unittest

import hpack

from tls_interop import server_process


PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"


def u32(value):
    return struct.pack(">I", value)


def setting(key, value):
    return struct.pack(">HI", key, value)


def frame(kind, flags=0, stream=0, data=b""):
    return len(data).to_bytes(3, "big") + struct.pack(">BBI", kind, flags, stream) + data


def exact(conn, size):
    data = bytearray()
    while len(data) < size:
        chunk = conn.recv(size - len(data))
        if not chunk:
            raise EOFError((size, len(data)))
        data += chunk
    return bytes(data)


def receive(conn):
    header = exact(conn, 9)
    size = int.from_bytes(header[:3], "big")
    assert size <= 16384, size
    return (*struct.unpack(">BBI", header[3:]), exact(conn, size))


def block(path=b"/echo", extra=()):
    fields = [(b":method", b"POST"), (b":scheme", b"http"), (b":authority", b"localhost"), (b":path", path)]
    return hpack.Encoder().encode([*fields, *extra])


@contextmanager
def server():
    with server_process([APP, "1"]) as (proc, addr):
        try:
            with socket.create_connection(addr, timeout=5) as conn:
                yield conn
        finally:
            stdout, stderr = proc.communicate(timeout=8)
            if proc.returncode or stderr:
                raise AssertionError((proc.returncode, stdout, stderr[:500]))


@contextmanager
def peer(options=b"", ack=True):
    with server() as sock:
        sock.sendall(PREFACE + frame(4, data=options))
        assert receive(sock)[:3] == (4, 0, 0)
        assert receive(sock) == (4, 1, 0, b"")
        if ack:
            sock.sendall(frame(4, 1))
        yield sock


class Connection(unittest.TestCase):
    def test_local_transfers(self):
        with server_process([APP, "1"]) as (proc, (host, port)):
            result = subprocess.run([APP, "client", f"{host}:{port}"], capture_output=True, timeout=15)
            self.assertEqual((result.returncode, result.stderr), (0, b""))
            self.assertEqual(result.stdout, b"200 a=b; x=y 225006 225006\n/slow:\nHttp2Error.streamClosed\n")
            self.assertEqual(proc.communicate(timeout=4), (b"", b""))
            self.assertEqual(proc.returncode, 0)

    def test_connection_errors(self):
        for wire, code in [
            (frame(4, 1), 1), (frame(6, data=b"01234567"), 1), (frame(4, stream=1), 1),
            (frame(4, data=b"x"), 6), (frame(4, 1, data=setting(1, 2)), 6),
            (frame(4, data=setting(2, 2)), 1), (frame(4, data=setting(4, 1 << 31)), 3),
            (frame(4, data=setting(5, 400)), 1), (frame(4, data=setting(5, 1 << 24)), 1),
        ]:
            with self.subTest(wire=wire), server() as sock:
                sock.sendall(PREFACE + wire)
                self.assertEqual(receive(sock)[:3], (4, 0, 0))
                self.assertEqual(receive(sock), (7, 0, 0, u32(0) + u32(code)))
        for wire, code in [
            (frame(8, data=u32(0)), 1), (frame(8, data=u32((1 << 31) - 1)), 3),
            (frame(8, stream=1, data=u32(1)), 1), (frame(8, data=b"x"), 6),
            (frame(0, 0, 1), 1), (frame(3, 0, 1, u32(8)), 1), (frame(1, 5, 2, block()), 1),
            (frame(5, 4, 1, u32(2)), 1), (frame(0, 0), 1), (frame(6, 0, 1, bytes(8)), 1),
            (frame(7, 0, 0, bytes(7)), 6), (frame(6, data=b"seven!?"), 6),
            (frame(3, 0, 1, bytes(3)), 6), (frame(1, 12, 1, b"\x10"), 1),
            (frame(1, 36, 1, bytes(3)), 6), (frame(9, 4, 1, block()), 1),
            (frame(1, 0, 1, b"") + frame(6, data=bytes(8)), 1),
            (frame(1, 0, 1, b"") + frame(9, 4, 3, block()), 1),
            (frame(1, 4, 1, b"\x80"), 9), (frame(1, 4, 1, b"\x82" * 400), 9),
            (frame(1, 4, 1, bytes(16385))[:9], 6),
            (frame(4, 1), 1),
        ]:
            with self.subTest(wire=wire[:12]), peer() as sock:
                sock.sendall(wire)
                self.assertEqual(receive(sock), (7, 0, 0, u32(0) + u32(code)))

    def test_split_invalid_frame(self):
        ping = frame(6, stream=3, data=b"01234567")
        for complete in (True, False):
            with self.subTest(complete=complete), peer() as sock:
                sock.sendall(ping[:9])
                if complete:
                    sock.sendall(ping[9:])
                # A missing payload must not leave the reader blocked.
                sock.settimeout(1)
                self.assertEqual(receive(sock), (7, 0, 0, u32(0) + u32(1)))
                self.assertEqual(sock.recv(1), b"")

    def test_in_flight_frames_on_close(self):
        with peer() as sock:
            sock.sendall(frame(7, data=bytes(8)))
            sock.sendall(frame(6, data=b"pending!"))
            self.assertEqual(sock.recv(1), b"")
        with peer() as sock:
            sock.sendall(frame(1, 4, 1, block()))
            oversized = frame(0, 1, 1, bytes(16385))
            sock.sendall(oversized[:9])
            sock.sendall(oversized[9:])
            self.assertEqual(receive(sock), (7, 0, 0, u32(1) + u32(6)))
            self.assertEqual(sock.recv(1), b"")

    def test_stream_errors(self):
        encode = lambda fields: hpack.Encoder().encode(fields)
        invalid = [
            block(extra=[(name, "bad")]) for name in (
                "Upper", "te", "connection", "keep-alive", "proxy-connection", "upgrade", "transfer-encoding",
                "content-length", "host", ":method", ":protocol", ":status", "not a token")
        ] + [
            block(b""), block(b"missing-slash"), block(b"/q#x"), block(extra=[("x", " trailing")]),
            block(extra=[("x", "a\r\nb")]), block(extra=[("x", "a\0b")]),
            encode([(":method", "GET")]), encode([("x", "a")]) + block(),
        ]
        for raw in invalid:
            with self.subTest(invalid=raw), peer() as sock:
                sock.sendall(frame(1, 5, 1, raw))
                self.assertEqual(receive(sock), (3, 0, 1, u32(1)))
        normal = frame(1, 4, 1, block())
        for wire, code in [
            (frame(2, 0, 1, bytes(4)), 6), (frame(2, 0, 1, u32(1) + b"x"), 1),
            (frame(1, 36, 1, u32(1) + b"\0" + block()), 1), (normal + frame(8, 0, 1, u32(0)), 1),
            (normal + frame(8, 0, 1, u32((1 << 31) - 1)), 3),
            (normal + frame(1, 5, 1, block()), 1),
            (normal + frame(1, 4, 1, encode([("trailer", "ok")])) , 1),
            (frame(1, 5, 1, block(extra=[("content-length", "1")])), 1),
            (frame(1, 4, 1, block(extra=[("content-length", "1")])) + frame(0, 1, 1, b"ab"), 1),
            (frame(1, 5, 1, block(b"/panic")), 2),
        ]:
            with self.subTest(wire=wire), peer() as sock:
                sock.sendall(wire)
                self.assertEqual(receive(sock), (3, 0, 1, u32(code)))
                sock.sendall(frame(6, data=b"abcdefgh"))
                self.assertEqual(receive(sock), (6, 1, 0, b"abcdefgh"))

    def test_windows_and_multiplexing(self):
        with peer(setting(4, 0) + setting(300, 1)) as sock:
            sock.sendall(frame(222, 255, 13, b"ignore") + frame(1, 5, 1, block(b"/one")))
            self.assertEqual(receive(sock)[:3], (1, 4, 1))
            sock.sendall(frame(1, 5, 3, block(b"/two")) + frame(8, 0, 3, u32(8)))
            self.assertEqual(receive(sock)[:3], (1, 4, 3))
            self.assertEqual(receive(sock), (0, 0, 3, b"/two:"))
            self.assertEqual(receive(sock)[:3], (1, 5, 3))
            sock.sendall(frame(4, data=setting(4, 3)))
            self.assertEqual(receive(sock), (4, 1, 0, b""))
            self.assertEqual(receive(sock), (0, 0, 1, b"/on"))
            sock.sendall(frame(8, 0, 1, u32(2)))
            self.assertEqual(receive(sock), (0, 0, 1, b"e:"))
            self.assertEqual(receive(sock)[:3], (1, 5, 1))

    def test_data_after_reset(self):
        for delay in (0, 0.05):
            with self.subTest(delay=delay), peer() as sock:
                first = frame(1, 4, 1, block(b"/stall")) + frame(3, 0, 1, u32(8))
                last = frame(0, 1, 1, b"late")
                if delay:
                    sock.sendall(first)
                    time.sleep(delay)
                    sock.sendall(last)
                else:
                    sock.sendall(first + last)
                self.assertEqual(receive(sock), (3, 0, 1, u32(5)))

    def test_in_flight_frames_after_local_reset(self):
        with peer() as sock:
            sock.sendall(frame(1, 4, 1, block(extra=[("x", " leading space")])))
            self.assertEqual(receive(sock), (3, 0, 1, u32(1)))
            # DATA consumes connection credit even on a discarded stream.
            sock.sendall(frame(0, 0, 1, bytes(16384)) * 2)
            self.assertEqual(receive(sock), (8, 0, 0, u32(32768)))
            # The next request refers to an HPACK entry introduced solely
            # by the in-flight trailers. Discarding the raw block breaks it.
            encoder = hpack.Encoder()
            extra = [(b"x-in-flight", b"preserve the entry")]
            late = encoder.encode(extra)
            headers = encoder.encode([(b":method", b"POST"), (b":scheme", b"http"),
                                      (b":authority", b"localhost"), (b":path", b"/next"), *extra])
            sock.sendall(frame(1, 5, 1, late) + frame(1, 5, 3, headers))
            self.assertEqual(receive(sock)[:3], (1, 4, 3))
            self.assertEqual(receive(sock), (0, 0, 3, b"/next:"))
            self.assertEqual(receive(sock)[:3], (1, 5, 3))

    def test_retire_local_resets(self):
        with peer() as sock:
            invalid = block(extra=[("x", " invalid")])
            ids = range(1, 128, 2)
            sock.sendall(b"".join(frame(1, 4, sid, invalid) for sid in ids))
            for sid in ids:
                self.assertEqual(receive(sock), (3, 0, sid, u32(1)))
            kind, flags, stream, token = receive(sock)
            self.assertEqual((kind, flags, stream, len(token)), (6, 0, 0, 8))
            # Acknowledge the batch without sending any END_STREAM frames.
            sock.sendall(frame(6, 1, 0, token) + frame(1, 5, 129, block()))
            self.assertEqual(receive(sock)[:3], (1, 4, 129))
            self.assertEqual(receive(sock), (0, 0, 129, b"/echo:"))
            self.assertEqual(receive(sock)[:3], (1, 5, 129))

    def test_limits(self):
        with peer() as sock:
            sock.sendall(b"".join(frame(1, 5, i, block(b"/stall")) for i in range(1, 10, 2)))
            self.assertEqual(receive(sock), (3, 0, 9, u32(7)))
            sock.sendall(b"".join(frame(3, 0, i, u32(8)) for i in range(1, 8, 2)))
        with peer(ack=False) as sock:
            self.assertEqual(receive(sock), (7, 0, 0, u32(0) + u32(4)))
        with peer() as sock:
            self.assertEqual(receive(sock), (7, 0, 0, bytes(8)))

    def test_padded_split(self):
        fields = block(extra=[("cookie", "a=1"), ("cookie", "b=2"), ("content-length", "3")])
        with peer() as sock:
            buf = frame(1, 40, 0x80000001, b"\x02" + u32(0) + b"x" + fields[:4] + b"pp")
            buf += frame(9, 4, 1, fields[4:]) + frame(0, 9, 1, b"\x05abc12345")
            for ch in buf:
                sock.sendall(bytes([ch]))
            kind, flags, sid, data = receive(sock)
            self.assertEqual((kind, flags, sid), (1, 4, 1))
            decoder = hpack.Decoder()
            self.assertEqual(decoder.decode(data), [(":status", "200"), ("x-test", "a=1; b=2")])
            self.assertEqual(receive(sock), (0, 0, 1, b"/echo:abc"))
            self.assertEqual(decoder.decode(receive(sock)[3]), [("size", "9")])


if __name__ == "__main__":
    APP = sys.argv.pop(1)
    unittest.main()
