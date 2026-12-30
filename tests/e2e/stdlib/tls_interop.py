"""Loopback TLS peer for the Run SDK. Only standard Python modules and openssl.

Keys are created under the caller's temporary directory. No host trust
store, private test key in the checkout or external service is required.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
from pathlib import Path
import selectors
import shutil
import socket
import ssl
import subprocess
import sys
import time
import unittest


def peer_python():
    # Some macOS installations ship Python linked to an older LibreSSL.
    # A missing TLS 1.3 peer is a hard failure, never a skipped check.
    override = os.environ.get("RUN_TLS_PYTHON")
    if override:
        return override
    if ssl.HAS_TLSv1_3:
        return sys.executable
    for minor in range(16, 8, -1):
        path = shutil.which(f"python3.{minor}")
        if path and subprocess.run([path, "-c", "import ssl,sys; sys.exit(not ssl.HAS_TLSv1_3)"],
                                   timeout=10).returncode == 0:
            return path
    raise RuntimeError("set RUN_TLS_PYTHON to an interpreter with TLS 1.3 support")


def identity(root, names=("ec", "rsa")):
    def command(*args):
        result = subprocess.run(["openssl", *args], cwd=root, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=30, stdin=subprocess.DEVNULL)
        if result.returncode:
            raise RuntimeError(f"openssl {args[0]} exited {result.returncode}: {result.stderr.decode()}")

    (root / "cert.cnf").write_text("""[req]
