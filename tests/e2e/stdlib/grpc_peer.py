"""gRPC interoperability with grpcio in both directions, no generated stubs."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import grpc

from tls_interop import identity, server_process


CODES = sorted(grpc.StatusCode, key=lambda code: code.value[0])
CALL = "/test.Echo/"
LARGE = bytes(range(256)) * 4096


def description(i):
    return f" code={i}%\nλ! "


def status(request, ctx):
    index = int(request)
    if index:
        ctx.abort(CODES[index], description(index))
    return b"success"


def metadata(request, ctx):
    fields = ctx.invocation_metadata()
    assert [pair.value for pair in fields if pair.key == "test-id"] == ["start", "next"]
    assert dict(fields)["test-bin"] == bytes([0, 127, 128, 255])
    ctx.send_initial_metadata([("x-test", "a"), ("x-test", "b"), ("x-bin", bytes([1, 255, 0]))])
    ctx.set_trailing_metadata([("done", "ok"), ("done-bin", bytes([127, 0, 128]))])
    return request


@contextmanager
def service(root, secure=False):
    cancelled = threading.Event()
    seen = set()

    def slow(data, ctx):
        if data == b"deadline":
            assert 0 < ctx.time_remaining() <= 0.5
        ctx.add_callback(cancelled.set)
        cancelled.wait(5)
        return data

    def unary(data, ctx):
        seen.add(ctx.peer())
        return data

    handlers = {
        "Unary": grpc.unary_unary_rpc_method_handler(unary),
        "Metadata": grpc.unary_unary_rpc_method_handler(metadata),
        "Status": grpc.unary_unary_rpc_method_handler(status),
        "Slow": grpc.unary_unary_rpc_method_handler(slow),
        "Expand": grpc.unary_stream_rpc_method_handler(lambda n, _: (str(i).encode() for i in range(int(n)))),
        "Collect": grpc.stream_unary_rpc_method_handler(lambda messages, _: b"".join(messages)),
        "Both": grpc.stream_stream_rpc_method_handler(lambda messages, _: iter(messages)),
        "Oversize": grpc.unary_unary_rpc_method_handler(lambda data, _: bytes((4 << 20) + 1)),
    }
    with ThreadPoolExecutor(max_workers=16) as executor:
        server = grpc.server(executor)
        server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler("test.Echo", handlers),))
        address = "127.0.0.1:0"
        if secure:
            creds = grpc.ssl_server_credentials([((root / "ec.raw").read_bytes(), (root / "ec.chain").read_bytes())])
            port = server.add_secure_port(address, creds)
        else:
            port = server.add_insecure_port(address)
        server.start()
        try:
            yield f"127.0.0.1:{port}", cancelled, seen
        finally:
            server.stop(0).wait(6)


def invoke_client(root, target, mode, timeout=30):
    env = dict(os.environ, SSL_CERT_FILE=str(root / "root.pem"), SSL_CERT_DIR="")
    # Use posix_spawn on macOS, avoiding a fork of grpcio's live poller.
    # Python sockets and the gRPC descriptors are close-on-exec.
    result = subprocess.run([CLIENT, target, mode], capture_output=True, timeout=timeout, env=env, close_fds=False)
    if result.returncode != 0 or result.stderr:
        raise AssertionError((mode, result.returncode, result.stderr[:500], result.stdout[:300]))
    return result.stdout.decode().splitlines()


class Client(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        identity(cls.root, ("ec",))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def case(self, mode):
        with service(self.root, secure=mode in ("tls", "default")) as (target, cancelled, seen):
            replies = invoke_client(self.root, target, mode)
            if mode in ("deadline", "cancel", "close"):
                self.assertTrue(cancelled.wait(2), replies)
            if mode == "many":
                self.assertEqual(len(seen), 1)
            return replies

    def test_unary(self):
        for mode in ("unary", "tls", "default"):
            with self.subTest(mode=mode):
                self.assertEqual(self.case(mode), ["ok 68656c6c6f", "ok "])

    def test_status(self):
        expected = ["ok 73756363657373"] + [f"error {i} " + description(i).encode().hex() for i in range(1, 17)]
        self.assertEqual(self.case("codes"), expected)
        self.assertTrue(self.case("unknown")[0].startswith("error 12 "))

    def test_metadata(self):
        self.assertEqual(self.case("metadata"), [
            "error 9 " + b"send after closeSend".hex(), "a,b 01ff00 0", "first", "ok 7f0080"])

    def test_streams(self):
        self.assertEqual(self.case("streams"), ["received 1000", "joined 290 0,1, 98,99,", "duplex 64"])

    def test_limits(self):
        self.assertEqual(self.case("large"), ["1048576"])
        self.assertEqual(self.case("limit"), ["4194304"])
        self.assertTrue(self.case("oversize")[0].startswith("error 8 "))

    def test_deadlines(self):
        for mode, expected in (("deadline", [4]), ("cancel", [1]), ("close", [14, 14])):
            with self.subTest(mode=mode):
                replies = self.case(mode)
                self.assertEqual([int(line.split()[1]) for line in replies], expected, replies)

    def test_concurrency(self):
        self.assertEqual(self.case("many"), ["concurrent 64"])

    def test_connection_failure(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            address = f"127.0.0.1:{sock.getsockname()[1]}"
            replies = invoke_client(self.root, address, "unary")
            self.assertEqual(len(replies), 2)
            self.assertTrue(all(line.startswith("error 14 ") for line in replies), replies)


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        identity(cls.root, ("ec",))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @contextmanager
    def service(self, secure=False, workers=None):
        command = [SERVER, "tls", self.root / "ec.chain", self.root / "ec.raw"] if secure else [SERVER, "serve"]
        env = dict(os.environ, RUN_MAXPROCS=str(workers)) if workers else None
        with server_process(command, env=env) as (proc, (host, port)):
            try:
                addr = f"{host}:{port}"
                if secure:
                    trust = grpc.ssl_channel_credentials((self.root / "root.pem").read_bytes())
                    channel = grpc.secure_channel(addr, trust)
                else:
                    channel = grpc.insecure_channel(addr)
                with channel:
                    yield channel, proc
            except Exception:
                if proc.poll() is not None:
                    out, err = proc.communicate()
                    raise AssertionError((proc.returncode, out[:100], err[:500]))
                raise

    def stop(self, channel, proc, graceful=True):
        stop = channel.unary_unary(CALL + "Stop")
        if graceful:
            self.assertEqual(stop(b"graceful", timeout=8), b"drained")
        else:
            with self.assertRaises(grpc.RpcError) as error:
                stop(b"now", timeout=8)
            self.assertIn(error.exception.code(), (grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.CANCELLED))
        self.assertEqual(proc.communicate(timeout=8), (b"stopped true\n", b""))
        self.assertEqual(proc.returncode, 0)

    def test_registration(self):
        for mode, reason in [
            ("duplicate", b"duplicate service"), ("empty", b"invalid unary method"),
            ("collision", b"duplicate method"), ("bad", b"missing stream direction"),
            ("missingUnary", b"invalid unary method"), ("missingStream", b"invalid stream method"),
        ]:
            with self.subTest(mode=mode):
                result = subprocess.run([SERVER, mode], capture_output=True, timeout=5)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(reason, result.stderr)

    def test_unary(self):
        for secure in (False, True):
            with self.subTest(secure=secure), self.service(secure) as (channel, proc):
                unary = channel.unary_unary(CALL + "Unary")
                self.assertEqual(unary(b"hello", timeout=8), b"hello")
                self.assertEqual(unary(b"", timeout=4), b"")
                self.assertEqual(unary(LARGE, timeout=20), LARGE)
                if not secure:
                    limit = LARGE * 4
                    self.assertEqual(unary(limit, timeout=20), limit)
                self.assertEqual(channel.unary_unary(CALL + "Deadline")(b"", timeout=3), b"bounded")
                self.stop(channel, proc)

    def test_codes(self):
        with self.service() as (channel, proc):
            call = channel.unary_unary(CALL + "Status")
            self.assertEqual(call(b"0", timeout=5), b"success")
            for i in range(1, 17):
                with self.assertRaises(grpc.RpcError) as error:
                    call(str(i).encode(), timeout=5)
                self.assertEqual(error.exception.code(), CODES[i])
                self.assertEqual(error.exception.details(), description(i))
            self.stop(channel, proc)

    def test_failures(self):
        with self.service() as (channel, proc):
            for name, message, expected in (
                ("/missing.Echo/Unary", b"", grpc.StatusCode.UNIMPLEMENTED),
                (CALL + "Unknown", b"", grpc.StatusCode.UNIMPLEMENTED),
                (CALL + "Unary", bytes((4 << 20) + 1), grpc.StatusCode.RESOURCE_EXHAUSTED),
                (CALL + "Panic", b"", grpc.StatusCode.INTERNAL),
                (CALL + "Slow", b"deadline", grpc.StatusCode.DEADLINE_EXCEEDED),
            ):
                with self.subTest(name=name), self.assertRaises(grpc.RpcError) as error:
                    channel.unary_unary(name)(message, timeout=0.3 if name.endswith("Slow") else 10)
                self.assertEqual(error.exception.code(), expected, error.exception)
            future = channel.unary_unary(CALL + "Slow").future(b"cancel", timeout=5)
            time.sleep(0.05)
            self.assertTrue(future.cancel())
            self.assertEqual(channel.unary_unary(CALL + "Unary")(b"after", timeout=4), b"after")
            self.stop(channel, proc, graceful=False)

    def test_metadata(self):
        with self.service() as (channel, proc):
            meta = [("test-id", "start"), ("test-id", "next"), ("test-bin", bytes([0, 127, 128, 255]))]
            stream = channel.unary_stream(CALL + "Metadata")(b"first", metadata=meta, timeout=6)
            self.assertEqual(list(stream), [b"first"])
            self.assertEqual([v for k, v in stream.initial_metadata() if k == "x-test"], ["a", "b"])
            self.assertEqual(dict(stream.initial_metadata())["x-bin"], bytes([1, 255, 0]))
            self.assertEqual(dict(stream.trailing_metadata()), {"done": "ok", "done-bin": bytes([127, 0, 128])})
            self.stop(channel, proc)

    def test_streams(self):
        with self.service() as (channel, proc):
            stream = channel.unary_stream(CALL + "Expand")(b"1000", timeout=12)
            self.assertEqual(list(stream), [str(i).encode() for i in range(1000)])
            data = [os.urandom(i) for i in range(125)]
            collected = channel.stream_unary(CALL + "Collect")(iter(data), timeout=12)
            self.assertEqual(collected, b"".join(data))
            both = channel.stream_stream(CALL + "Both")
            self.assertEqual(list(both(iter(data), timeout=12)), data)
            self.assertEqual(list(both(iter([b"one", b"early", b"ignored"]), timeout=5)), [b"one"])
            self.stop(channel, proc)

    def test_concurrency(self):
        with self.service() as (channel, proc):
            call = channel.unary_unary(CALL + "Unary")
            futures = [call.future(str(i).encode(), timeout=10) for i in range(100)]
            self.assertEqual([f.result() for f in futures], [str(i).encode() for i in range(100)])
            self.stop(channel, proc)

    def test_graceful_tls_close(self):
        # The last stream's worker may still need the borrowed TLS keys
        # to send close_notify after removing itself from the stream map.
        for workers in (1, 2, 4, 8, 8, 8):
            with self.subTest(workers=workers), self.service(True, workers) as (channel, proc):
                unary = channel.unary_unary(CALL + "Unary")
                self.assertEqual(unary(b"hello", timeout=8), b"hello")
                self.assertEqual(channel.unary_unary(CALL + "Deadline")(b"", timeout=3), b"bounded")
                self.stop(channel, proc)


if __name__ == "__main__":
    CLIENT = sys.argv.pop(1)
    SERVER = sys.argv.pop(1)
    unittest.main()
