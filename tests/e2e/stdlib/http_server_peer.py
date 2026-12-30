"""HTTP/1.0 and HTTP/1.1 behavior on a loopback server built from the SDK."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import email.utils
import http.client
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import time
import unittest

from .tls_interop import identity, server_process


def raw(address, data, *, split=None, expect=False):
    with socket.create_connection(address, timeout=5) as client:
        if split is None:
            client.sendall(data)
        else:
            client.sendall(data[:split])
            if expect:
                if client.recv(256) != b"HTTP/1.1 100 Continue\r\n\r\n":
                    raise AssertionError("missing 100 Continue")
            else:
                time.sleep(0.025)
            client.sendall(data[split:])
        received = bytearray()
        while True:
            try:
                part = client.recv(4096)
            except ConnectionResetError:
                break
            if not part:
                break
            received.extend(part)
        return bytes(received)


@contextmanager
def listening(app, mode, tls):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        host, port = s.getsockname()
    command = [app, mode, f"{host}:{port}"]
    if tls:
        command.extend([app.parent / "ec.chain", app.parent / "ec.key"])
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise AssertionError(proc.communicate())
                try:
                    with socket.create_connection((host, port), timeout=0.3):
                        break
                except OSError:
                    time.sleep(0.03)
            else:
                raise AssertionError("server did not start")
            yield proc, (host, port)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(5)


def get(addr, path, ctx=None):
    connection = (http.client.HTTPSConnection(*addr, context=ctx, timeout=8) if ctx
                  else http.client.HTTPConnection(*addr, timeout=8))
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


class Server(unittest.TestCase):
    def stopped(self, proc, result=b"graceful", hook=True):
        stdout, stderr = proc.communicate(timeout=8)
        self.assertEqual((proc.returncode, stderr), (0, b""), stdout)
        self.assertEqual(stdout, (b"shutdown\n" if hook else b"") + result + b"\nHttpError.requestCancelled\n")

    def test_writer(self):
        limits = subprocess.run([APP, "limits"], timeout=5, capture_output=True)
        self.assertEqual((limits.returncode, limits.stdout, limits.stderr), (0, b"limits ok\n", b""))
        with server_process([APP, "serve", "127.0.0.1:0"]) as (proc, addr):
            c = http.client.HTTPConnection(*addr, timeout=4)

            def request(path, expected, body, method="GET", send=None):
                c.request(method, path, send)
                reply = c.getresponse()
                self.assertEqual(reply.status, expected, path)
                self.assertEqual(reply.read(), body, path)
                self.assertIsNotNone(email.utils.parsedate_to_datetime(reply.getheader("Date")))
                return reply

            try:
                response = request("/hello/a%2Fb", 201, b"Hello, a/b")
                sock = c.sock
                self.assertEqual(response.getheader("Set-Cookie"), "uid=42; Path=/; HttpOnly")
                self.assertEqual(response.getheader("Content-Type"), "text/plain; charset=utf-8")
                self.assertEqual(response.getheader("X-Reply"), "first, second")
                self.assertIsNone(response.getheader("Too-Late"))
                self.assertEqual(response.getheader("Content-Length"), "10")
                response = request("/hello/a%2Fb", 201, b"", "HEAD")
                self.assertEqual(response.getheader("Content-Length"), "10")
                response = request("/json", 202, b'{"title":"Run"}')
                self.assertEqual(response.getheader("Content-Type"), "application/json")
                request("/bad-json", 400, b"no encoding\n")
                self.assertIsNone(request("/no", 204, b"").getheader("Content-Length"))
                response = request("/large", 200, b"01234567" * 8192)
                self.assertEqual(response.getheader("Transfer-Encoding"), "chunked")
                response = request("/old/address", 308, b'<a href="/hello/new">Permanent Redirect</a>.\n')
                self.assertEqual(response.getheader("Location"), "/hello/new")
                response = request("/redirect", 302, b'<a href="/hello/redirected?q=1&amp;x=2">Found</a>.\n')
                self.assertEqual(response.getheader("Location"), "/hello/redirected?q=1&x=2")
                for path in ("/missing", "/hello/value/"):
                    reply = request(path, 404, b"404 page not found\n")
                    self.assertEqual(reply.getheader("X-Content-Type-Options"), "nosniff")
                allow = "GET, HEAD, OPTIONS"
                self.assertEqual(request("/old/address", 405, b"Method Not Allowed\n", "POST").getheader("Allow"), allow)
                self.assertEqual(request("/old/address", 204, b"", "OPTIONS").getheader("Allow"), allow)
                request("*", 200, b"", "OPTIONS")
                request("/echo", 200, b"abcdefgh", "POST", b"abcdefgh")
                exact = request("/limited", 200, b"12345", "POST", b"12345")
                self.assertIsNone(exact.getheader("Connection"))
                self.assertIs(sock, c.sock)
                large = request("/limited", 413, b"HttpError.bodyTooLarge\n", "POST", b"123456")
                self.assertEqual(large.getheader("Connection"), "close")
                self.assertIsNone(c.sock)
                timed = request("/timed-limit", 202, b"HttpError.bodyTooLarge", "POST", b"123456")
                self.assertEqual(timed.getheader("Connection"), "close")
                self.assertIsNone(c.sock)
                request("/stop", 200, b"drained")
                self.stopped(proc)
            finally:
                c.close()

    def test_recover(self):
        with server_process([APP, "serve", "127.0.0.1:0"]) as (proc, addr):
            c = http.client.HTTPConnection(*addr, timeout=5)
            try:
                for path in ("/panic", "/timed-panic"):
                    c.request("GET", path)
                    response = c.getresponse()
                    self.assertEqual((response.status, response.read()), (500, b"Internal Server Error\n"))
                    self.assertIsNone(response.getheader("X-Partial"))
                    c.request("GET", "/cleaned")
                    self.assertEqual(c.getresponse().read(), b"clean")
                c.request("GET", "/committed")
                response = c.getresponse()
                self.assertEqual(response.status, 202)
                with self.assertRaises(http.client.IncompleteRead) as caught:
                    response.read()
                self.assertEqual(caught.exception.partial, b"partial")
            finally:
                c.close()
            paths = ["/panic", "/hello/ok", "/timed-panic"] * 6
            with ThreadPoolExecutor(max_workers=6) as workers:
                self.assertEqual(list(workers.map(lambda path: get(addr, path), paths)),
                                 [(500, b"Internal Server Error\n"), (201, b"Hello, ok"),
                                  (500, b"Internal Server Error\n")] * 6)
            for _ in range(13):
                self.assertEqual(get(addr, "/cleaned"), (200, b"clean"))
            self.assertEqual(get(addr, "/stop"), (200, b"drained"))
            self.stopped(proc)

    def test_timeout(self):
        with server_process([APP, "serve", "127.0.0.1:0"]) as (proc, addr):
            self.assertEqual(get(addr, "/without/A"), (201, b"Hello, A"))
            c = http.client.HTTPConnection(*addr, timeout=5)
            try:
                c.request("GET", "/timed/fast")
                reply = c.getresponse()
                self.assertEqual((reply.status, reply.read()), (201, b"Hello, fast"))
                self.assertEqual(reply.getheader("X-Reply"), "first, second")
                self.assertIsNone(reply.getheader("Too-Late"))
                body = bytes(range(256)) * 100
                c.request("POST", "/timed-echo", body)
                reply = c.getresponse()
                self.assertEqual((reply.status, reply.read()), (200, body))
                c.request("GET", "/delay")
                reply = c.getresponse()
                self.assertEqual((reply.status, reply.read()), (503, b"http: Handler timeout"))
                self.assertIsNone(reply.getheader("X-Partial"))
            finally:
                c.close()
            # The handler cannot finish until this second connection releases it.
            self.assertEqual(get(addr, "/release"), (200, b"HttpError.writeFailed"))
            with ThreadPoolExecutor(max_workers=6) as workers:
                self.assertEqual(list(workers.map(lambda i: get(addr, f"/timed/{i}"), range(18))),
                                 [(201, f"Hello, {i}".encode()) for i in range(18)])
            self.assertEqual(get(addr, "/stop"), (200, b"drained"))
            self.stopped(proc)

    def test_framing(self):
        with server_process([APP, "serve", "127.0.0.1:0"]) as (proc, addr):
            line = b" HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n"
            head = b"POST /echo" + line + b"Content-Length: 6\r\n\r\n"
            reply = raw(addr, head + b"abcdef", split=len(head))
            self.assertTrue(reply.endswith(b"\r\n\r\nabcdef"), reply)
            head = b"POST /echo" + line + b"Transfer-Encoding: chunked\r\nExpect: 100-continue\r\n\r\n"
            reply = raw(addr, head + b"2\r\nab\r\n1\r\nc\r\n0\r\n\r\n", split=len(head), expect=True)
            self.assertTrue(reply.endswith(b"\r\n\r\nabc"), reply)
            reply = raw(addr, b"GET /stream" + line + b"\r\n")
            self.assertTrue(reply.startswith(b"HTTP/1.1 103 Early Hints\r\n\r\nHTTP/1.1 200 OK\r\n"), reply)
            self.assertTrue(reply.endswith(b"\r\n\r\n5\r\nfirst\r\n6\r\nsecond\r\n0\r\n\r\n"), reply)
            reply = raw(addr, b"GET /stream HTTP/1.0\r\n\r\n")
            self.assertNotIn(b"Transfer-Encoding", reply)
            self.assertTrue(reply.endswith(b"\r\n\r\nfirstsecond"), reply)
            reply = raw(addr, b"POST /hello/A HTTP/1.1\r\nHost: x\r\nContent-Length: 3\r\n\r\nxyzGET /hello/B" + line + b"\r\n")
            self.assertIn(b"Hello, AHTTP/1.1 201 Created", reply)
            self.assertTrue(reply.endswith(b"\r\n\r\nHello, B"), reply)
            cases = [(b"GET / HTTP/1.1\r\n\r\n", 400), (b"ZZZ /" + line + b"\r\n", 501),
                     (b"GET / HTTP/3.0\r\n\r\n", 505), (b"GET /" + b"a" * 8193 + line + b"\r\n", 414),
                     (b"GET /" + line + b"X: " + b"x" * 12100 + b"\r\n\r\n", 431),
                     (b"POST /" + line + b"Expect: nope\r\n\r\n", 417),
                     (b"POST /" + line + b"Content-Length: 4\r\nTransfer-Encoding: chunked\r\n\r\n", 400),
                     (b"GET / HTTP/1.1\r\nHo", 408)]
            for request, code in cases:
                with self.subTest(status=code):
                    reply = raw(addr, request)
                    self.assertTrue(reply.startswith(f"HTTP/1.1 {code} ".encode()), reply[:90])
                    self.assertIn(b"Connection: close", reply)
            self.assertEqual(get(addr, "/stop"), (200, b"drained"))
            self.stopped(proc)

    def test_lifecycle(self):
        with server_process([APP, "serve", "127.0.0.1:0"]) as (proc, addr):
            with socket.create_connection(addr, timeout=6) as slow, socket.create_connection(addr, timeout=6) as idle:
                slow.sendall(b"GET /slow HTTP/1.1\r\nHost: x\r\n\r\n")
                stream = http.client.HTTPResponse(slow)
                stream.begin()
                self.assertEqual(stream.read(8), b"starting")
                self.assertEqual(get(addr, "/hello/other"), (201, b"Hello, other"))
                self.assertEqual(get(addr, "/stop"), (200, b"drained"))
                self.assertEqual(idle.recv(10), b"")
                self.assertEqual(stream.read(), b"done")
                self.stopped(proc)
        with server_process([APP, "serve", "127.0.0.1:0"]) as (proc, addr):
            self.assertEqual(get(addr, "/short"), (200, b"completed"))
            self.stopped(proc, b"ContextError.deadlineExceeded")
        with server_process([APP, "serve", "127.0.0.1:0"]) as (proc, addr):
            self.assertEqual(raw(addr, b"GET /close HTTP/1.1\r\nHost: x\r\n\r\n"), b"")
            self.stopped(proc, b"closed", False)

    def test_files(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = b"abcdefgABCDEFG\n"
            (root / "data.txt").write_bytes(data)
            (root / "empty").touch()
            (root / "bytes").write_bytes(b"\x00" + data * 10000)
            (root / "list").mkdir()
            (root / "list" / "<file #1>").write_bytes(data)
            (root / "dir").mkdir()
            (root / "dir" / "index.html").write_text("<html>Index</html>")
            (root / "other").symlink_to(root / "dir")
            (root / "alias").symlink_to(root / "data.txt")
            with server_process([APP, "files", "127.0.0.1:0", root]) as (proc, addr):
                c = http.client.HTTPConnection(*addr, timeout=4)

                def ask(path, code=200, body=None, method="GET", **headers):
                    c.request(method, path, headers=headers)
                    res = c.getresponse()
                    out = res.read()
                    self.assertEqual(res.status, code, (path, out[:64]))
                    if body is not None:
                        self.assertEqual(out, body)
                    return res, out

                try:
                    ask("/named", body=data)
                    reply, _ = ask("/files/data.txt", body=data)
                    stamp = reply.getheader("Last-Modified")
                    self.assertEqual(stamp, email.utils.formatdate((root / "data.txt").stat().st_mtime, usegmt=True))
                    self.assertTrue(reply.getheader("Content-Type").startswith("text/plain"))
                    self.assertEqual(reply.getheader("Accept-Ranges"), "bytes")
                    ask("/files/data.txt", 304, b"", **{"If-Modified-Since": stamp})
                    reply, _ = ask("/files/data.txt", 200, b"", "HEAD")
                    self.assertEqual(reply.getheader("Content-Length"), "15")
                    for spec, start, end in (("1-4", 1, 5), ("-4", 11, 15), ("12-", 12, 15),
                                             ("12-200", 12, 15), ("90-100, 0-2", 0, 3)):
                        reply, _ = ask("/files/data.txt", 206, data[start:end], Range="bytes=" + spec)
                        self.assertEqual(reply.getheader("Content-Range"), f"bytes {start}-{end - 1}/15")
                    reply, parts = ask("/files/data.txt", 206, Range="bytes=1-3,6-8")
                    content_type = reply.getheader("Content-Type")
                    self.assertTrue(content_type.startswith("multipart/byteranges; boundary="))
                    marker = b"--" + content_type.split("=")[1].encode()
                    first, second = parts.split(marker)[1:3]
                    for section, start in ((first, 1), (second, 6)):
                        self.assertIn(f"Content-Range: bytes {start}-{start+2}/15".encode(), section)
                        self.assertTrue(section.endswith(b"\r\n\r\n" + data[start:start+3] + b"\r\n"))
                    self.assertTrue(parts.endswith(marker + b"--\r\n"))
                    for spec in ("-0", "22-", "5-1", "bad"):
                        reply, _ = ask("/files/data.txt", 416, Range="bytes=" + spec)
                        self.assertEqual(reply.getheader("Content-Range"), "bytes */15")
                    ask("/files/data.txt", 200, data, Range="bytes=1-3", **{"If-Range": "stale"})
                    ask("/files/empty", body=b"")
                    ask("/files/bytes", body=b"\x00" + data * 10000)
                    ask("/files/dir/", body=b"<html>Index</html>")
                    reply, _ = ask("/files/dir?x=1", 301)
                    self.assertEqual(reply.getheader("Location"), "/files/dir/?x=1")
                    _, listing = ask("/files/list/")
                    self.assertIn(b"&lt;file #1&gt;", listing)
                    self.assertIn(b"%3Cfile%20%231%3E", listing)
                    for name in ("missing", "alias", "other/index.html", "%2e%2e/data.txt", "a%00b", "a%5Cb"):
                        ask("/files/" + name, 404)
                    ask("/stop", body=b"drained")
                    self.stopped(proc)
                finally:
                    c.close()

    def test_listeners(self):
        identity(APP.parent, ("ec",))
        for mode in ("package", "listen", "secure", "tls"):
            secured = mode in ("secure", "tls")
            ctx = ssl.create_default_context(cafile=str(APP.parent / "root.pem")) if secured else None
            with self.subTest(mode=mode), listening(APP, mode, secured) as (proc, addr):
                with ThreadPoolExecutor(max_workers=4) as workers:
                    answers = list(workers.map(lambda n: get(addr, f"/hello/{n}", ctx), range(12)))
                self.assertEqual(answers, [(201, f"Hello, {i}".encode()) for i in range(12)])
                if mode in ("listen", "tls"):
                    self.assertEqual(get(addr, "/stop", ctx), (200, b"drained"))
                    self.stopped(proc)
        result = subprocess.run([APP, "tls", "bad address", "missing", "also-missing"],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.stdout.strip())
        self.assertNotIn("NetError.invalidAddress", result.stdout)


if __name__ == "__main__":
    APP = Path(sys.argv.pop(1))
    unittest.main()
