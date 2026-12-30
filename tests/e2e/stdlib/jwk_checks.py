"""Independent JWKS and JWS fixtures, including an HTTPS loopback peer."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import base64
import json
import os
from pathlib import Path
import ssl
import subprocess
import threading
import time

from .tls_interop import identity


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def request(mode, value, extra=""):
    if isinstance(value, bytes):
        data = value
    elif isinstance(value, str):
        data = value.encode()
    else:
        data = json.dumps(value, ensure_ascii=False).encode()
    return f"{mode} {data.hex()} {extra}\n"


def run(test, app, cases, **env):
    path = app.parent / "jwk-input"
    path.write_text("".join(line for line, _ in cases))
    result = subprocess.run([app, path], env=dict(os.environ, **env), capture_output=True, text=True, timeout=75)
    test.assertEqual((result.returncode, result.stderr), (0, ""))
    actual = result.stdout.splitlines()
    test.assertEqual(len(actual), len(cases))
    for i, ((line, expected), got) in enumerate(zip(cases, actual)):
        with test.subTest(command=i, mode=line.split()[0]):
            test.assertEqual(got, expected)


def vectors(test, app):
    keys = json.loads(Path(__file__).with_name("jwk_vectors.json").read_text())
    cases = []
    malformed = "JwkError.malformedKey"
    for item in keys:
        a, b = item["public"], item["private"]
        cases.extend([(request("parse", a), compact(a)), (request("parse", b), compact(b)),
                      (request("public", a), compact(a)), (request("public", b), compact(a)),
                      (request("private", b), compact(b))])
        if "jws" in item:
            cases.append((request("verify", a, item["jws"]), "fixture"))
    octet = dict(kty="oct", k="AQI")
    full = dict(octet, kid="a", alg="HS256", use="sig", key_ops=["sign", "verify"],
                nested=[{"mutable": False, "quoted": '["} ] \n雪'}])
    later = dict(octet, use="enc", kid="a", key_ops=["decrypt"])
    bundle = dict(other=[{"keys": []}], keys=[full, {"kty": "future"}, later, octet])
    cases.extend([
        (request("set", dict(keys=[])), '{"keys":[]}'),
        (request("set", bundle), compact(dict(keys=[full, later, octet]))),
        (request("find", bundle, "a"), "oct|a|HS256|sig"),
        (request("find", bundle, "b"), "absent"),
        (request("find", bundle), "oct|||-"),
        (request("meta", later), "oct|a||enc"),
        (request("public", full), "JwkError.unsupportedKeyType"),
        (request("parse", dict(kty="future")), "JwkError.unsupportedKeyType"),
        (request("parse", dict(kty="RSA", n="Aw", e="Aw", oth=[])), "JwkError.unsupportedKeyType"),
        (request("parse", dict(kty="RSA", n="Aw", e="Aw")), '{"kty":"RSA","n":"Aw","e":"Aw"}'),
        (request("public", dict(kty="RSA", n="Aw", e="Aw")), "CryptoError.invalidKey"),
        (request("public", dict(keys[0]["public"], e="Ag")), "CryptoError.invalidKey"),
        (request("public", dict(keys[0]["public"], e="AQAAAAE")), "CryptoError.invalidKey"),
        (request("public", dict(keys[0]["public"], n=base64.urlsafe_b64encode(b"\xfe"*256).decode().rstrip("="))),
         "CryptoError.invalidKey"),
        (request("parse", r'{"kty": "oct", "k":"AA", "ext": 1.20e3}'), '{"kty":"oct","k":"AA","ext":1.20e3}'),
        (request("strict", r'{"name":"\ud83c\udf0d"}'), "🌍"),
        (request("strict", r'{"name":"x","nested":[{"a":1,"\u0061":2}]}'), "JsonError.syntaxError"),
        (request("strict", r'{"name":"\ud800"}'), "JsonError.invalidCharacter"),
        (request("strict", b'{"name":"\xff"}'), "JsonError.invalidCharacter"),
    ])
    for bad in [[], None, {}, dict(kty=False), {**octet, "use": "other"}, dict(octet, kid=3),
                dict(octet, key_ops=["sign", "sign"]), dict(octet, key_ops=[None]), dict(octet, alg=False),
                dict(full, key_ops=["encrypt"]), dict(later, key_ops=["verify"]), dict(octet, key_ops={}),
                r'{"kty":"oct","\u006bty":"RSA","k":"AA"}', dict(kty="RSA", n="Aw", e="AA"),
                dict(kty="RSA", n="Aw", e="AQAB", p="Ag"), dict(kty="RSA", n="AAM", e="AQAB"),
                dict(keys[1]["public"], x="AA"), dict(keys[2]["public"], y="A"*64),
                dict(keys[3]["private"], d="AA"), dict(keys[4]["public"], x="AQI"),
                dict(keys[5]["private"], d="A"), r'{"kty":"oct","k":"AA","x":1 2}',
                "["*10000 + "]"*10000, "null trailing",
                *[dict(octet, k=k) for k in ["", "A", "A+", "Z/", "AA==", "A A", "AB", "AAF", "A\nA", {}, 1]]]:
        cases.append((request("parse", bad), malformed))
    for bad in [[], {}, dict(keys=None), dict(keys=1), dict(keys=[1]), dict(keys=[octet, {}]),
                dict(keys=[dict(kty=1)]), dict(keys=[octet, dict(kty="EC", crv="future")]),
                dict(keys=[octet, dict(kty="oct")]), '{"keys":[],"keys":[]}', '{"keys":[true]}']:
        cases.append((request("set", bad), "JwkError.malformedKeySet"))
    for n in (126, 127, 128):
        doc = '{"kty":"oct","k":"AA","ext":' + "["*n + "]"*n + "}"
        cases.append((request("parse", doc), doc if n <= 127 else malformed))
    for n in (1 << 20, (1 << 20) + 1, 10 << 20):
        path = app.parent / f"size-{n}"
        src = compact(octet)
        path.write_text(src.ljust(n))
        cases.append((f"parse file {path}\n", src if n == 1 << 20 else malformed))
    run(test, app, cases)


KEYS = b'{"keys":[{"kty":"oct","k":"AQI"}]}'


class Peer(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.seen.append(self.path)
        if self.headers.get("Accept") != "application/json, application/jwk-set+json":
            self.send_error(406)
            return
        if "Authorization" in self.headers or "Cookie" in self.headers or "Referer" in self.headers:
            self.send_error(403)
            return
        if self.path.startswith("/redirect/"):
            count = int(self.path.split("/")[-1])
            self.send_response(307)
            self.send_header("Location", "/keys" if count == 1 else f"/redirect/{count - 1}")
            self.end_headers()
            return
        if self.path in ("/down", "/up"):
            self.send_response(302)
            self.send_header("Location", self.server.next_url)
            self.end_headers()
            return
        if self.path == "/delay":
            time.sleep(12)
            return
        content = KEYS if self.path != "/invalid" else b'{"keys":"oops"}'
        self.send_response(404 if self.path == "/missing" else 200)
        self.send_header("Content-Type", "text/plain" if self.path == "/text"
                         else "application/jwk-set+json; charset=utf-8")
        if self.path in ("/chunked", "/bad", "/large-chunk", "/conflict"):
            self.send_header("Transfer-Encoding", "chunked")
            if self.path == "/conflict":
                self.send_header("Content-Length", str(len(KEYS)))
            self.end_headers()
            if self.path == "/large-chunk":
                self.wfile.write(b"100001\r\n")
                return
            self.wfile.write(b"2\r\n" + content[:2] + b"\r\n")
            self.wfile.write(b"%x;test=ok\r\n" % len(content[2:]) + content[2:] + b"\r\n")
            self.wfile.write(b"0\r\n" + (b"Content-Length: 1" if self.path == "/bad" else b"X-Done: 1") + b"\r\n\r\n")
            return
        if self.path == "/limit":
            content = content.ljust(1 << 20)
        if self.path not in ("/eof", "/truncated"):
            self.send_header("Content-Length", str((1 << 20) + 1 if self.path == "/large" else len(content)))
        self.end_headers()
        if self.path != "/large":
            self.wfile.write(content)
        if self.path == "/eof" and isinstance(self.connection, ssl.SSLSocket):
            # EOF-delimited TLS requires a close_notify. A bare socket
            # close, exercised separately, truncates the message.
            self.connection.settimeout(3)
            try:
                self.connection.unwrap()
            except OSError:
                pass


@contextmanager
def peer(root, https):
    with ThreadingHTTPServer(("127.0.0.1", 0), Peer) as server:
        server.seen = []
        if https:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(root / "ec.chain", root / "ec.key")
            server.socket = ctx.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server, ("https" if https else "http") + f"://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(5)


def fetch(test, app):
    root = app.parent
    identity(root, ("ec",))
    failure = "JwkError.fetchFailed"
    with peer(root, True) as (secure, tls), peer(root, False) as (local, http):
        secure.next_url = http + "/downgrade"
        local.next_url = tls + "/keys"
        for url in (tls, http):
            cases = [(request("fetch", url + path), KEYS.decode()) for path in
                     ["/keys", "/chunked", "/eof", "/limit"]]
            if url == tls:
                cases.append((request("fetch", url + "/truncated"), failure))
            for path in ["/missing", "/large", "/text", "/invalid", "/bad", "/large-chunk", "/conflict"]:
                cases.append((request("fetch", url + path), failure))
            run(test, app, cases, SSL_CERT_FILE=str(root / "root.pem"), SSL_CERT_DIR=str(root / "empty"))
        cases = [(request("fetch", url), failure) for url in (
            "ftp://127.0.0.1/keys", "http://example.invalid/keys?secret=hidden", http + "/redirect/1",
            http.replace("://", "://secret@") + "/credentials", tls + "/redirect/4", tls + "/down")]
        cases += [(request("fetch", url), KEYS.decode()) for url in (http + "/up", tls + "/redirect/3")]
        run(test, app, cases, SSL_CERT_FILE=str(root / "root.pem"))
        test.assertNotIn("/downgrade", local.seen)
        test.assertNotIn("/credentials", local.seen)
        run(test, app, [(request("fetch", tls + "/untrusted"), failure)],
            SSL_CERT_FILE=str(root / "empty"), SSL_CERT_DIR=str(root / "empty"))
        test.assertNotIn("/untrusted", secure.seen)
        start = time.monotonic()
        run(test, app, [(request("fetch", http + "/delay"), failure)])
        test.assertGreaterEqual(time.monotonic() - start, 9)
        test.assertLess(time.monotonic() - start, 14)


if __name__ == "__main__":
    import sys
    import unittest

    fetch(unittest.TestCase(), Path(sys.argv[1]))
    print("JWKS transfer checks passed")