distinguished_name = subject
prompt = no
[subject]
CN = localhost
[ca]
basicConstraints = critical,CA:TRUE
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
[leaf]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = DNS:localhost,IP:127.0.0.1
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
""")
    command("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", "root.key")
    command("req", "-new", "-x509", "-key", "root.key", "-sha256", "-config", "cert.cnf",
            "-extensions", "ca", "-set_serial", "1", "-days", "3", "-out", "root.pem", "-subj", "/CN=Run CA")
    for i, name in enumerate(names):
        if name == "rsa":
            command("genrsa", "-out", "rsa.raw", "2048")
            if b"BEGIN RSA PRIVATE KEY" not in (root / "rsa.raw").read_bytes():
                command("rsa", "-in", "rsa.raw", "-traditional", "-out", "pkcs1")
                (root / "pkcs1").replace(root / "rsa.raw")
        else:
            curve = {"ec": "prime256v1", "p384": "secp384r1", "p521": "secp521r1"}[name]
            command("ecparam", "-name", curve, "-genkey", "-noout", "-out", name + ".raw")
        command("pkcs8", "-topk8", "-nocrypt", "-in", name + ".raw", "-out", name + ".key")
        command("req", "-new", "-key", name + ".key", "-sha256", "-out", "leaf.csr", "-config", "cert.cnf")
        command("x509", "-req", "-in", "leaf.csr", "-days", "2", "-sha256", "-CA", "root.pem",
                "-CAkey", "root.key", "-set_serial", str(i + 2), "-extfile", "cert.cnf",
                "-extensions", "leaf", "-out", name + ".pem")
        (root / (name + ".chain")).write_bytes(
            (root / (name + ".pem")).read_bytes() + (root / "root.pem").read_bytes())


def bound(process):
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        if not selector.select(timeout=15):
            raise TimeoutError("server failed to report its bound address")
    line = process.stdout.readline().decode().strip()
    if not line.startswith("127.0.0.1:"):
        raise RuntimeError(f"failed to bind to loopback ({line})")
    return "127.0.0.1", int(line.split(":")[-1])


@contextmanager
def server_process(command, *, env=None):
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) as proc:
        try:
            yield proc, bound(proc)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def incoming(ssl_context, conn, expect_failure):
    try:
        with ssl_context.wrap_socket(conn, server_side=True) as peer:
            data = bytearray()
            while len(data) < len(PAYLOAD):
                part = peer.recv(8192)
                if not part:
                    raise EOFError("missing application data")
                data.extend(part)
            if data != PAYLOAD:
                raise AssertionError("mismatched client payload")
            peer.sendall(data)
            answer = (peer.version(), peer.selected_alpn_protocol(), peer.cipher()[0])
            peer.unwrap().close()
            return answer
    except (OSError, EOFError):
        if not expect_failure:
            raise
        return None


PAYLOAD = b"hello" + bytes(range(256)) * 150
TLS12 = ssl.TLSVersion.TLSv1_2
TLS13 = ssl.TLSVersion.TLSv1_3


def peer_context(server, key, version, group="", cipher="", protocols=("h2", "http/1.1")):
    if server:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(key + ".chain", key + ".key")
    else:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations("root.pem")
    ctx.minimum_version = ctx.maximum_version = version
    if group:
        ctx.set_ecdh_curve(group)
    if cipher:
        ctx.set_ciphers(cipher)
    if protocols:
        ctx.set_alpn_protocols(list(protocols))
    return ctx


class Interop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (Path.cwd() / "payload").write_bytes(PAYLOAD)

    def assert_session(self, stdout, version, count, host, protocol, cipher):
        lines = stdout.decode().splitlines()
        self.assertEqual(len(lines), 3, lines)
        parts = lines[0].split(" ")
        self.assertEqual(len(parts), 6, lines)
        suites = {
            "TLS_AES_128_GCM_SHA256": 0x1301, "TLS_AES_256_GCM_SHA384": 0x1302,
            "TLS_CHACHA20_POLY1305_SHA256": 0x1303, "ECDHE-ECDSA-AES128-GCM-SHA256": 0xc02b,
            "ECDHE-ECDSA-AES256-GCM-SHA384": 0xc02c, "ECDHE-RSA-AES128-GCM-SHA256": 0xc02f,
            "ECDHE-RSA-AES256-GCM-SHA384": 0xc030, "ECDHE-RSA-CHACHA20-POLY1305": 0xcca8,
            "ECDHE-ECDSA-CHACHA20-POLY1305": 0xcca9,
        }
        self.assertEqual(parts, [str(int(version)), str(suites[cipher]), "true", host, protocol, str(count)])
        self.assertEqual(lines[1:], ["TlsError.connectionClosed", str(len(PAYLOAD))])

    def client(self, name, version, group="", cipher="", mode="client", trust="root.pem",
               host="localhost", protocol="h2", error=None, preference="-"):
        ctx = peer_context(True, name, version, group, cipher)
        sni = []
        ctx.set_servername_callback(lambda conn, name, ctx: sni.append(name))
        with socket.socket() as sock, ThreadPoolExecutor(max_workers=1) as workers:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            sock.settimeout(10)

            def serve():
                with sock.accept()[0] as conn:
                    conn.settimeout(600 if mode == "bulk" else 15)
                    return incoming(ctx, conn, bool(error))

            peer = workers.submit(serve)
            result = subprocess.run([APP, mode, f"127.0.0.1:{sock.getsockname()[1]}",
                                     trust, host, "771", "772", protocol, preference],
                                    capture_output=True, timeout=630 if mode == "bulk" else 30)
            self.assertEqual((result.returncode, result.stderr), (0, b""), result.stdout)
            if error:
                self.assertEqual(result.stdout.decode().strip(), error)
                self.assertIsNone(peer.result())
                return
            negotiated, selected, suite = peer.result()
            if cipher:
                self.assertEqual(suite, cipher)
            self.assertEqual(negotiated, "TLSv1.3" if version == TLS13 else "TLSv1.2")
            self.assertEqual(selected, protocol)
            # The callback may run for both ClientHellos on group retry.
            self.assertIn(len(sni), (1, 2) if group and version == TLS13 else (1,))
            self.assertEqual(sni, [None if host == "-" else host] * len(sni))
            self.assert_session(result.stdout, version, 2, "127.0.0.1" if host == "-" else host, protocol, suite)

    def server(self, name, version, group="", cipher="", mismatch=False, mode="server"):
        ctx = peer_context(False, name, version, group, cipher)
        protos = "other" if mismatch else "h2,http/1.1"
        command = [APP, mode, "127.0.0.1:0", name + ".chain", name + ".key", "771", "772", protos]
        with server_process(command) as (proc, addr):
            with socket.create_connection(addr, timeout=15) as raw:
                if mismatch:
                    with self.assertRaises(ssl.SSLError):
                        ctx.wrap_socket(raw, server_hostname="localhost")
                else:
                    with ctx.wrap_socket(raw, server_hostname="localhost", suppress_ragged_eofs=False) as peer:
                        peer.sendall(PAYLOAD)
                        self.assertEqual(peer.selected_alpn_protocol(), "h2")
                        suite = peer.cipher()[0]
                        data = bytearray()
                        while True:
                            part = peer.recv(266)
                            if not part:
                                break
                            data.extend(part)
                        self.assertEqual(data, PAYLOAD)
            out, err = proc.communicate(timeout=15)
            self.assertEqual((proc.returncode, err), (0, b""), out)
            if mismatch:
                self.assertEqual(out, b"TlsError.noApplicationProtocol\n")
            else:
                self.assert_session(out, version, 0, "localhost", "h2", suite)

    def test_interoperability(self):
        for case in [
                ("ec", TLS13), ("rsa", TLS13), ("p384", TLS13), ("p521", TLS13),
                ("ec", TLS13, "prime256v1"),  # HelloRetryRequest from the Python peer
                ("ec", TLS12, "", "ECDHE-ECDSA-AES128-GCM-SHA256"),
                ("rsa", TLS12, "", "ECDHE-RSA-AES256-GCM-SHA384"),
                ("ec", TLS12, "prime256v1", "ECDHE-ECDSA-CHACHA20-POLY1305"),
                ("rsa", TLS12, "", "ECDHE-RSA-CHACHA20-POLY1305")]:
            for role in (self.client, self.server):
                with self.subTest(case=case, role=role.__name__):
                    role(*case)
        self.client("ec", TLS13, host="-", mode="dial")
        self.client("ec", TLS13, mode="connected")
        self.server("ec", TLS13, mode="accepted")
        self.client("rsa", TLS12, "prime256v1", "ECDHE-RSA-AES128-GCM-SHA256", preference="49199")

    def test_rejected(self):
        self.client("ec", TLS13, host="incorrect.example", error="TlsError.certificateRejected")
        self.client("ec", TLS12, trust="rsa.pem", error="TlsError.certificateRejected")
        self.server("ec", TLS13, mismatch=True)
        self.server("rsa", TLS12, mismatch=True)
        for args, err in [
                (["udp", "localhost:0", "-", "-", "771", "772", "-"], "NetError.invalidAddress"),
                (["client", "localhost:0", "-", "-", "770", "771", "-"], "TlsError.protocolVersionMismatch"),
                (["client", "localhost:0", "-", "-", "772", "771", "-"], "TlsError.protocolVersionMismatch"),
                (["client", "localhost:0", "-", "-", "771", "772", "x" * 256], "TlsError.illegalParameter")]:
            run = subprocess.run([APP, *args], capture_output=True, check=True, timeout=10)
            self.assertEqual(run.stdout.decode().strip(), err)
            self.assertEqual(run.stderr, b"")

    def test_record_errors(self):
        # A loopback peer sends one deliberately malformed record. Reject
        # plaintext, length overflow, bad versions and missing Finished.
        for mode, record, expected in [
                ("client", b"HTTP/1.1 200 OK\r\n\r\n", "TlsError.protocolVersionMismatch"),
                ("client", b"\x16\x03\x03\x40\x01", "TlsError.recordOverflow"),
                ("client", b"\x16\x03\x02\x00\x01\x00", "TlsError.protocolVersionMismatch"),
                ("client", b"\x16\x03\x03\x00\x04\x02\xff\xff\xff", "TlsError.decodeError"),
                ("client", b"\x16\x03\x03\x00\x04\x14\x00\x00\x00", "TlsError.alertUnexpectedMessage"),
                ("client", b"\x16\x03\x03\x00\x03\x02", "TlsError.unexpectedEof"),
                ("timeout", b"", "NetError.timeout")]:
            with self.subTest(expected=expected), socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                sock.listen()
                sock.settimeout(5)
                with subprocess.Popen([APP, mode, f"127.0.0.1:{sock.getsockname()[1]}",
                                       "root.pem", "localhost", "771", "772", "-"],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                    try:
                        with sock.accept()[0] as raw:
                            raw.settimeout(5)
                            header = raw.recv(5, socket.MSG_WAITALL)
                            self.assertEqual(header[0], 22)
                            raw.recv(int.from_bytes(header[3:], "big"), socket.MSG_WAITALL)
                            if record:
                                raw.sendall(record)
                                raw.shutdown(socket.SHUT_WR)
                            out, err = proc.communicate(timeout=10)
                        self.assertEqual((proc.returncode, err, out.decode().strip()), (0, b"", expected))
                    finally:
                        if proc.poll() is None:
                            proc.kill()


if __name__ == "__main__":
    APP = Path(sys.argv.pop(1)).resolve()
    os.chdir(APP.parent)
    if not ssl.HAS_TLSv1_3:
        raise RuntimeError("TLS checks require Python ssl with TLS 1.3")
    if sys.argv[1:] == ["--bulk"]:
        PAYLOAD = bytes(range(256)) * 40960
        Interop.setUpClass()
        for cipher in ("ECDHE-ECDSA-CHACHA20-POLY1305", "ECDHE-ECDSA-AES128-GCM-SHA256"):
            start = time.monotonic()
            Interop().client("ec", TLS12, cipher=cipher, mode="bulk")
            print(cipher, len(PAYLOAD), "bytes each way", round(time.monotonic() - start, 3), "seconds", flush=True)
    else:
        unittest.main()
