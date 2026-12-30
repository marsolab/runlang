"""Independent HTTP/1.1 loopback peers for installed Run SDK clients."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import socket
import ssl
import subprocess
import threading
import time

from .tls_interop import identity


class Peer(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(4)

    def reply(self, data=b"", status=200, **headers):
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def incoming(self):
        if self.headers.get("Transfer-Encoding", "") == "chunked":
            data = bytearray()
            while True:
                n = int(self.rfile.readline(), 16)
                if n == 0:
                    assert self.rfile.readline() == b"\r\n"
                    return data
                data.extend(self.rfile.read(n))
                assert self.rfile.readline() == b"\r\n"
        return self.rfile.read(int(self.headers.get("Content-Length", 0)))

    def respond(self):
        self.server.requests.append((self.client_address[1], self.path, self.command))
        body = self.incoming()
        if self.path in ("/link", "/again", "/deny", "/cross", "/cookie", "/loop"):
            target = {"/link": "again", "/again": "./echo", "/deny": "/denied",
                      "/cross": self.server.other + "/inspect", "/loop": "/loop",
                      "/cookie": "/inspect"}[self.path]
            extra = {"Set-Cookie": "jar=ok; Path=/"} if self.path == "/cookie" else {}
            return self.reply(b"redirecting", 302, Location=target, **extra)
        if self.path.startswith("/redirect/"):
            return self.reply(status=int(self.path.split("/")[-1]), Location="../echo")
        if self.path == "/inspect":
            data = ";".join(self.headers.get(key, "-") for key in (
                "Authorization", "Proxy-Authorization", "WWW-Authenticate", "Cookie", "Referer"))
            return self.reply(data.encode())
        if self.path == "/echo":
            kind = self.headers.get("Content-Type", "-").encode()
            return self.reply(kind + b":" + body)
        if self.path == "/chunked":
            self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 103 Early Hints\r\n\r\n"
                             b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nTrailer: X-End\r\n\r\n"
                             b"3;test=1\r\none\r\n3\r\ntwo\r\n0\r\nX-End: yes\r\n\r\n")
            return
        if self.path in ("/eof", "/short", "/truncated"):
            self.close_connection = True
            if self.path == "/truncated":
                self.wfile.write(b"HTTP/1.1 200")
                return
            length = b"Content-Length: 16\r\n" if self.path == "/short" else b""
            self.wfile.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\n" + length + b"\r\nplain")
            return
        if self.path in ("/slow", "/slow-body"):
            if self.path == "/slow-body":
                self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\n")
            time.sleep(1.5)
            if self.path == "/slow-body":
                return self.wfile.write(b"later")
        if self.path in ("/204", "/304", "/404", "/500"):
            return self.reply(status=int(self.path[1:]))
        if self.path == "/stale" or (self.path == "/broken" and len(self.server.requests) == 2):
            self.close_connection = True
            if self.path == "/broken":
                return self.wfile.write(b"HTTP/1.1 2")
        if self.path == "/2048":
            return self.reply(b"x" * 2048)
        return self.reply(b"ok")

    def do_GET(self):
        try:
            self.respond()
        except (ConnectionError, ssl.SSLError):
            self.close_connection = True

    do_POST = do_HEAD = do_GET


@contextmanager
def peer(other="", tls=None):
    with ThreadingHTTPServer(("127.0.0.1", 0), Peer) as server:
        server.requests = []
        server.other = other
        if tls:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(tls / "ec.chain", tls / "ec.key")
            server.socket = ctx.wrap_socket(server.socket, server_side=True)
        t = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        t.start()
        try:
            yield ("https" if tls else "http") + "://127.0.0.1:" + str(server.server_port), server.requests
        finally:
            server.shutdown()
            t.join(3)


def run(test, app, *args, env=None):
    result = subprocess.run([app, *args], capture_output=True, text=True, timeout=12, env=env)
    test.assertEqual(result.returncode, 0, (args, result.stdout, result.stderr))
    test.assertEqual(result.stderr, "", args)
    return result.stdout.splitlines()


def check_transport(test, app):
    with peer() as (other, _), peer() as (url, requests):
        for op in ("reuse", "disable", "close", "expire", "evict", "drain", "per-host", "wait", "limit",
                   "stale", "broken"):
            with test.subTest(operation=op):
                requests.clear()
                lines = run(test, app, url + "/" + op, op, other + "/other")
                ports = [entry[0] for entry in requests]
                if op == "limit":
                    test.assertEqual(lines, ["HttpError.timeout"])
                    test.assertEqual(len(ports), 1)
                elif op == "per-host":
                    test.assertEqual(lines, ["ok"])
                    test.assertEqual(len(ports), 3)
                    test.assertNotEqual(ports[0], ports[1])
                    test.assertEqual(ports[0], ports[2])
                else:
                    test.assertEqual(len(ports), 2, (lines, ports))
                    test.assertEqual(ports[0] == ports[1], op in {"reuse", "drain", "wait", "broken"})
                    expected = {"wait": ["ok", "released"], "drain": ["ok"], "evict": ["ok"] * 3,
                                "broken": ["ok", "HttpError.unexpectedEof"]}.get(op, ["ok", "ok"])
                    test.assertEqual(lines, expected)


def check_client(test, app, root):
    identity(root, ("ec",))
    with peer() as (other, _), peer(other) as (url, requests), peer(other, tls=root) as (secure, _):
        def call(op, path, expected, origin=url, env=None):
            with test.subTest(operation=op, path=path, origin=origin):
                test.assertEqual(run(test, app, op, origin + path, env=env),
                                 expected if isinstance(expected, list) else [expected])

        def response(path, data, method="GET", status=200, size=None):
            count = len(data.encode()) if size is None else size
            return f"{status} HTTP/1.1 {count} {method} {path} |{data}"

        get = response("/echo", "-:")
        head = response("/echo", "", "HEAD", size=2)
        post = response("/echo", "test/example:body 123", "POST")
        form = response("/echo", "application/x-www-form-urlencoded:foo=good+day&z=%26", "POST")
        call("package", "/echo", [get, head, post, form])
        call("head", "/echo", head)
        call("form", "/echo", form)
        call("get", "/chunked", "200 HTTP/1.1 -1 GET /chunked yes|onetwo")
        call("get", "/eof", response("/eof", "plain", size=-1))
        for code in (204, 304, 404, 500):
            call("get", f"/{code}", response(f"/{code}", "", status=code))
        for code in (301, 302, 303, 307, 308):
            call("post", f"/redirect/{code}", post if code >= 307 else get)
            call("head", f"/redirect/{code}", head)
        call("stream", "/echo", response("/echo", "test/stream:x", "POST"))
        call("stream", "/redirect/307", "HttpError.protocolError")
        call("get", "/short", "HttpError.unexpectedEof")
        call("get", "/truncated", "HttpError.unexpectedEof")
        call("check", "/link", ["redirect 1 /link /link /again", "redirect 2 /link /again /echo", get])
        call("check", "/deny", ["redirect 1 /deny /deny /denied", "HttpError.requestCancelled"])
        before = len(requests)
        call("limit", "/loop", "HttpError.tooManyRedirects")
        test.assertEqual(len(requests) - before, 3)
        call("sensitive", "/cross", response("/inspect", "-;-;-;-;" + url + "/cross"))
        call("jar", "/cookie", response("/inspect", "sensitive;sensitive;sensitive;from=request; jar=ok;" + url + "/cookie"))
        call("get", "", "HttpError.invalidUrl", "file:///missing")
        call("get", "", "HttpError.invalidUrl", "http:///missing")
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            address = reserved.getsockname()
        # A socket that is still bound but not listening drops SYNs on Darwin.
        call("get", "/", "HttpError.connectionRefused", f"http://127.0.0.1:{address[1]}")
        for op in ("timeout", "header", "deadline", "cancel", "done"):
            start = time.monotonic()
            call(op, "/slow", "HttpError.requestCancelled" if op in ("cancel", "done") else "HttpError.timeout")
            test.assertLess(time.monotonic() - start, 1.3, op)
        call("timeout", "/slow-body", "HttpError.timeout")
        call("many", "/echo", [get] * 30)
        test.assertEqual(len({x[0] for x in requests[-30:]}), 1)
        with socket.socket() as silent:
            silent.bind(("127.0.0.1", 0))
            silent.listen()
            call("tls-timeout", "/", "HttpError.timeout", f"https://127.0.0.1:{silent.getsockname()[1]}")
        env = dict(os.environ, SSL_CERT_FILE=str(root / "root.pem"), SSL_CERT_DIR="")
        call("get", "/echo", get, secure, env)
        call("many", "/echo", [get] * 30, secure, env)
        call("sensitive", "/cross", response("/inspect", "-;-;-;-;-"), secure, env)
        env["SSL_CERT_FILE"] = str(root / "no-trust")
        call("get", "/echo", "HttpError.tlsHandshakeFailed", secure, env)


def wire_cases():
    request = b"POST /a%2Fb?q=1 HTTP/1.1\r\nHost: example\r\n"
    length = b"Content-Length: 3\r\n"
    head = b"HTTP/1.1 200 OK\r\n"
    chunked = b"Transfer-Encoding: chunked\r\n"
    chunks = b"2;key=v\r\n\x00a\r\n1\r\nb\r\n0\r\nX-Test: end\r\nContent-Length: 999\r\n\r\n"
    error = "HttpError.protocolError"
    out = b"POST /a%2Fb?k=v HTTP/1.1\r\nHost: test:80\r\n"
    agent = b"User-Agent: run-http/1.1\r\n\r\n"
    for step in (1, 2, 3, 7, 17, 8192):
        yield "req", step, request + length + b"\r\nabc", "POST /a%2Fb?q=1 example HTTP/1.1 3 false 616263|"
        yield "req", step, request + b"Expect: 100-continue\r\n" + chunked + b"\r\n" + chunks, (
            "POST /a%2Fb?q=1 example HTTP/1.1 -1 false 006162|" + b"HTTP/1.1 100 Continue\r\n\r\n".hex())
        yield "pair", step, request + chunked + b"\r\n" + chunks + b"GET /two HTTP/1.0\r\n\r\n", "/two"
        yield "limit", step, request + b"X: " + b"a" * 70 + b"\r\n\r\n", "HttpError.headerTooLarge"
        yield "req", step, request + b"Expect: bad\r\n\r\n", "HttpError.expectationFailed"
        for fields in (b"Host: other\r\n", length * 2, length + chunked, b"NoColon\r\n",
                       b"X Y: bad\r\n", b"X: a\x00b\r\n", b"Content-Length: 3, 4\r\n",
                       b"Content-Length: 9223372036854775808\r\n", b"Transfer-Encoding: gzip, chunked\r\n"):
            yield "req", step, request + fields + b"\r\nabc", error
        yield "resp", step, head + length + b"\r\nabc", "200 HTTP/1.1 3 true 616263||"
        yield "resp", step, head + length + b"\r\nab", "HttpError.unexpectedEof"
        yield "resp", step, head + chunked + b"\r\n" + chunks, "200 HTTP/1.1 -1 true 006162|end|"
        yield "resp", step, head + chunked + length + b"\r\n" + chunks, "200 HTTP/1.1 -1 false 006162|end|"
        yield "resp", step, head + chunked + b"\r\nx\r\n", error
        yield "resp", step, head + chunked + b"\r\n1\na\r\n", error
        yield "resp", step, head + b"\r\nabc", "200 HTTP/1.1 -1 false 616263||"
        yield "head", step, head + length + b"\r\n", "200 HTTP/1.1 3 true ||"
        yield "drain", step, head + length + b"\r\nabc", "200 HTTP/1.1 3 true ||"
        yield "drain", step, head + b"Content-Length: 262145\r\n\r\n", "200 HTTP/1.1 262145 false ||"
        yield "write", step, b"abc", (out + chunked + agent + b"3\r\nabc\r\n0\r\n\r\n").hex()
        yield "fixed", step, b"abc", (out + length + agent + b"abc").hex()
        yield "inject", step, b"data", error


if __name__ == "__main__":
    from pathlib import Path
    import sys
    import unittest

    class Client(unittest.TestCase):
        def test_loopback(self):
            check_client(self, app, app.parent)

    app = Path(sys.argv.pop(1))
    unittest.main()
