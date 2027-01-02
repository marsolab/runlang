"""Check a source installation, including native-only and explicit C output."""
import base64
import calendar
from decimal import Decimal, localcontext
import gzip
import hashlib
import html.entities
import io
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import math
import os
import random
import struct
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
import zlib


ROOT = Path(__file__).resolve().parents[2]
RUN = Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run"))

# All packages must build natively. Also check the optional C export,
# including the diagnostic and absence of output for native-only constructs.
C_DIAGNOSTICS = {
    "asm": "__builtin_cpu_has_feature",
    "cli": "expected errors.new(message) in a failable function",
    "log": "unsupported native type 'os.File'",
    "net/grpc": "protected callbacks require native code",
    "net/http": "unsupported native type 'os.File'",
    "net/http2": "unsupported native type 'os.File'",
    "net/internal/h2": "protected callbacks require native code",
    "numa": "__builtin_numa_node_count",
    "os": "unknown receiver or missing import syscall",
    "testing": "unsupported native call os.removeAll",
    "text/template": ", found any",
}


def shipped_sources():
    return sorted(p for p in (ROOT / "src/library").rglob("*.run")
                  if not p.name.endswith("_test.run"))


FIXTURES = ROOT / "tests/e2e/stdlib"
# Drivers that import the SDK packages instead of joining one.
MAIN_FIXTURES = {"crypto_vectors", "crypto_client", "hashes", "ciphers", "scrypt"}


def crypto_case(name, fixture=None, *, include_hex=True):
    """Run either an SDK client or a driver alongside the actual package."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = "main" if name in MAIN_FIXTURES else name
        if package != "main":
            lib = ROOT / "src/library/crypto"
            if package != "crypto":
                lib /= package
            for src in lib.glob("*.run"):
                if not src.name.endswith("_test.run"):
                    shutil.copy(src, root / ("library_" + src.name))
        source = FIXTURES / ((fixture or name) + ".run")
        shutil.copy(source, root / source.name)
        # Generated vector fixtures already define their own hex helpers.
        if include_hex:
            helper = (FIXTURES / "show_hex.run").read_text()
            (root / "hex.run").write_text(helper.replace("package main", "package " + package, 1))
        app = root / ("app.exe" if os.name == "nt" else "app")
        build = subprocess.run([RUN.resolve(), "build", "--no-dce", "-o", app, root],
                               env={**os.environ, "PATH": ""}, capture_output=True,
                               text=True, timeout=180)
        if build.returncode:
            raise AssertionError(f"{name} failed to build: {build.stderr}")
        result = subprocess.run([app], cwd=root, capture_output=True, text=True, timeout=420)
        if result.returncode or result.stderr:
            raise AssertionError(f"{name} exited {result.returncode}: {result.stderr}")
        return result.stdout.splitlines()


class StdlibChecks(unittest.TestCase):
    def test_crypto_conformance(self):
        subprocess.run([sys.executable, ROOT / "tests/e2e/crypto_findings.py", "--required"], check=True)

    def test_native_crypto_vectors(self):
        # The streaming driver prints a single write, then a multi-write sum
        # with a prefix after reset. Some APIs also expose a fixed-array sum.
        expected = []
        for name, mode, digest in json.loads((FIXTURES / "crypto_vectors.json").read_text()):
            self.assertIn(mode, {"once", "both", "stream"})
            if mode in {"once", "both"}:
                expected.append((name + " one-shot", digest))
            if mode in {"both", "stream"}:
                expected.append((name + " single write", digest))
                expected.append((name + " multiple writes", "2a" + digest))
        actual = crypto_case("crypto_vectors")
        self.assertEqual(len(actual), len(expected))
        for (name, digest), line in zip(expected, actual):
            with self.subTest(vector=name):
                self.assertEqual(line, digest)
        print(f"Compared {len(actual)} native hash and PBKDF2 results")

    def test_public_aead(self):
        # RFC 8439 section 2.8.2, Appendix A.5 and draft XChaCha A.3.1.
        expected = json.loads((FIXTURES / "chacha20poly1305.json").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_fixture("aead", Path(tmp)), expected[-8:-2])

    def test_native_crypto_wrappers(self):
        # BLAKE3 empty input and RFC 5869 Appendix A.1.
        okm = ("3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf"
               "34007208d5b887185865")
        self.assertEqual(crypto_case("crypto"), [
            "af1349b9f5f9a1a6a0404dea36dcc9499bcb25c9adc112b7cc9a93cae41f3262",
            "077709362c2e32df0ddc3f0dc47bba6390b6c73bb50f9c3122ec844ad7c2b3e5",
            okm, okm,
        ])
        # RFC 7914 section 12, first three scrypt vectors and invalid N.
        self.assertEqual(crypto_case("scrypt"), [
            "77d6576238657b203b19ca42c18a0497f16b4844e3074ae8dfdffa3fede21442"
            "fcd0069ded0948f8326a753a0fc81f17e8d3e0fb2e0d3628cf35e20c38d18906",
            "fdbabe1c9d3472007856e7190d01e9fe7c6ad7cbc8237830e77376634b373162"
            "2eaf30d92e22a3886ff109279d9830dac727afb94a83ee6d8360cbdfa2cc0640",
            "7023bdcb3afd7348461c06cd81fd38ebfda8fbba904f8e3ea9b543f6545da1f2"
            "d5432955613f0fcf62d49705242a9af9e61e85dc0d651e40dfcf017b45575887",
            "CryptoError.invalidParameter",
        ])

    def verify_signature(self, root, spki, signature, *options, digest="sha256", message=b"interoperability"):
        key, sig = root / "public.der", root / "signature.der"
        key.write_bytes(bytes.fromhex(spki))
        sig.write_bytes(bytes.fromhex(signature))
        result = subprocess.run(["openssl", "dgst", "-" + digest, "-keyform", "DER", "-verify", key,
                                 "-signature", sig, *options], input=message,
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_crypto_streams(self):
        import hmac
        # RFC 8439 block 1, libsodium XChaCha20, BLAKE3 and HMAC-BLAKE3
        # from Python blake3, and Argon2i/d from libargon2 via argon2-cffi.
        mac = hmac.digest(b"\xaa" * 131, b"Test Using Larger Than Block-Size Key - Hash Key First", "sha256")
        prk = hmac.digest(b"salt", b"input", "sha256")
        output = block = b""
        for i in range(1, 4):
            block = hmac.digest(prk, block + b"info" + bytes([i]), "sha256")
            output += block
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self.run_fixture("crypto_streams", root), [
                "10f1e7e4d13b5915500fdd1fa32071c4c7d1f4c733c068030422aa9ac3d46c4e"
                "d2826446079faa0914c2d705d98b02a2b5129cd1de164eb9cbd083e8a2503c4e",
                "9ec20f7f90d28dae334426cecb52a8e84b4728a5fdd61deb7f1a3fb63dadf559"
                "5e06b6e441670964d595ae59cf21536271bae2594774fb19079b933d8fe744f4b2",
                "CryptoError.invalidParameter",
                "af1349b9f5f9a1a6a0404dea36dcc9499bcb25c9adc112b7cc9a93cae41f3262",
                "f29a8885094f8eead51592a6f744a2a3d1626640d892f1e621b7097ca747557a",
                "d44b8be5ecc1ec820e954d3fa42f4659bb6c2cc77f3d1de4f9d7874347ba0c259d",
                "18e549e315f5b08249fd5f2a048fa6de6a2bb9c971ffc6e53b2c5eaa5e00d3d8ba",
                mac.hex(), "2a" + mac.hex(), prk.hex(), output[:79].hex(),
            ] + ["CryptoError.invalidParameter"] * 3)
            end = subprocess.run([root / "crypto_streams", "--end"], capture_output=True, timeout=10)
            self.assertNotEqual(end.returncode, 0)
            self.assertIn(b"chacha20: counter exhausted", end.stderr)

    def test_random_subtle(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_fixture("random_subtle", Path(tmp)),
                             ["comparison ok", "bounds ok"] + ["invalidArgument"] * 5)

    def test_jwt_public(self):
        import hmac

        def integer(part):
            n = part.lstrip(b"\x00") or b"\x00"
            if n[0] >= 128:
                n = b"\x00" + n
            return bytes([2, len(n)]) + n

        def decode(s):
            return base64.urlsafe_b64decode(s + "==")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "jwt_public"
            build = subprocess.run([RUN.resolve(), "build", "-o", app, FIXTURES / "jwt_public.run"],
                                   env=dict(os.environ, PATH=""), capture_output=True, timeout=180)
            self.assertEqual(build.returncode, 0, build.stderr)
            result = subprocess.run([app], capture_output=True, text=True, timeout=420)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            seen = []
            errors = []
            for line in result.stdout.splitlines():
                if line.startswith("JwtError."):
                    errors.append(line)
                    continue
                alg, *keys, raw = line.split()
                seen.append(alg)
                header, payload, signature = raw.split(".")
                self.assertEqual(json.loads(decode(header)), {"alg": alg, "typ": "JWT"})
                self.assertEqual(json.loads(decode(payload)), {
                    "iss": "Run", "sub": "雪", "aud": ["api", "client"], "exp": 4102444800, "iat": 123,
                })
                signed = (header + "." + payload).encode()
                sig = decode(signature)
                digest = "sha" + alg[2:]
                if alg.startswith("HS"):
                    secret = b"0123456789012345678901234567890123456789012345678901234567890123"
                    self.assertEqual(hmac.digest(secret, signed, digest), sig)
                elif alg == "EdDSA":
                    # Python cryptography, Ed25519PrivateKey with seed bytes(range(32)).
                    self.assertEqual(sig.hex(), "9ed3efd38baa0b9ba92e5d75fdc01e959739166a089ac42b9d1d5083f9b6bc42"
                                     "f174f7541f1cf539d7d6662109b3afc6d750c1902f3e693808e2c3b8224ced04")
                elif alg.startswith("ES"):
                    n = int(alg[2:]) // 8
                    self.assertEqual(len(sig), 2 * n)
                    spki = ("3059301306072a8648ce3d020106082a8648ce3d030107034200" if n == 32
                            else "3076301006072a8648ce3d020106052b81040022036200")
                    pair = integer(sig[:n]) + integer(sig[n:])
                    der = bytes([48, len(pair)]) + pair
                    self.verify_signature(root, spki + keys[0], der.hex(), digest=digest, message=signed)
                else:
                    key = "30820122300d06092a864886f70d01010105000382010f003082010a0282010100" + keys[0] + "0203010001"
                    self.verify_signature(root, key, sig.hex(), digest=digest, message=signed)
            self.assertEqual(seen, ["HS256", "HS384", "HS512", "ES256", "ES384", "EdDSA", "RS256", "RS384", "RS512"])
            self.assertEqual(errors, ["JwtError.expiredToken"] * 2 + ["JwtError.invalidKey"] * 2)

    def test_rsa_public(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Key generation time varies with the OS entropy stream.
            app = root / "rsa_public"
            build = subprocess.run([RUN.resolve(), "build", "-o", app, FIXTURES / "rsa_public.run"],
                                   env=dict(os.environ, PATH=""), capture_output=True, timeout=180)
            self.assertEqual(build.returncode, 0, build.stderr)
            result = subprocess.run([app], capture_output=True, text=True, timeout=420)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            invalid, n, pkcs, pss, implicit = result.stdout.splitlines()
            self.assertEqual(invalid, "CryptoError.invalidKeyLength")
            # SubjectPublicKeyInfo, 2048-bit modulus and public exponent 65537.
            key = "30820122300d06092a864886f70d01010105000382010f003082010a0282010100" + n + "0203010001"
            self.verify_signature(root, key, pkcs)
            for signature in (pss, implicit):
                self.verify_signature(root, key, signature, "-sigopt", "rsa_padding_mode:pss", "-sigopt", "rsa_pss_saltlen:32")

    def test_elliptic_public(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lines = self.run_fixture("elliptic_public", root)
            self.assertEqual(len(lines), 8)
            for index, spki in [(0, "3059301306072a8648ce3d020106082a8648ce3d030107034200"),
                                (2, "3076301006072a8648ce3d020106052b81040022036200"),
                                (4, "30819b301006072a8648ce3d020106052b8104002303818600")]:
                point, sig = lines[index + 1].split()
                self.verify_signature(root, spki + point, sig)
                self.verify_signature(root, spki + point, lines[index], digest=("sha256", "sha384", "sha512")[index // 2])
            # RFC 8032 section 7.1 and RFC 7748 section 6.1.
            self.assertEqual(lines[6], "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a "
                             "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
                             "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
            self.assertEqual(lines[7], "8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a "
                             "4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742")

    def test_native_nist_vectors(self):
        # ECDSA, ECDH and RSA against RFC, NIST CAVS, pyca and Wycheproof data,
        # with negative cases. gen_nist_vectors.py writes the fixtures and
        # nist_vectors.json; crypto_vectors.md lists the sources.
        expected = json.loads((FIXTURES / "nist_vectors.json").read_text())
        for name in ("ecdsa", "ecdh", "rsa"):
            with self.subTest(package=name):
                self.assertEqual(crypto_case(name, include_hex=False), expected[name])
                print(f"Compared {len(expected[name])} native {name} results")

    def test_native_symmetric_vectors(self):
        # SHA-1, MD5, SHA-3, AES and the cipher modes against RFC, FIPS,
        # SP 800-38A, GCM specification and NIST CAVP data, with negative
        # cases. gen_symmetric_vectors.py writes the fixtures and
        # symmetric_vectors.json; crypto_vectors.md lists the sources.
        expected = json.loads((FIXTURES / "symmetric_vectors.json").read_text())
        for name in ("hashes", "ciphers"):
            with self.subTest(fixture=name):
                self.assertEqual(crypto_case(name, include_hex=False), expected[name])
                print(f"Compared {len(expected[name])} native {name} results")

    def test_shipped_sources(self):
        files = shipped_sources()
        self.assertTrue(files)
        # A source package may span multiple compilation units. Passing only
        # one file would drop all sibling declarations from the check.
        for path in sorted({f.parent for f in files}):
            with self.subTest(source=path.relative_to(ROOT)):
                result = subprocess.run([RUN, "check", path], capture_output=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_shipped_objects(self):
        self.check_objects(export=False)

    def test_explicit_c_exports(self):
        self.check_objects(export=True)

    def check_objects(self, export):
        built, rejected = set(), set()
        packages = sorted({p.parent for p in shipped_sources()})
        self.assertTrue(packages)
        for package in packages:
            name = package.relative_to(ROOT / "src/library").as_posix()
            with self.subTest(package=name), tempfile.TemporaryDirectory() as tmp:
                obj, code = Path(tmp) / "library.o", Path(tmp) / "library.c"
                flags = ["--emit-c", code] if export else []
                result = subprocess.run([RUN.resolve(), "build", "-c", "--no-dce", *flags,
                                         "-o", obj, package], capture_output=True, timeout=90,
                                        env={**os.environ, "PATH": ""})
                if result.returncode:
                    self.assertTrue(export and name in C_DIAGNOSTICS, result.stderr)
                    self.assertIn(C_DIAGNOSTICS[name], result.stderr.decode(errors="replace"))
                    # Unsupported input must fail before either file is written.
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertTrue(result.stderr.strip())
                    self.assertFalse(code.exists(), result.stderr)
                    self.assertFalse(obj.exists(), result.stderr)
                    rejected.add(name)
                    print(f"Expected C export diagnostic for {name}", flush=True)
                    continue
                if export:
                    self.assertGreater(code.stat().st_size, 0)
                    subprocess.run(["clang", "-std=gnu11", "-fsyntax-only", "-I", ROOT / "stage0/runtime",
                                    "-Werror=incompatible-pointer-types", "-Werror=implicit-function-declaration",
                                    code], check=True, timeout=120)
                else:
                    self.assertFalse(code.exists())
                self.assertGreater(obj.stat().st_size, 0)
                built.add(name)
                if not export:
                    print(f"PASS {name}", flush=True)
        self.assertEqual(len(built) + len(rejected), len(packages))
        self.assertEqual(rejected, set(C_DIAGNOSTICS) if export else set())
        if export:
            print(f"{len(built)} C exports syntax-checked, {len(rejected)} expected diagnostics")
        else:
            print(f"{len(built)} standard library packages built as native objects without a C compiler")

    def test_native_no_dce_examples(self):
        # Run native-only features separately from the optional C exporter.
        cases = [
            ("context", None, "live live true true\n10 42 keep true\ncancelled live live\n"
             "cancelled cancelled cancelled cancelled\nlive true\ndeadline deadline deadline true\n"
             "deadline deadline deadline live\n9223372036854775807 -9223372036854775808\n"
             "deadline deadline\ntrue\n200 cancelled\n", ""),
            # Go encoding/csv with FieldsPerRecord = -1. Run also quotes
            # a sole empty field to distinguish its record from a blank line.
            ("csv_records", None,
             "4 a b\nx;\" m\n#still\nn\n1 0\ntrue 🙂 end\n"
             "4 a b\nx;\" m\n#still\nn\n1 0\ntrue 🙂 end\n"
             "CsvError.quote_error\nx\nCsvError.quote_error\n"
             "CsvError.quote_error\nok\nCsvError.quote_error\n"
             "CsvError.parse_error\nCsvError.parse_error\n"
             "1048576 257\n257\n10000 b\n"
             "true\ntrue\n2 11 b\"d true 0\na,b \u3000界 1\n"
             "CsvError.write_error\ntrue\nCsvError.write_error\n3\n", ""),
            ("defaults", None, "17 42 0 0\ntrue false\ntrue\n", ""),
            ("dynamic", None, "run 18 true\n", ""),
            ("metrics", None, "# TYPE queries counter\nqueries 42\ninvalidArgument\n", ""),
            ("log", None, "redirected10\n", "INFO ready port=42\n"),
            ("fnv", None, "1335831723 4\n2166136261\n11831194018420276491 8\n", ""),
            ("bindings", None, "true false\nCryptoError.invalidKeyLength\n118 184 224 173\n0\n", ""),
            ("panic", None, "", "stop 42\n"),
        ]
        for name, package, stdout, stderr in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                src = ROOT / "tests/e2e/stdlib" / (name + ".run")
                if package:
                    shutil.copy(ROOT / "src/library" / package / (name + ".run"), root / "library.run")
                    shutil.copy(src, root / "main.run")
                    src = root
                app = root / ("app.exe" if os.name == "nt" else "app")
                result = subprocess.run(
                    [RUN.resolve(), "build", "--no-dce", "-o", app, src],
                    env={**os.environ, "PATH": ""}, capture_output=True, text=True, timeout=120,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                result = subprocess.run([app], cwd=root, capture_output=True, text=True, timeout=15)
                if name == "panic":
                    self.assertNotEqual(result.returncode, 0)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((result.stdout, result.stderr), (stdout, stderr))

    def test_x509(self):
        # Fixed certificates, no network, no dependency on the wall clock or
        # the machine's trust store. Generate fixtures with gen_certificate_vectors.py.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for label, encoded in json.loads((FIXTURES / "certificates.json").read_text()).items():
                data = base64.b64decode(encoded, validate=True)
                (root / label).write_bytes(data)
                (root / (label + ".pem")).write_bytes(
                    b"-----BEGIN CERTIFICATE-----\n" + base64.encodebytes(data) + b"-----END CERTIFICATE-----\n")
            leaf = (root / "leaf").read_bytes()
            self.assertEqual(self.run_fixture("x509", root, "--fields", root / "leaf"), [
                "CN=snow 雪, O=Run tests, OU=Interoperability, C=GB",
                "CN=intermediate, O=Run tests, OU=Interoperability, C=GB",
                "2020 2060 false 65", "true true false", "true false",
                "api.example.test,*.dev.example.test me@example.test 2",
                "https://api.example.test/ 1.2.3.4",
                "http://ocsp.test http://ca.test http://crl.test", "2 1 20 20",
            ])

            def run(*args, bundle="missing", directory=""):
                env = dict(os.environ, SSL_CERT_FILE=bundle, SSL_CERT_DIR=directory)
                result = subprocess.run([root / "x509", *args], cwd=root, capture_output=True,
                                        env=env, timeout=30, text=True, encoding="utf-8")
                self.assertEqual((result.returncode, result.stderr), (0, ""), args)
                return result.stdout.splitlines()

            def verify(label, expected="true", ca="root", chain="-", host="api.example.test", mode="", **kw):
                with self.subTest(leaf=label, root=ca, intermediates=chain, host=host, mode=mode):
                    self.assertEqual(run(label, ca, chain, host, mode, **kw),
                                     [expected if expected == "true" else "CertError." + expected])

            for host in ("api.example.test", "Api.EXAMPLE.TEST.", "a.dev.example.test",
                         "127.0.0.1", "2001:db8::1", "[2001:0db8::1]", ""):
                verify("leaf", chain="intermediate", host=host)
            for host in ("x.y.dev.example.test", "dev.example.test", "x.api.example.test",
                         ".dev.example.test", "api.example.test..", "127.00.0.1", "::1", "snow 雪"):
                verify("leaf", "nameNotAllowed", chain="intermediate", host=host)
            verify("leaf", chain="other,intermediate")
            verify("leaf", "invalidSignature", chain="other")
            verify("leaf", "untrustedRoot")
            verify("leaf", "untrustedRoot", ca="-", chain="intermediate,root")
            verify("leaf", chain="intermediate", mode="modified")
            verify("leaf", "nameNotAllowed", chain="intermediate", host="changed.example", mode="modified")
            (root / "tampered").write_bytes(leaf[:-1] + bytes([leaf[-1] ^ 1]))
            verify("tampered", "invalidSignature", chain="intermediate")
            (root / "modified").write_bytes(leaf.replace(b"snow", b"Snow"))
            verify("modified", "invalidSignature", chain="intermediate")
            for label, error in (("nosan", "nameNotAllowed"), ("unknown", "malformedCertificate"),
                                 ("expired", "expiredCertificate"), ("future", "expiredCertificate"),
                                 ("short", "incompatibleUsage"), ("client", "incompatibleUsage")):
                verify(label, error)
            verify("client", mode="client")
            verify("wild", "nameNotAllowed", host="api.test")
            for issuer in ("noissue", "notca"):
                verify(issuer + "_leaf", "incompatibleUsage", chain=issuer)
            verify("extra_leaf", "incompatibleUsage", chain="extra,intermediate")
            verify("within", chain="limited")
            for prefix in ("ip", "mail", "uri", "dns", "deny"):
                verify(prefix + "_excluded", "nameNotAllowed", chain="limited")
            for prefix in ("pss", "rsa"):
                for bits in (256, 384, 512):
                    verify(prefix + str(bits))
            verify("ecleaf", ca="ecroot")
            verify("ec512", ca="ecroot")
            verify("p521leaf", ca="p521root")
            verify("largeleaf", ca="largeroot")
            verify("edleaf", ca="edroot")

            self.assertEqual(run("--system", bundle="root.pem"), ["2 1 true"])
            (root / "trust").mkdir()
            shutil.copy(root / "root.pem", root / "trust" / "bundle")
            self.assertEqual(run("--system", bundle="", directory="missing:trust"), ["2 1 true"])
            verify("leaf", ca="system", chain="intermediate", bundle="root.pem")
            verify("leaf", "untrustedRoot", ca="system", chain="intermediate")
            verify("leaf", "untrustedRoot", ca="system", chain="intermediate", bundle="leaf")
            with (root / "oversized").open("wb") as f:
                f.write((root / "root.pem").read_bytes())
                f.truncate(33554433)
            self.assertEqual(run("--system", bundle="oversized"), ["CertError.untrustedRoot"])
            reference = subprocess.run(["openssl", "verify", "-attime", "1893456000", "-CAfile", "root.pem",
                                        "-untrusted", "intermediate.pem", "-purpose", "sslserver", "leaf.pem"],
                                       cwd=root, capture_output=True, timeout=10)
            self.assertEqual(reference.returncode, 0, reference.stderr)
            self.assertIn(b"leaf.pem: OK", reference.stdout)

            def batch(action, valid, invalid):
                payload = [base64.b64encode(b) for b in valid + invalid]
                (root / "samples").write_bytes(b"\n".join(payload + [b"-"]))
                self.assertEqual(run(action, "samples"), ["snow 雪"] * len(valid) +
                                 ["CertError.malformedCertificate"] * len(invalid))

            self.assertEqual(leaf[:2], b"\x30\x82")
            batch("--parse", [leaf], [leaf[:i] for i in range(len(leaf))] + [
                leaf + b"\0", leaf + leaf, b"\x30\x80" + leaf[4:] + b"\0\0",
                b"\x30\x83\0" + leaf[2:], b"\x30\x84\xff\xff\xff\xff",
                leaf.replace(b"\x06\x03\x55\x1d\x11", b"\x06\x03\x55\x1d\x13"),
                leaf.replace(b"200101000000Z", b"200230000000Z"),
                b"\x30" + bytes(1048576),
            ])
            pem = (root / "leaf.pem").read_bytes()
            batch("--pem", [pem.rstrip(), pem.replace(b"\n", b"\r\n"), b"before\n" + pem + b"after\n" + pem,
                           b"-----BEGIN OTHER-----\nAA==\n-----END OTHER-----\n" + pem],
                  [b"", leaf, pem[:-20], pem.replace(b"CERTIFICATE", b"PUBLIC KEY"),
                   pem.replace(b"END CERTIFICATE", b"END OTHER"), pem.replace(b"\n", b"\n!", 1),
                   pem.replace(b"\n", b"\nProc-Type: 4,ENCRYPTED\n", 1)])

    def test_tls_export_arguments(self):
        # These ABIs pass large records on the caller's stack, including
        # generated conversions for nested TLS and certificate records.
        for target in ("arm-linux-androideabi", "x86-linux-android", "x86_64-linux-gnu"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as tmp:
                obj = Path(tmp) / "tls.o"
                result = subprocess.run(
                    [RUN.resolve(), "build", "-c", "--no-dce", "--target", target,
                     "-o", obj, ROOT / "src/library/crypto/tls"],
                    env={**os.environ, "PATH": ""}, capture_output=True, text=True, timeout=90,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertGreater(obj.stat().st_size, 0)

    def test_debug(self):
        source = FIXTURES / "debug.run"

        def line(text):
            return next(i for i, code in enumerate(source.read_text().splitlines(), 1) if code.strip() == text)

        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "debug"
            subprocess.run([RUN.resolve(), "build", "-g", "-o", app, source], check=True,
                           env=dict(os.environ, PATH=""), capture_output=True, timeout=240)
            captured = subprocess.run([app], capture_output=True, text=True, timeout=30)
            self.assertEqual(captured.returncode, 0, captured.stderr)
            lines = captured.stdout.splitlines()
            self.assertEqual(lines[:3], ["0 0", "service", "\ta path:1.run:41"])
            parent = line("inspect()")
            count, outer = map(int, lines[5].split())
            self.assertGreaterEqual(count, 2)
            self.assertEqual(count, outer + 1)
            for i, func, number in (
                (3, "true", line("let caller = runtime.caller(0)")), (4, "true", parent),
                (6, "inspect", line("let frames = debug.stackTrace(0)")), (7, "main", parent),
            ):
                self.assertRegex(lines[i], rf"^{func} (?:.*/)?debug\.run {number}$")
            self.assertEqual(lines[8], "main")
            self.assertRegex(lines[9], rf"^\t(?:.*/)?debug\.run:{parent}$")
            console = captured.stderr.splitlines()
            self.assertEqual(console[0], "inspect")
            self.assertRegex(console[1], rf"^\t(?:.*/)?debug\.run:{line('debug.printStack()')}$")
            self.assertEqual(console[2:], lines[8:])
            self.assertEqual(subprocess.check_output([app, "break"], timeout=10), b"resumed\n")
            for mode, expected in [
                ("assert", "broken condition"), ("equal", "assertEq failed: expected 11, actual 22"),
                ("kind", "assertEq failed: expected 1, actual 1"), ("todo", "not implemented: work"),
                ("unreachable", "unreachable: branch"),
            ]:
                failure = subprocess.run([app, mode], cwd=tmp, text=True, capture_output=True, timeout=12)
                self.assertNotEqual(failure.returncode, 0, mode)
                self.assertIn(expected, failure.stderr, mode)

    def test_topology(self):
        import platform

        with tempfile.TemporaryDirectory() as tmp:
            app = self.build_stdlib_client("topology", Path(tmp))
            result = subprocess.run([app], text=True, capture_output=True, timeout=20)
            self.assertEqual((result.returncode, result.stderr), (0, ""))
            lines = result.stdout.splitlines()
            arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(platform.machine().lower(), platform.machine().lower())
            line_size = 64
            sysfs = Path("/sys/devices/system/cpu/cpu0/cache/index0/coherency_line_size")
            if sys.platform == "darwin":
                line_size = int(subprocess.check_output(["sysctl", "-n", "hw.cachelinesize"]))
            elif sys.platform.startswith("linux") and sysfs.is_file():
                line_size = int(sysfs.read_text())
            self.assertEqual(lines[0], f"{arch} 77 {line_size}")
            self.assertTrue(all(bit in ("false", "true") for bit in lines[1].split()))
            avx, avx2, avx512, sse42, neon, sve = (v == "true" for v in lines[1].split())
            self.assertFalse((avx2 or avx512) and not avx)
            if arch == "aarch64":
                self.assertEqual((avx, avx2, avx512, sse42, neon), (False, False, False, False, True))
            elif arch == "x86_64":
                self.assertFalse(neon or sve)
            self.assertEqual(lines[2:], [
                "true true true", "true 10 true", "0 0 0 0", "-1 -1 -1 -1", "true true true",
                "-1 -1", "-1 -1", "0", "0", "true true", "42", "42", "42",
            ])
            for mode, error in [("wrong", "size mismatch"), ("stale", "already freed"), ("twice", "already freed")]:
                bad = subprocess.run([app, mode], text=True, cwd=tmp, capture_output=True, timeout=12)
                self.assertNotEqual(bad.returncode, 0, mode)
                self.assertIn("NUMA allocation " + error, bad.stderr, mode)

    def test_synchronization(self):
        expected = [
            "true false", "true", "0 false", f"{-2**63} {2**63 - 1} {2**63 - 1}", "false 17 true", "false true false",
            *(f"1 true {768*i} {192*i} {384*i} {768*i} 0" for i in (1, 2, 3)),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            app = self.build_stdlib_client("synchronization", Path(tmp))
            for workers in (1, 2, 4, 8):
                result = subprocess.run([app], text=True, capture_output=True, timeout=30,
                                        env=dict(os.environ, RUN_MAXPROCS=str(workers)))
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertEqual(result.stdout.splitlines(), expected, workers)

    def test_simd_public(self):
        b, squares = (1, 2, 3, 4), (1, 4, 9, 16)
        expected = [squares, b, (4, 2, 3, 2), (4, -7, 0, 123456), (-90, 3, 42, 0)]
        for i in range(-32, 33):
            a = (i - .25, i + .25, -i + .75, -i - .75)
            expected.extend([
                tuple(map(abs, a)), tuple(map(min, a, b)), tuple(map(max, a, b)),
                tuple(min(max(x, -3), 4) for x in a), tuple(x if x < y else y for x, y in zip(a, b)),
                tuple(map(math.floor, a)), tuple(map(math.ceil, a)), tuple(map(round, a)),
                tuple(x*y + z for x, y, z in zip(a, b, squares)),
                (sum(a), sum(x*y for x, y in zip(a, b))),
            ])
        expected.append((72, 648))
        with tempfile.TemporaryDirectory() as tmp:
            for flags in ([], ["--scalar-simd"], ["--simd-width=128"]):
                app = Path(tmp) / "simd"
                subprocess.run([RUN.resolve(), "build", *flags, "-o", app, FIXTURES / "simd_public.run"],
                               check=True, capture_output=True, timeout=180, env=dict(os.environ, PATH=""))
                lines = subprocess.check_output([app], text=True, timeout=12).splitlines()
                self.assertIn(int(lines[0]), (0, 128, 256))
                actual = [tuple(map(float, line.split())) for line in lines[1:]]
                self.assertEqual(actual, expected, flags)

    def test_simd_functions(self):
        import platform

        expected = [
            (0, 0, 1, 1), (1, 2, 3, 4), (2, 1, 4, 3), (1, 2.25, 3, 8.25),
            (-.25, 2, -10.75, 4), (-.25, 4, -10.75, 16), (.25, 2.25, 10.75, 8.25),
            (-1, 2, -11, 8), (0, 3, -10, 9), (0, 2, -11, 8), (.75, 6.25, -1.75, 24.25),
            (1, 2.25, 3, 8.25), (1, 1, 1, 1),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for flags in ([], ["--target", "wasm32-wasi", "--wasm-simd"]):
                app = Path(tmp) / ("vectors.wasm" if flags else "vectors")
                build = subprocess.run([RUN.resolve(), "build", *flags, "-o", app, FIXTURES / "simd_functions.run"],
                                       capture_output=True, timeout=180, env=dict(os.environ, PATH=""))
                self.assertEqual(build.returncode, 0, build.stderr)
                runner = ["node", "--no-warnings", ROOT / "tests/linker/wasi_command.cjs"] if flags else []
                lines = subprocess.check_output([*runner, app], text=True, timeout=20).splitlines()
                lanes = [tuple(map(float, line.split())) for line in lines[:-1]]
                # The v4f32 SSE2 conversion follows the current rounding
                # direction (nearest even at startup). ARM and WASI truncate.
                sse = not flags and platform.machine().lower() in ("amd64", "x86_64")
                halves = (2, -2, 2, -2) if sse else (1, -1, 2, -2)
                converted = (0, 2, -11 if sse else -10, 8)
                self.assertEqual(lanes, [*expected, converted, halves, halves], flags)
                self.assertEqual(math.copysign(1, lanes[0][0]), 1)
                first, second, width = map(int, lines[-1].split())
                self.assertEqual((first, second), (10, 100))
                self.assertIn(width, (128,) if flags else (0, 128, 256))

    def test_documentation_examples(self):
        """Build the published examples verbatim. Run only standalone programs."""
        import re

        guide = ROOT / "website/src/content/docs/stdlib"
        # One entry per example within the section. None denotes an object file.
        expected = {
            "design": [b"true\n"],
            "embed": [b"assets/logo.png 8 false\nassets/logo.png 8\ntemplates/home.html 9\n8\n"],
            "net/http": [None, None],
            "net/http2": [None],
            "net/grpc": [None],
            "text/template": [b"one two \n"],
            "encoding/yaml": [None],
            "crypto/x509": [None],
            "crypto/tls": [None],
            "unsafe": [b""],
            "unsafe/memory": [b"Xabc\n", None],
        }
        examples = {}
        for doc in ("design", "packages"):
            text = (guide / (doc + ".md")).read_text()
            for m in re.finditer(r"^```run[ \t]*\n([\s\S]*?)^```[ \t]*$", text, re.M):
                section = "design"
                if doc == "packages":
                    section = re.findall(r"^### `([^`]+)`", text[:m.start()], re.M)[-1]
                examples.setdefault(section, []).append((text.count("\n", 0, m.start()) + 1, m[1]))
        self.assertEqual({k: len(v) for k, v in examples.items()}, {k: len(v) for k, v in expected.items()})
        for section, snippets in examples.items():
            for (line, code), output in zip(snippets, expected[section]):
                with self.subTest(section=section, line=line), tempfile.TemporaryDirectory() as tmp:
                    work = Path(tmp)
                    source = work / "example.run"
                    source.write_text(code)
                    if section == "embed":
                        (work / "assets").mkdir()
                        (work / "assets/logo.png").write_bytes(b"\x89PNG\r\n\x1a\n")
                        (work / "templates").mkdir()
                        (work / "templates/home.html").write_bytes(b"<p>hi</p>")
                    standalone = output is not None
                    self.assertEqual(code.startswith("package main\n"), standalone)
                    binary = work / ("example.exe" if standalone else "example.o")
                    flags = [] if standalone else ["-c", "--no-dce"]
                    if section == "unsafe/memory" and not standalone:
                        flags = ["--freestanding", "-c"]
                    env = {**os.environ, "PATH": "", "RUN_MAXPROCS": "1"}
                    result = subprocess.run([RUN.resolve(), "build", *flags, "-o", binary, source],
                                            env=env, cwd=work, capture_output=True, timeout=420)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertGreater(binary.stat().st_size, 0)
                    if standalone:
                        p = subprocess.run([binary], cwd=work, env=env, capture_output=True, timeout=30)
                        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, output, b""))

    def test_embed(self):
        from stdlib.embed_checks import check, invalid_inputs

        check(self, RUN.resolve())
        invalid_inputs(self, RUN.resolve())

    def test_embed_target_data(self):
        from stdlib.embed_checks import compile_cli

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            src = root / "main.run"
            src.write_text('package main\nuse "os"\n#embed "file.bin"\nvar data []byte\n'
                           'pub fun main() { switch os.writeFd(1, data) { .ok :: {}, .err(e) :: { panic(e) }, } }\n')
            data = bytes(range(256)) * 20480
            (root / "file.bin").write_bytes(data)
            compile_cli(RUN.resolve(), root, "build", "-o", "app", src)
            marker = b"embedded: " + bytes(range(256)) + b" target data"
            (root / "file.bin").write_bytes(marker)
            self.assertEqual(subprocess.check_output([root / "app"], timeout=40), data)
            for target in ("x86_64-windows-gnu", "aarch64-linux-gnu", "aarch64-ios", "aarch64-linux-android"):
                obj = root / (target + ".o")
                compile_cli(RUN.resolve(), root, "build", "-c", "--target", target, "-o", obj, src)
                self.assertIn(marker, obj.read_bytes())

    def test_unsafe_public(self):
        import ctypes as c
        import platform

        class Pair(c.Structure):
            _fields_ = [("flag", c.c_bool), ("count", c.c_uint32)]

        class String(c.Structure):
            _fields_ = [("text", c.c_void_p), ("size", c.c_size_t), ("managed", c.c_bool)]

        class Entry(c.Structure):
            _fields_ = [("tag", c.c_uint8), ("amount", c.c_int64), ("small", c.c_int16),
                        ("pair", Pair), ("text", String)]

        buf = bytearray(range(16))
        buf[3:6] = [91, 42, 93]
        buf[2:9] = buf[:7]
        buf[:5] = buf[1:6]
        buf[7:9] = b"\0\0"
        buf[10:15] = buf[9:14]
        layout = [c.sizeof(Entry), c.alignment(Entry), *(getattr(Entry, field).offset for field, _ in Entry._fields_)]
        expected = ["1 8 8 16 16", " ".join(map(str, layout)), "24 104 72 32", "16 8 0 8",
                    "true true false true 0", "true 3 -3 true true true", "4 0", "91 42 93 2 42",
                    " ".join(map(str, buf)), "123 123", "-9876 -9876", "-2 65534", "98 98", "-2 true 0"]
        arch = {"arm64": "aarch64", "AMD64": "x86_64"}.get(platform.machine(), platform.machine())
        host = arch + ("-macos" if sys.platform == "darwin" else "-linux-gnu")
        with tempfile.TemporaryDirectory() as tmp:
            for target in [host, "wasm32-wasi"]:
                if target == host:
                    command = [self.build_stdlib_client("unsafe_public", Path(tmp))]
                else:
                    app = Path(tmp) / "unsafe.wasm"
                    subprocess.run([RUN.resolve(), "build", "--target", target, "-o", app,
                                    FIXTURES / "unsafe_public.run"], check=True, timeout=180,
                                   env=dict(os.environ, PATH=""))
                    command = ["node", "--no-warnings", ROOT / "tests/linker/wasi_command.cjs", app]
                    expected[1:3] = ["40 8 0 8 16 20 28", "12 80 48 32"]
                abi = (ROOT / f"src/runtime/abi/{target}.abi").read_text().splitlines()
                records = {name: (size, align) for _, name, size, align
                           in (s.split() for s in abi if s.startswith(("field ", "record ")))}
                expected[3] = " ".join([*records["struct_timespec"], records["struct_timespec.tv_sec"][0],
                                        records["struct_timespec.tv_nsec"][0]])
                result = subprocess.run(command, capture_output=True, text=True, timeout=30)
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertEqual([s.rstrip() for s in result.stdout.splitlines()], expected)
                bad = {"alignment": "invalid pointer alignment", "negative": "invalid memory range",
                       "length": "invalid memory view length", "capacity": "invalid memory range",
                       "unaligned": "invalid pointer alignment", "null": "invalid memory range",
                       "overflow": "pointer offset overflow", "underflow": "pointer offset overflow",
                       "value": "unsafe.ptr requires", "append": "cannot append to a borrowed slice"}
                if target == "wasm32-wasi":
                    bad["narrow"] = "pointer offset overflow"
                for mode, error in bad.items():
                    failed = subprocess.run([*command, mode], capture_output=True, text=True, timeout=15)
                    self.assertNotEqual(failed.returncode, 0, (target, mode))
                    self.assertIn(error, failed.stderr, (target, mode))

    def test_byte_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self.build_stdlib_client("byte_memory", Path(tmp))
            data = io.BytesIO(subprocess.check_output([app], timeout=45))
        for n in [*range(193), 255, 256, 257, 511, 512, 513, 4095, 4096, 4097, 16383, 16384, 16385, 65537]:
            start = 71
            end = start + n
            buf = bytearray([211]) * (n + 2 * start)
            buf[start:end] = bytes((i * 13 + i // 17) % 256 for i in range(3, 3 + n))
            self.assertEqual(data.read(len(buf)), buf, (n, "copy"))
            for distance in (1, 3, 7, 16, 31, 32, 33, 64):
                for shift in (distance, -distance):
                    buf[start + shift:end + shift] = buf[start:end]
                    self.assertEqual(data.read(len(buf)), buf, (n, shift))
            buf[start:end] = bytes([1]) * n
            if n:
                buf[end - 1] = buf[start + n // 2] = 255
            self.assertEqual(data.read(len(buf)), buf, (n, "fill"))
        self.assertEqual(data.read(), b"")

    def test_runtime_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self.build_stdlib_client("runtime_state", Path(tmp))
            for workers in (1, 2):
                result = subprocess.run([app], text=True, capture_output=True, timeout=15,
                                        env=dict(os.environ, RUN_MAXPROCS=str(workers)))
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertEqual(result.stdout.splitlines(), [
                    f"true {workers} true true", "true", "true", "86 true true true",
                    "86 86 true true", "true", "false false false", "true true",
                ])

    def test_os_signal(self):
        from stdlib.signal_checks import check

        with tempfile.TemporaryDirectory() as tmp:
            check(self, self.build_stdlib_client("signal", Path(tmp)))
            self.assertEqual(self.run_fixture("signal_action", Path(tmp)), ["plain", "yes"])

    def test_portable_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, mode, output in [("signal", "portable", b"cancelled\n"), ("debug", "break", b"resumed\n")]:
                for target in ("x86_64-windows-gnu", "wasm32-wasi"):
                    app = Path(tmp) / (name + "-" + target)
                    subprocess.run([RUN.resolve(), "build", "--target", target, "-o", app,
                                    FIXTURES / (name + ".run")], check=True, timeout=180,
                                   env=dict(os.environ, PATH=""))
                    if target == "wasm32-wasi":
                        actual = subprocess.check_output(["node", "--no-warnings", ROOT / "tests/linker/wasi_command.cjs",
                                                          app, mode], timeout=30)
                        self.assertEqual(actual, output)

    def test_process_client(self):
        import re

        # The direct call uses a compiler adapter. Bind each function as a
        # value to exercise the SDK body with exactly the same inputs.
        def bind(match):
            names = sorted(set(re.findall(r"exec\.(\w+)", match[2])))
            bindings = "".join(f"    let cb{name} = exec.{name}\n" for name in names)
            return match[1] + bindings + match[2].replace("exec.", "cb")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = self.build_stdlib_client("process_client", root)
            (root / "child folder").mkdir()
            exe = Path(sys.executable).absolute()
            env = dict(os.environ, PATH=str(exe.parent) + os.pathsep + os.environ["PATH"])
            result = subprocess.run([app, exe.name], cwd=tmp, capture_output=True, text=True, timeout=35, env=env)
            self.assertEqual((result.returncode, result.stderr), (0, ""))
            self.assertEqual(result.stdout.splitlines(), [
                "two words child folder", "['', 'a b', '$var', '*', 'α']", "true true 0",
                "200003 97 97 0 254", "true", "00ff610a", "other", "3 0 true", "bad descriptor",
                "exec: non-zero exit", "true false 23", "true",
                "exec: not found", "exec: not found", "exec: invalid argument",
            ])
            source = (FIXTURES / "process_client.run").read_text()
            indirect = re.sub(r"(fun \w+\([^\n]+\{\n)(.*?\n\})", bind, source, flags=re.S)
            self.assertEqual(len(set(re.findall(r"= exec\.(\w+)\n", indirect))), 15)
            self.assertNotRegex(indirect, r"exec\.\w+\(")
            client = root / "process_callbacks.run"
            client.write_text(indirect)
            callback = root / "callbacks"
            compiled = subprocess.run([RUN.resolve(), "build", "-o", callback, client],
                                      env=dict(os.environ, PATH=""), capture_output=True, timeout=180)
            self.assertEqual(compiled.returncode, 0, compiled.stderr.decode())
            via_callback = subprocess.run([callback, exe.name], cwd=tmp, capture_output=True, text=True,
                                          timeout=35, env=env)
            self.assertEqual((via_callback.returncode, via_callback.stdout, via_callback.stderr), (0, result.stdout, ""))

    def test_os_paths(self):
        import posixpath

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            app = self.build_stdlib_client("os_paths", root)
            env = dict(os.environ, TMPDIR=str(root), HOME=str(root / "home marker"))
            files = subprocess.run([app, "files", str(os.getuid()), str(os.getgid())], cwd=root, env=env,
                                   timeout=12, text=True, capture_output=True)
            self.assertEqual((files.returncode, files.stderr), (0, ""))
            self.assertEqual(files.stdout.splitlines(), [
                f"{root} true", env["HOME"], str(root), "left/center/right", "7", "4 65 0 255 10",
                "data", "pointer false true 4 true", "not a link", "missing path",
            ])
            self.assertEqual((root / "data").read_bytes(), b"A\x00\xff\n")
            info = (root / "data").stat()
            self.assertEqual((info.st_mode & 0o777, info.st_uid, info.st_gid), (0o600, os.getuid(), os.getgid()))
            self.assertEqual(os.readlink(root / "pointer"), "data")
            self.assertEqual([p.read_bytes() for p in root.glob("unit-*")], [b"scratch"])
            self.assertEqual(subprocess.run([app, "exit"], cwd=root, timeout=10).returncode, 42)
            rng = random.Random(827)
            paths = ["", "/", "///", "a", "../b", ".hidden", "file.", "archive.tar.gz", "/s/../../t", "x/y/../z"]
            parts = ["", "a", "foo.bar", ".", "..", "α", "..x", "x 1", "..."]
            paths += ["/".join(rng.choices(parts, k=rng.randrange(1, 11))) for _ in range(300)]
            actual = subprocess.check_output([app, "paths", *paths], cwd=root, text=True, timeout=25).splitlines()
            self.assertEqual(len(actual), len(paths))
            for path, row in zip(paths, actual):
                stripped = path.rstrip("/")
                directory, file = posixpath.split(stripped)
                if path and not stripped:
                    directory = file = "/"
                elif not directory and path.startswith("/"):
                    directory = "/"
                last = path.rsplit("/", 1)[-1]
                extension = last[last.rfind("."):] if "." in last else ""
                clean = posixpath.normpath(path)
                if clean.startswith("//"):
                    clean = "/" + clean.lstrip("/")
                absolute = clean if path.startswith("/") else posixpath.normpath(posixpath.join(str(root), path))
                expected = [directory or ".", file or ".", extension, clean, absolute, str(path.startswith("/")).lower()]
                self.assertEqual(row.split("|"), expected, path)

    def test_command_help(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self.build_stdlib_client("command_help", Path(tmp))
            usage = ["Usage:", "  driver open [flags]"]
            help_lines = [
                "Open a file", "", *usage, "", "Flags:", "  --mode string  child mode (default: test)",
                "  -h, --help     help for open", "", "Global Flags:", "  --trace  trace commands (default: false)",
            ]
            for args, suffix in [
                ([], ["error required flag(s) not set: -port, -quiet, -ratio, -ttl"]),
                (["--port", "51", "--quiet=false", "--ratio", "-1.5", "--ttl", "1m", "--label", "test",
                  "--scale", "2", "--delay", "3ms", "serve", "--file", "doc", "rest"],
                 ["test 2 3000000 51 false -1.5 60000000000", "serve doc 1 1 rest"]),
            ]:
                result = subprocess.run([app, *args], capture_output=True, text=True, timeout=12)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), ["1 trace bool", *usage, *help_lines, *help_lines,
                                                             "true true", *suffix])
                self.assertEqual(result.stderr.splitlines(), [
                    *usage, "Usage: private [flags]", "", "Flags:", "  --n     local (default: false)",
                    "  --help  Show this help", "Usage: command_help [flags] <command>", "", "Commands:",
                    "  serve  serve files", "", "Flags:", "  --delay duration  delay (default: 0s)",
                    "  --label string    label (default: demo)", "  --port int        port (required)",
                    "  --quiet           quiet (required)", "  --ratio float     ratio (required)",
                    "  --scale float     scale (default: 1.25)", "  --ttl duration    ttl (required)",
                    "  --help            Show this help",
                ])

    def test_os_and_tcp(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("os_files", "tcp"):
                src = ROOT / "tests/e2e/stdlib" / (name + ".run")
                result = subprocess.run(
                    [RUN.resolve(), "build", "--no-dce", "-o", root / (name + ".exe"), src],
                    env={**os.environ, "PATH": ""}, capture_output=True, text=True, timeout=120,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
            self.run_os_and_tcp(root)

    def test_tls_keys(self):
        from stdlib.tls_interop import identity
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            identity(root, ("ec", "rsa", "p384", "p521"))
            self.assertEqual(self.run_fixture("tls_keys", root, root / "ec.chain", root / "ec.key"),
                             ["2 localhost"])

            def pair(cert, key, expected="TlsError.certificateRejected"):
                result = subprocess.run([root / "tls_keys", cert, key], cwd=root, capture_output=True,
                                        timeout=30, text=True)
                self.assertEqual((result.returncode, result.stderr, result.stdout.strip()),
                                 (0, "", expected), (cert, key))
            for name in ("ec", "rsa", "p384", "p521"):
                pair(name + ".chain", name + ".key", "2 localhost")
                pair(name + ".pem", name + ".raw", "1 localhost")
                pair(name + ".pem", "root.key")
            pair("rsa.pem", "ec.key")
            pair("root.key", "root.key")
            # Truncation, an encrypted label and trailing DER are separate
            # failure paths. No diagnostic may contain key bytes.
            (root / "broken").write_bytes((root / "rsa.key").read_bytes()[:100])
            pair("rsa.pem", "broken")
            (root / "broken").write_bytes(
                (root / "ec.key").read_bytes().replace(b"PRIVATE KEY", b"ENCRYPTED PRIVATE KEY"))
            pair("ec.pem", "broken")
            raw = base64.b64decode(b"".join((root / "ec.raw").read_bytes().splitlines()[1:-1]))
            for bad in (raw + b"\0", raw[:-1] + bytes([raw[-1] ^ 1]), b"\x30\x80" + raw[2:]):
                (root / "broken").write_bytes(b"-----BEGIN EC PRIVATE KEY-----\n" +
                                              base64.encodebytes(bad) + b"-----END EC PRIVATE KEY-----\n")
                pair("ec.pem", "broken")

    def test_tls_rfc8448(self):
        self.assertEqual(crypto_case("tls", "tls_rfc8448", include_hex=False),
                         ["TLS 1.3 1-RTT verified"])

    def test_tls_interop(self):
        from stdlib.tls_interop import identity, peer_python
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            identity(root, ("ec", "rsa", "p384", "p521"))
            app = root / "tls"
            build = subprocess.run([RUN.resolve(), "build", "-o", app, FIXTURES / "tls.run"],
                                   env=dict(os.environ, PATH=""), capture_output=True, timeout=180)
            self.assertEqual(build.returncode, 0, build.stderr)
            result = subprocess.run([peer_python(), FIXTURES / "tls_interop.py", app, "-v"],
                                    capture_output=True, timeout=300, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("Ran 3 tests", result.stderr)
            self.assertNotIn("skipped", result.stderr)

    def run_os_and_tcp(self, root, runner=()):
        # Used for cross-built binaries in a glibc or Wine container too.
        def run(name, *args):
            app = root / (name + ".exe")
            result = subprocess.run([*runner, app, *args], cwd=root, capture_output=True,
                                    text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.splitlines()

        self.assertEqual(run("os_files", "sample"), [
            "sample", "roundtrip", "true true", "true true", "6", "2", "3 cde",
            "6 0 true", "abcdef", "1 b 0", "1", "1", "file not found",
        ])
        self.assertFalse((root / "sample-dir").exists())

        # Exercise the dialer against an independent loopback
        # listener and require the peer to receive all four bytes.
        def reply(listener):
            with listener.accept()[0] as conn:
                conn.settimeout(10)
                with conn.makefile("rb") as stream:
                    self.assertEqual(stream.read(4), b"ping")
                conn.sendall(b"pong")

        with ExitStack() as stack:
            def bind(family, host):
                sock = stack.enter_context(socket.socket(family))
                sock.bind((host, 0))
                sock.settimeout(15)
                return sock

            v4 = bind(socket.AF_INET, "127.0.0.1")
            v4.listen()
            port = v4.getsockname()[1]
            refused = bind(socket.AF_INET, "127.0.0.1")
            args = [f"127.0.0.1:{port}", f"localhost:{port}",
                    f"127.0.0.1:{refused.getsockname()[1]}"]
            # Darwin can time out on a bound, non-listening socket.
            refused.close()
            listeners = [v4, v4]
            try:
                v6 = bind(socket.AF_INET6, "::1")
            except OSError:
                print("IPv6 loopback unavailable")
            else:
                v6.listen()
                listeners.append(v6)
                args.append(f"[::1]:{v6.getsockname()[1]}")
            with ThreadPoolExecutor(max_workers=3) as pool:
                replies = [pool.submit(reply, sock) for sock in listeners]
                output = run("tcp", *args)
                self.assertEqual(output, ["pong"] * len(listeners) +
                                 ["net: connection refused", "invalid port"])
                for reply_task in replies:
                    reply_task.result()

    def test_invalid_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "main.run"
            for fields, literal, message in [
                ("x int, y int", "x: 1", "missing field 'y'"),
                ("children []Node = []Node{Node{}}", "", "recursive field default"),
            ]:
                with self.subTest(fields=fields):
                    src.write_text(f"package main\ntype Node struct {{ {fields} }}\n"
                                   f"pub fun main() {{ n := Node{{{literal}}} }}\n")
                    result = subprocess.run(
                        [RUN.resolve(), "build", "-c", "--no-dce", "-o", root / "out.o", src],
                        env={**os.environ, "PATH": ""}, capture_output=True, text=True, timeout=90,
                    )
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn(message, result.stderr)

    def run_fixture(self, name, root, *args, package=None):
        source = ROOT / "tests/e2e/stdlib" / (name + ".run")
        if package:
            shutil.copy(ROOT / "src/library" / package, root / "package.run")
            shutil.copy(source, root / "main.run")
            source = root
        binary = root / name
        build = subprocess.run([RUN.resolve(), "build", "-o", binary, source], env=dict(os.environ, PATH=""),
                               capture_output=True, timeout=90)
        self.assertEqual(build.returncode, 0, build.stderr)
        result = subprocess.run([binary, *args], capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, (result.stderr, result.stdout))
        self.assertEqual(result.stderr, b"")
        return result.stdout.decode().splitlines()

    def test_fnv(self):
        # Compute one integer modulo 2^width independently of the Run word layout.
        variants = [(32, 2166136261, 16777619),
                    (64, 14695981039346656037, 1099511628211),
                    (128, 0x6c62272e07bb014262b821756295c58d, 2**88 + 315)]
        rng = random.Random(0xF1)
        data = [b"", b"a", b"hello", b"foobar", bytes(range(256))]
        data += [rng.randbytes(n) for n in (1, 7, 8, 15, 16, 17, 31, 32, 511, 4096)]
        expected = []
        for block in data:
            for width, offset, prime in variants:
                for xor_first in (False, True):
                    value = offset
                    for byte in block:
                        if xor_first:
                            value ^= byte
                        value = value * prime % (1 << width)
                        if not xor_first:
                            value ^= byte
                    expected.append(f"{value:032x}" if width == 128 else f"{value:x}")
            expected.extend(expected[-6:])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_fixture("fnv", Path(tmp), *(b.hex() for b in data)), expected)

    def test_crc32(self):
        def checksum(data, polynomial):
            crc = 0xffffffff
            for b in data:
                crc ^= b
                for _ in range(8):
                    crc = (crc >> 1) ^ (polynomial if crc & 1 else 0)
            return crc ^ 0xffffffff

        data = b"123456789" + random.Random(0xC32).randbytes(8184)
        expected = []
        for n in (0, 1, 7, 8, 9, 16, 255, 4096, len(data)):
            part = data[:n]
            expected.extend([zlib.crc32(part), zlib.crc32(part),
                             checksum(part, 0x82f63b78), checksum(part, 0xeb31d82e)])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bytes"
            path.write_bytes(data)
            self.assertEqual(self.run_fixture("crc32", Path(tmp), path), list(map(str, expected)))

    def test_codecs(self):
        data = bytes((i * 37 + 251) % 256 for i in range(256))
        expected = [base64.b64encode(b"foobar"[:n]).decode() for n in range(7)]
        for n in range(65):
            std = base64.b64encode(data[:n]).decode()
            url = base64.urlsafe_b64encode(data[:n]).decode()
            expected.extend([std, url, std.rstrip("="), url.rstrip("="), data[:n].hex()])
        expected.append(data.hex())
        for size in [*range(101), -1, 2**31]:
            n = max(0, size)
            expected.append(f"{(n+2)//3*4} {n//4*3} {(n*8+5)//6} {n*6//8} {n*2} {n//2}")
        pad, length, char = ("Base64Error.invalid" + e for e in ("Padding", "Length", "Character"))
        expected.extend([pad, pad, length, length, length, pad, pad, pad, char, char, char,
                         "66", "66", char, char, length, char, "fbff"])
        expected.extend(["HexError.oddLength", "HexError.invalidByte", "HexError.oddLength",
                         "HexError.invalidByte", "HexError.invalidByte", "abcdef",
                         "HexError.invalidByte ff1200"])
        for offset in range(0, 35, 16):
            row = data[:35][offset:offset+16]
            ascii_column = "".join(chr(b) if 32 <= b <= 126 else "." for b in row)
            expected.append(f"{offset:08x}  {row[:8].hex(' '):23}  {row[8:].hex(' '):23}  |{ascii_column}|")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self.run_fixture("codecs", root), expected)
            src, dst = root / "bytes", root / "base64"
            large = data * 4096
            src.write_bytes(large)
            result = subprocess.run([root / "codecs", src, dst], check=True, timeout=60, capture_output=True)
            self.assertEqual((result.stdout, result.stderr), (b"", b""))
            for suffix, ref in [("", base64.b64encode(large)), (".url", base64.urlsafe_b64encode(large))]:
                self.assertTrue(dst.with_suffix(suffix).read_bytes() == ref)
                self.assertTrue(dst.with_suffix(".raw" + suffix.lstrip(".")).read_bytes() == ref.rstrip(b"="))
            for newline in (b"\n", b"\r\n"):
                src.write_bytes(base64.encodebytes(large).replace(b"\n", newline))
                result = subprocess.run([root / "codecs", src, dst, "mime"], check=True, timeout=60, capture_output=True)
                self.assertEqual((result.stdout, result.stderr), (b"", b""))
                self.assertTrue(dst.read_bytes() == large)

    def test_proto(self):
        def varint(n):
            n &= (1 << 64) - 1
            data = bytearray()
            while n >= 128:
                data.append(n % 128 + 128)
                n >>= 7
            data.append(n)
            return bytes(data)

        expected = ["3 089601", "42"]
        expected.extend(varint(n).hex() for n in (
            0, 1, 127, 128, 300, 16384, 0xffffffff, 2**63-1, -1, -2, -(2**63)))
        wire = (struct.pack("<BIBQ", 13, 0xdeadbeef, 17, 0xfedcba9876543210)
                + b"\x1a\x07" + "Zürich".encode() + b"\x22\x02\x00\xff\x28\x01\x30\x01\x38"
                + varint(599) + varint(536870911 * 8) + b"\x01")
        invalid, overflow, short, utf8 = ("ProtoError." + kind for kind in (
            "invalidWireType", "overflow", "truncatedMessage", "invalidUtf8"))
        expected.extend([wire.hex(), "ok", "Zürich", "00ff",
                         invalid, invalid, invalid, overflow, invalid, invalid, "ok", invalid,
                         short, short, short, short, "ok", invalid, utf8, utf8, utf8, utf8,
                         short, short, short, overflow, overflow, short])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self.run_fixture("proto", root), expected)
            result = subprocess.run([root / "proto", "reserved"], capture_output=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"proto: invalid field number 19000", result.stderr)

    def test_io(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "bytes"
            data.write_bytes(random.Random(42).randbytes(10000))
            self.assertEqual(self.run_fixture("io", root, data), [
                "2345 7655 10000", "40 39", "IoError.unexpectedEof",
                "IoError.unexpectedEof", "IoError.unexpectedEof", "hellohello",
                "IoError.brokenPipe", "sink failed", "abcdef", "ok",
            ])

    def test_pipe(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_fixture("pipe", Path(tmp)),
                             ["ab cdefgh 8", "-1", "0", "IoError.closed"])

    def test_unicode(self):
        # UnicodeData 16.0.0 simple mappings and categories, PropList White_Space.
        # Run emits a big-endian 12-bit predicate mask and three 24-bit runes.
        # Include one beyond maxRune. The fixture also checks a negative input.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src, dst = root / "runes", root / "properties"
            src.write_bytes(b"".join(r.to_bytes(3, "big") for r in range(0x110001)))
            self.assertEqual(self.run_fixture("unicode", root, src, dst), [])
            data = dst.read_bytes()
            self.assertEqual(len(data), 0x110001 * 11)
            self.assertEqual(hashlib.sha256(data).hexdigest(),
                             "cc5130e9204e5b8848984413e84fb46bab8cc5e088d1c2adefc20e04e2ff7470")

    def test_bufio(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_fixture("bufio", Path(tmp)), [
                "6f6e65||74687265650d6c617374|false", "61|62|63|ceb4|false",
                "00|ff|0a|false", "c3a9|efbfbd|efbfbd|efbfbd|false",
                "true", "10000", "4", "false true false",
            ])

    def test_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src, dst = root / "input.csv", root / "output.csv"
            data = ('#skip\r\n\n""\r\n"name";"a""b";"1\r\n#2";\r\n'
                    'a\rb;"a;b"; leading;\u2003space;\\.\n' + 'a' * 10000 + ';last')
            src.write_bytes(data.encode())
            self.assertEqual(self.run_fixture("csv", root, src, dst), [
                "4", "CsvError.quote_error", "next", "CsvError.quote_error",
                "CsvError.quote_error", "eof", "CsvError.parse_error",
                "CsvError.write_error", "CsvError.write_error", "CsvError.write_error",
            ])
            expected = ('""\nname;"a""b";"1\n#2";\n'
                        '"a\rb";"a;b";" leading";"\u2003space";"\\."\n'
                        + 'a' * 10000 + ';last\n')
            self.assertEqual(dst.read_bytes(), expected.encode())

    def test_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src, dst = root / "escaped", root / "text"
            names = sorted(html.entities.html5)
            examples = ["&" + name for name in names]
            expected = [html.entities.html5[name] for name in names]
            examples += ["&amp;lt;", "&copy ", "&notit;", "&NotEqualTilde;", "&#150;",
                         "&#X1f600", "&#0;", "&#xD800;", "&#1114112;", "&#" + "9"*100,
                         "&#65x", "&bad;", "&#x", "&"]
            expected += ["&lt;", "© ", "¬it;", "≂̸", "–", "😀", "�", "�", "�", "�",
                         "Ax", "&bad;", "&#x", "&"]
            src.write_bytes("|".join(examples).encode() + b"\xff")
            self.assertEqual(self.run_fixture("html", root, src, dst),
                             ["&lt;p a=&quot;&amp;&quot;&gt;&#39;&lt;/p&gt;"])
            self.assertEqual(dst.read_bytes(), "|".join(expected).encode() + b"\xff")

    def test_fs(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_fixture("fs", Path(tmp)), [
                "10000 1", "unreadable 2", "FsError.invalid_path", "110000000",
                ". true", "a true", "a/a.md false", "a/b.txt false", "z false",
                "failed missing", "a/a.md", "a/b.txt", "invalid glob",
            ])

    def test_path_match(self):
        cases = [
            ("", "", "true"), ("*", "a/b", "false"), ("*/*", "a/b", "true"),
            ("x?z", "x界z", "true"), ("*?x", "/x", "false"), ("a*b*c", "abbbc", "true"),
            (r"ab\*", "ab*", "true"), (r"ab\\", "ab\\", "true"),
            ("[^a-z]", "π", "true"), ("[α-ω]", "κ", "true"), ("[界]", "界", "true"),
            ("[a-z]", "/", "false"), ("[/]", "/", "true"), ("[x-]", "x", "bad"),
            ("bad[", "other", "bad"), ("*\\", "", "bad"), ("[z-a]", "x", "false"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = [arg for pat, name, _ in cases for arg in (pat, name)]
            self.assertEqual(self.run_fixture("path_match", root, "match", *args),
                             [want for _, _, want in cases])
            paths = ("", ".", "/", "//a", "some/file.txt/", "a/b/../c", "../../x", "a///")
            self.assertEqual(self.run_fixture("path_match", root, "dir", *paths),
                             [".", ".", "/", "/", "some/file.txt", "a", "../..", "a"])

    def test_rand(self):
        mask = (1 << 64) - 1

        def rotate(x, n):
            return ((x << n) | (x >> (64 - n))) & mask

        def words(seed):
            state = []
            for _ in range(4):
                seed = (seed + 0x9e3779b97f4a7c15) & mask
                z = ((seed ^ (seed >> 30)) * 0xbf58476d1ce4e5b9) & mask
                z = ((z ^ (z >> 27)) * 0x94d049bb133111eb) & mask
                state.append(z ^ (z >> 31))
            a, b, c, d = state
            while True:
                yield (rotate(b * 5 & mask, 7) * 9) & mask
                a, b, c, d = (a ^ b ^ d, b ^ c ^ a, c ^ a ^ (b << 17 & mask),
                              rotate(d ^ b, 45))

        def bounded(stream, n):
            while True:
                high, low = divmod(next(stream) * n, 1 << 64)
                if low >= (1 << 64) % n:
                    return high

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = iter(self.run_fixture("rand", root))
            again = subprocess.check_output([root / "rand", "global"], text=True, timeout=10)
            self.assertNotEqual(next(output), again.strip())
            for seed in (0, 1, -1, 42, -(1 << 63)):
                stream = words(seed)
                for _ in range(1000):
                    self.assertEqual(int(next(output)) & mask, next(stream))
                stream = words(seed)
                self.assertEqual(next(output), f"{next(stream) >> 1} {str(bool(next(stream) >> 63)).lower()} 0 0")
                for n in (1, 7, 1024, (1 << 62) + 1, 6148914691236517206, (1 << 63) - 1):
                    for _ in range(20):
                        self.assertEqual(int(next(output)), bounded(stream, n))
                xs = [10, 20, 30, 40, 50]
                for i in range(len(xs) - 1, 0, -1):
                    j = bounded(stream, i + 1)
                    xs[i], xs[j] = xs[j], xs[i]
                self.assertEqual([int(next(output)) for _ in xs], xs)
                self.assertEqual(int(next(output)), xs[bounded(stream, len(xs))])
            counts = [int(next(output)) for _ in range(10)]
            self.assertEqual(sum(counts), 1000000)
            self.assertLess(sum((n - 100000) ** 2 / 100000 for n in counts), 27.877)
            total, squares = map(float, next(output).split())
            self.assertAlmostEqual(total / 1e6, .5, delta=.002)
            self.assertAlmostEqual(squares / 1e6, 1 / 3, delta=.002)
            self.assertEqual(list(output), [])

    def test_logging(self):
        with tempfile.TemporaryDirectory() as tmp:
            lines = self.run_fixture("logging", Path(tmp))
        self.assertEqual(lines[:6], [
            "DEBUG visible", r'INFO hello world user="Анна К." "a=b"="\"quoted\"" empty=""',
            r'ERROR "x\ny" user="Анна К."', "DEBUG base", "WARN careful", "ERROR error",
        ])
        self.assertEqual(json.loads(lines[6]), {
            "level": "INFO", "msg": "a\"b\\c\n🌐", 'k"ey': "\0\b\t\n\f\r\x1a\x7f�",
        })
        self.assertEqual(json.loads(lines[7]), {
            "level": "DEBUG", "msg": "converted", "unicode": "🌐",
        })
        self.assertEqual(lines[8:], ["IoError.brokenPipe"])

    def test_prometheus(self):
        with tempfile.TemporaryDirectory() as tmp:
            lines = self.run_fixture("prometheus", Path(tmp))
        self.assertEqual(lines.pop(0), "12.015 500500 1001")
        bounds = [.005, .01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10, float("inf")]

        def histogram(name, values):
            result = [f"# TYPE {name} histogram"]
            for bound in bounds:
                label = "+Inf" if bound == float("inf") else str(bound)
                result.append(f'{name}_bucket{{le="{label}"}} {sum(v <= bound for v in values)}')
            result.extend([f"{name}_sum {sum(values):.17g}", f"{name}_count {len(values)}"])
            return result

        def summary(name, values):
            result = [f"# TYPE {name} summary"]
            window = sorted(values[-1000:])
            for q in (.5, .9, .99):
                result.append(f'{name}{{quantile="{q}"}} {window[int((len(window) - 1) * q)]}')
            result.extend([f"{name}_sum {sum(values):.17g}", f"{name}_count {len(values)}"])
            return result

        expected = []
        for scrape in (1, 2):
            expected.extend(histogram("latency", [-1, .005, .01, 2, 11]))
            expected.extend(["# TYPE queue gauge", "queue 4.25",
                             "# TYPE registered counter", f"registered {scrape}",
                             "# TYPE requests counter", "requests 5"])
            expected.extend(summary("samples", list(range(1001))))
            expected.extend(["# TYPE traffic counter", "traffic 2.75",
                             "# TYPE worker gauge", f"worker {(scrape + 1) * 1.25}", "--"])
        expected.extend(["IoError.brokenPipe", "metrics: invalid name 0"])
        expected.extend(histogram("a", [1]))
        expected.extend(summary("b", [.5]))
        expected.extend(["# TYPE x gauge", "x 1", "# TYPE y counter", "y 1",
                         "# TYPE z counter", "z 0.25"])
        self.assertEqual(lines, expected)

    def test_iter(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_fixture("iter", Path(tmp)), [
                "0", "0 4 16 .", "5", "0 2 4 6 .", ".", "0 0", "0 0", "1234", "7",
                "true false", "false true", "3 4 a b .", "1 2 .", "3 4 5 .",
                "0 0 1 0 1 2 0 1 2 3 .", "0 z", "1 y", "1 true", "2 false", "0 x",
            ])

    def test_strconv_exact(self):
        def bits(f):
            return struct.unpack(">q", struct.pack(">d", f))[0]

        def canonical(f, mode):
            # Python and Go select the same significant digits, with different
            # cutoffs for switching to scientific notation in shortest mode.
            sign = "-" if math.copysign(1, f) < 0 else ""
            value = Decimal(repr(abs(f)))
            exp = value.adjusted() if value else 0
            if mode == "f" or (mode in "gG" and -4 <= exp < 6):
                s = format(value, "f")
                return sign + (s.rstrip("0").rstrip(".") if "." in s else s)
            sig = format(value.scaleb(-exp), "f").rstrip("0").rstrip(".") if value else "0"
            return sign + sig + ("E" if mode in "EG" else "e") + f"{exp:+03}"

        rng = random.Random(913)
        cases = []
        boundary = [0, 1, 2, 3, (1 << 52) - 1, 1 << 52, (1 << 52) + 1, 0x7fefffffffffffff, 1 << 63]
        boundary.extend(i << 52 | j for i in range(1, 2047) for j in (0, 1, (1 << 52) - 1))
        for word in boundary + [rng.getrandbits(64) for _ in range(10000)]:
            f = struct.unpack(">d", struct.pack(">Q", word))[0]
            if math.isfinite(f):
                cases.extend([(f"r{bits(f)}", f"{canonical(f, 'g')} {bits(f)}"),
                              (f"p{repr(f)}", str(bits(f))), (f"p{f.hex()}", str(bits(f)))])
        for f in (0., -0., 0.125, 2.5, 1.5, 0.1, 1e23, 1e-7, 1e7, 5e-324, sys.float_info.max):
            for mode in "efgEG":
                for p in (-1, 0, 1, 2, 3, 6, 17, 23):
                    expected = canonical(f, mode) if p == -1 else format(f, f".{p}{mode}")
                    cases.append((f"{mode}{p} {bits(f)}", expected))

        with localcontext() as ctx:
            ctx.prec = 1560
            for word in [0, 1, (1 << 52) - 1, 1 << 52, 0x7feffffffffffffe]:
                x, y = (struct.unpack(">d", struct.pack(">Q", i))[0] for i in (word, word + 1))
                mid = (Decimal(x) + Decimal(y)) / 2
                for value in (mid.next_minus(), mid, mid.next_plus()):
                    cases.append(("p" + str(value), str(bits(float(value)))))

        invalid, overflow = "ParseError.invalidSyntax", "ParseError.outOfRange"
        cases.extend(("p" + v, invalid) for v in (
            "", ".", "1e", "0x", "0x1.2", "1__0", "1_2", " 1", "1 ", "0x_.p0", "+NaN", "2e+bad",
        ))
        cases.extend([("p1e10000", overflow), ("p-1e-10000", str(bits(-0.))),
                      ("p+InFiNiTy", str(bits(math.inf))), ("p-inf", str(bits(-math.inf))),
                      ("pNaN", str(0x7ff8000000000001)), ("p0x_1.8p+3", str(bits(12.))),
                      ("g-1 " + str(bits(math.nan)), "NaN"), ("g2 " + str(bits(math.inf)), "+Inf"),
                      ("i0 0x_ff", "255 #255"), ("i0 077", "63 #63"), ("i0 0b11", "3 #3"),
                      ("i0 -0o17", "-15 #-15"), ("i0 1_000", "1000 #1000"),
                      ("i10 1_000", invalid), ("i0 08", invalid), ("i0 0x", invalid),
                      ("i0 _1", invalid), ("i0 0o1_", invalid), ("u10 -1", invalid),
                      ("i10 9223372036854775808", overflow), ("i10 -9223372036854775809", overflow),
                      ("u10 18446744073709551616", overflow)])
        for radix in range(2, 37):
            for kind, value in (("i", -(1 << 63)), ("i", (1 << 63) - 1), ("u", (1 << 64) - 1)):
                n, s = abs(value), ""
                while n:
                    n, rem = divmod(n, radix)
                    s = "0123456789abcdefghijklmnopqrstuvwxyz"[rem] + s
                s = ("-" if value < 0 else "") + s
                cases.append((f"{kind}{radix} {s.upper()}", f"{value} " + ("#" if kind == "i" else "") + s))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "input"
            data.write_text("".join(line + "\n" for line, _ in cases))
            output = self.run_fixture("strconv_exact", root, data)
            self.assertEqual(len(output), len(cases))
            for (line, expected), actual in zip(cases, output):
                self.assertEqual(actual, expected, line)

    def test_math_values(self):
        names = ("abs floor ceil round trunc sqrt cbrt mod remainder hypot log log2 log10 "
                 "exp exp2 pow min max copysign sin cos tan atan atan2 asin acos").split()
        vectors = json.loads((FIXTURES / "math_vectors.json").read_text())
        row = struct.Struct("<" + "q" * len(names))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src, dst = root / "input", root / "output"
            with src.open("wb") as f:
                for x, y, *_ in vectors:
                    f.write(row.pack(x, y, *([0] * (len(names) - 2))))
            self.assertEqual(self.run_fixture("math_values", root, src, dst), [])
            actual = dst.read_bytes()
        self.assertEqual(len(actual), row.size * len(vectors))

        def number(bits):
            return struct.unpack("<d", struct.pack("<q", bits))[0]

        for (x, y, *expected), values in zip(vectors, row.iter_unpack(actual)):
            for name, got, want in zip(names, values, expected):
                if math.isnan(number(want)):
                    self.assertTrue(math.isnan(number(got)), (name, x, y))
                    continue
                exact = name in names[:6] or name in ("mod", "remainder", "min", "max", "copysign")
                tolerance = 0 if exact or not math.isfinite(number(want)) else 1
                self.assertLessEqual(abs(got - want), tolerance,
                                     (name, number(x), number(y), number(got), number(want)))

    def test_regex(self):
        import re

        # Compare the shared byte-oriented syntax. Split does not insert
        # captured groups and suppresses zero-width boundary separators.
        atoms = [b"a", b"b", rb"\d", rb"\D", rb"\w", rb"\W", rb"\s", rb"\S",
                 b"[ab]", b"[a-z]", b"[^bc]", b".", rb"\.", rb"\*", b"(?:ab|a)", b"(b|c)"]
        tails = [b"", b"+", b"+$", b"*c", b"?c", b"?[a-z]+", b"+b?", b"a|bc", b"|bb", rb"\w*",
                 rb"\d+", rb"[^.]*", b"(a)?", b"(?:ba)*", b".+"]
        patterns = [a + t for a in atoms for t in tails]
        patterns += [b"^a", b"^a.*b$", b"^$", b"(ab)+", b"", b"(?P<word>a+)", rb"[\d_]+",
                     rb"[^\w]+", rb"[\s,]+", rb"[\]a\-]+", rb"\t", rb"[\t\r]", b"[-1-3]"]
        rows, expected = [], []
        rng = random.Random(539)

        def packed(items):
            return str(len(items)) + ":" + ",".join(x.hex() for x in items)

        def parts(data, matches, n):
            values = []
            start = 0
            for m in matches:
                if m.start() == m.end():
                    if not data:
                        return []
                    if m.start() in (0, len(data)):
                        continue
                values.append(data[start:m.start()])
                start = m.end()
                if len(values) == n - 1:
                    break
            return values + [data[start:]]

        def replaced(data, matches, wrap):
            pos, out = 0, bytearray()
            for m in matches if wrap else matches[:2]:
                out.extend(data[pos:m.start()])
                out.extend(b"<" + m.group() + b">" if wrap else b"_")
                pos = m.end()
            return bytes(out) + data[pos:]

        boundary = b"x" * 4094 + b"NEEDLE:123" + b"x" * 129 + b"NEEDLE:7"
        probes = {
            rb"(?P<tag>NEEDLE):(\d+)": [boundary, b"N" * 512, b"x" * 4097],
            rb"NEEDLE|ALT": [b"x" * 400 + b"ALT"],
            rb"(?:NEEDLE)?ALT": [b"x" * 512 + b"ALT"],
            rb"NEEDLE(?:ab|a)": [b"x" * 150 + b"NEEDLEab" * 3],
            rb"(ab)+c": [b"ab" * 129 + b"c"],
            rb"ab$": [b"ab" + b"x" * 180 + b"ab"],
            rb"^ab": [b"x" * 160 + b"ab"],
            rb"ab*": [b"a" * 512],
            rb"a*": [b"x" * 135],
            rb"\.go": [b"x" * 154 + b".go"],
            rb"ABCD": [b"x" * 127 + b"ABCD", b"ABCD" * 128],
            rb"abcdefghijklmnopq": [b"x" * 141 + b"abcdefghijklmnopq"],
        }
        for pattern in dict.fromkeys(patterns + list(probes)):
            regex = re.compile(pattern)
            samples = [b"", b"baabca.3b12_*\t x,-]Z", bytes(rng.choices(b"aabcde.12_ ", k=17))]
            for data in samples + probes.get(pattern, []):
                rows.append(pattern.hex() + ":" + data.hex())
                # Run suppresses an empty match immediately adjacent to
                # the end of the previous match (for example, a* on aa).
                ms = []
                for m in regex.finditer(data):
                    if ms and m.start() == m.end() == ms[-1].end():
                        continue
                    ms.append(m)
                values = [m.group() for m in ms]
                expected.append("|".join([values[0].hex() if values else "-", packed(values), packed(values[:2]),
                                          replaced(data, ms, True).hex(), replaced(data, ms, False).hex(),
                                          packed(parts(data, ms, -1)), packed(parts(data, ms, 3))]))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "corpus").write_text("\n".join(rows))
            actual = self.run_fixture("regex", root, root / "corpus")
            # Compile the same installed client against a disposable SDK
            # with no mandatory prefix. It must produce identical results.
            plain = root / "unfiltered"
            share = plain / "share/run"
            shutil.copytree(RUN.resolve().parent.parent / "share/run", share)
            module = share / "stdlib/regex/regex.run"
            text = module.read_text()
            marker = "prefix: literalPrefix(p.insts, start.entry),"
            self.assertIn(marker, text)
            module.write_text(text.replace(marker, 'prefix: "",'))
            exe = root / "reference"
            subprocess.run([RUN.resolve(), "build", "--runtime-prefix", plain, "-o", exe, FIXTURES / "regex.run"],
                           cwd=root, env=dict(os.environ, PATH=""), timeout=180, check=True, capture_output=True)
            baseline = subprocess.check_output([exe, root / "corpus"], cwd=root, timeout=120)
            self.assertEqual(actual, baseline.decode().splitlines())
            invalid = ["unmatchedParenthesis", "unmatchedParenthesis", "invalidRepetition", "invalidRepetition",
                       "invalidCharClass", "invalidCharClass", "invalidEscape", "unmatchedParenthesis", "invalidSyntax"]
            self.assertEqual(actual[:10], ["123:abc :def"] + ["RegexError." + e for e in invalid])
            self.assertEqual(len(actual[10:]), len(expected))
            for src, result, ref in zip(rows, actual[10:], expected):
                self.assertEqual(result, ref, [bytes.fromhex(x) for x in src.split(":")])
            failure = subprocess.run([root / "regex", "bad"], cwd=root, timeout=15, capture_output=True)
            self.assertNotEqual(failure.returncode, 0)
            self.assertEqual(failure.stdout, b"")
            self.assertEqual(failure.stderr, b'regex: Compile("[z-a]"): RegexError.invalidCharClass\n')

    def test_paths(self):
        import posixpath

        def clean(s):
            return posixpath.normpath("/" + s.lstrip("/") if s.startswith("/") else s)

        samples = ["", "/", "//", ".", "..", "../../z", "/../a", "a//b.c/", "c.d/e", ".file", "b.c.d", "雪/☀"]
        rng = random.Random(23)
        for _ in range(450):
            samples.append("/".join(rng.choices(["", "a", "b.", ".c", "é", ".", "..", "..", "d.e"], k=rng.randrange(12))))
        expected = [
            "n=7 0x001f/雪 %", "a42true true", "true false", "/a+b/c é", "a b+c&",
            "UrlError.invalidEscapeSequence", "UrlError.invalidEscapeSequence",
            "b/c true true", "../d/e", "../../z", ".", "paths must both be absolute or both be relative",
            "relative path depends on the current directory",
        ]
        for s in samples:
            prefix, slash, file = s.rpartition("/")
            directory = prefix + slash
            base = s.rstrip("/").rsplit("/", 1)[-1] or ("/" if s else ".")
            ext = file[file.rindex("."):] if "." in file else ""
            expected.append("|".join([clean(s), base, clean(directory), ext, directory, file, str(s.startswith("/")).lower()]))
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "paths"
            built = subprocess.run([RUN.resolve(), "build", "-o", app, FIXTURES / "paths.run"],
                                   env=dict(os.environ, PATH=""), capture_output=True, timeout=90)
            self.assertEqual(built.returncode, 0, built.stderr)
            result = subprocess.run([app, *samples], capture_output=True, timeout=30)
            self.assertEqual((result.returncode, result.stderr), (0, b"progress 2 false\n"))
            self.assertEqual(result.stdout.decode().splitlines(), expected)

    def test_collections(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self.run_fixture("collections", root), ["ok"])
            for mode in ("int", "generic"):
                result = subprocess.run([root / "collections", mode], cwd=root, capture_output=True, timeout=15)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"lower bound exceeds upper bound", result.stderr)

    def test_numeric_values(self):
        mask = 2**64 - 1

        def signed(x):
            return (x + 2**63) % (2**64) - 2**63

        def rotate(x, n):
            return signed((x << (n % 64)) | (x >> (-n % 64)))

        def counts(x, width):
            length = x.bit_length()
            trailing = (x & -x).bit_length() - 1 if x else width
            return [width - length, trailing, bin(x).count("1")]

        def base36(x):
            value = abs(x)
            digits = ""
            while value:
                value, digit = divmod(value, 36)
                digits = "0123456789abcdefghijklmnopqrstuvwxyz"[digit] + digits
            return ("-" if x < 0 else "") + (digits or "0")

        rng = random.Random(64)
        samples = [0, 1, 2**63 - 1, 2**63, mask, 0xaaaaaaaaaaaaaaaa]
        samples.extend(1 << bit for bit in range(64))
        samples.extend(rng.getrandbits(64) for _ in range(1200))
        lines, expected = [], ["true false flag=true flag=false"]
        for i, x in enumerate(samples):
            y = samples[-1 - i]
            k = rng.choice([-129, -64, -1, 0, 1, 32, 63, 64, 128, rng.randrange(-4096, 4096)])
            carry = i % 2
            lines.append(f"{signed(x)} {signed(y)} {k} {carry}")
            reverse = int(f"{x:064b}"[::-1], 2)
            swap = int.from_bytes(x.to_bytes(8, "little"), "big")
            fields = [*counts(x, 64), x.bit_length(), *counts(x & 0xffffffff, 32),
                      rotate(x, k), rotate(x, -k), signed(swap), signed(reverse),
                      signed(x + y + carry), signed(x - y - carry), signed(x * y), signed((x * y) >> 64),
                      format(signed(x), "b"), base36(signed(x)), signed(x)]
            expected.append(" ".join(map(str, fields)))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pairs").write_text("\n".join(lines))
            actual = self.run_fixture("numeric_values", root, root / "pairs")
            self.assertEqual(len(actual), len(expected))
            for i, (row, reference) in enumerate(zip(actual, expected)):
                self.assertEqual(row, reference, lines[i - 1] if i else "bool")

    def test_text_values(self):
        # The Run client checks byte buffers, UTF-8 boundaries and string
        # operations. Derive the actual encodings independently in Python.
        expected = []
        for rune in (0, 127, 128, 2047, 2048, 0xd7ff, 0xe000, 0xfffd, 0xffff, 0x10000, 0x10ffff):
            data = chr(rune).encode("utf-8")
            expected.append(" ".join(map(str, [rune, len(data), *data.ljust(4, b"\0")])))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_fixture("text_values", Path(tmp)), expected + ["ok"])

    def test_xml(self):
        from xml.etree import ElementTree as ET

        declaration = '<?xml version="1.0" encoding="UTF-8"?>'
        reencoded = ("<?xml version='1.0'?><!DOCTYPE a [<!ELEMENT a ANY>]>"
                     '<a xmlns="outer" xmlns:p="u" t="&#xA; "><p:b p:id="42"></p:b> \n'
                     '&lt;&amp;<!--ok--><?go a?><x xmlns="inner"><y></y></x><z></z></a>')
        expected = [
            "pi xml version='1.0'", "directive DOCTYPE a [<!ELEMENT a ANY>]", "start outer a",
            "attr  xmlns 6f75746572", "attr xmlns p 75", "attr  t 0a20",
            "start u b", "attr u id 3432", "end u b", "text 200a", "text 3c26",
            "comment 6f6b", "pi go a", "start inner x", "attr  xmlns 696e6e6572",
            "start inner y", "end inner y", "end inner x", "start outer z", "end outer z",
            "end outer a", reencoded.encode().hex(), "start  empty", "text 6f6b", "end  r",
            "XmlError.unclosedTag", "XmlError.mismatchedTag",
            '><a xmlns="urn:test" xmlns:ns1="urn:a" ns1:attr="A&lt;&amp;&gt;&quot;&apos;&#x9;&#xA;&#xD;">',
            '>  <b xmlns="">&lt;&amp;&gt;&#xD;</b>', "></a>",
            "XmlError.mismatchedTag", "XmlError.invalidCharacter", "XmlError.syntaxError",
            "XmlError.syntaxError", "XmlError.syntaxError", "XmlError.invalidCharacter",
            "sink error", "sink error", *["IoError.brokenPipe"] * 4,
            '<one>1</one><two z="a&amp;b">2</two>', "XmlError.unclosedTag", "XmlError.syntaxError",
            '{"two":{"#text":"2","@z":"a&b"}}', "XmlError.unexpectedEof", declaration,
            '<root id="12">', "  <a>1</a>", "  <a>2.5</a>", "  <a>hello</a>", "  <b></b>",
            "  <z>true</z>", "</root>", "XmlError.syntaxError", "XmlError.syntaxError",
        ]
        invalid = {
            "unexpectedEof": ["", "<!--only-->", "<a", "<r><![CDATA[&", "<r x=\"open", "<!DOCTYPE x ["],
            "unclosedTag": ["<a>", "<a><b/>", "<a>text"],
            "mismatchedTag": ["</a>", "<a></b>", "<a><b></a>", "<p:a xmlns:p='u' xmlns:q='u'></q:a>"],
            "invalidCharacter": [b"<a>\xff</a>", b"<a>\0</a>", "<a>&#1;</a>", "<a>&#xD800;</a>",
                                 "<a>&#x110000;</a>", "<a>\uffff</a>"],
            "syntaxError": ["<a x='1'x='2'/>", "<x a='1' a='2'/>", "<x a='<'/>", "<a:b:c/>", "<:a/>",
                            "<a:/>", "<p:x/>", "<r xmlns:p='u' xmlns:q='u' p:n='' q:n=''/>",
                            "<a xmlns:xml='x'/>", "<a xmlns:xmlns='x'/>", "<x/>nonblank", "<a/><b/>",
                            "<r>&nbsp;</r>", "<r>&#x;</r>", "<r>]]></r>", "<!--a--b--><a/>",
                            "<?xml version='1.0' encoding='utf-16'?><r/>", " <?xml version='1.0'?><r/>",
                            "<!DOCTYPE r [<!ENTITY a 'v'>]><r>&a;</r>", "<r><!DOCTYPE r></r>",
                            "<!DOCTYPE r><!DOCTYPE r><r/>", "<![CDATA[ ]]><r/>", "<r/>&#32;"],
        }

        def tree(node):
            text = "".join(x for x in [node.text, *(c.tail for c in node)]
                           if x and (not len(node) or x.strip(" \t\r\n")))
            if not node.attrib and not len(node):
                return text
            fields = {"@" + k: v for k, v in node.attrib.items()}
            if text:
                fields["#text"] = text
            for child in node:
                if child.tag not in fields:
                    fields[child.tag] = tree(child)
                else:
                    if not isinstance(fields[child.tag], list):
                        fields[child.tag] = [fields[child.tag]]
                    fields[child.tag].append(tree(child))
            return fields

        docs = ["\ufeff<ñ a='a\tb\r\nc&#13;d'/>", "<a>1<b/>2<c/>3</a>", "<a> \r<![CDATA[&]]> \t</a>",
                "<!--c--><root>1&#x1F331; &amp; 😊</root>", "<a><b>1</b><c>2</c><b>3</b></a>"]
        rng = random.Random(525)
        for _ in range(350):
            root = ET.Element("root")
            for idx in range(rng.randrange(1, 9)):
                key = rng.choice(["id", "α", "名前", "node", "node"])
                leaf = ET.SubElement(root, key, index=str(idx))
                value = rng.choice(["", "<&>", " 🌱 ", " \n\t", "a\nb", "\"'"])
                leaf.set("s", value)
                if rng.randrange(2):
                    leaf = ET.SubElement(leaf, "inner")
                leaf.text = value
            docs.append(ET.tostring(root, encoding="unicode"))
        rows = [(doc, {el.tag: tree(el)}) for doc in docs for el in [ET.fromstring(doc)]]
        rows.append(("<a xmlns='urn:a' xmlns:p='urn:p'><p:b p:id='42'/><c xmlns=''/></a>",
                     {"{urn:a}a": {"@xmlns": "urn:a", "@xmlns:p": "urn:p",
                                   "{urn:p}b": {"@{urn:p}id": "42"}, "c": {"@xmlns": ""}}}))
        for error, cases in invalid.items():
            rows.extend((case, "XmlError." + error) for case in cases)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self.run_fixture("xml", root, "check"), expected)
            source = root / "corpus"

            def run(mode):
                result = subprocess.run([root / "xml", mode, source], timeout=90, capture_output=True, text=True)
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                return result.stdout.splitlines()

            source.write_text("\n".join((doc if isinstance(doc, bytes) else doc.encode()).hex() for doc, _ in rows))
            results = run("batch")
            self.assertEqual(len(results), len(rows))
            for (doc, obj), line in zip(rows, results):
                if isinstance(obj, str):
                    self.assertEqual(line, obj, doc)
                else:
                    self.assertFalse(line.startswith("XmlError."), (doc, line))
                    parsed, emitted = bytes.fromhex(line).decode().split("\n", 1)
                    self.assertEqual(json.loads(parsed), obj, doc)
                    self.assertTrue(emitted.startswith(declaration))
                    saved = ET.fromstring(emitted)
                    original = ET.fromstring(doc)
                    self.assertEqual((saved.tag, tree(saved)), (original.tag, tree(original)), doc)
            for n, status in [(10000, "true"), (10001, "XmlError.syntaxError")]:
                source.write_text("<r>" * n + "</r>" * n)
                self.assertEqual(run("depth"), [status])
            source.write_text("<r>" + "x" * 1000000 + "</r>")
            self.assertEqual(run("depth"), ["true"])

    def check_document_mutations(self, binary, seeds, errors):
        # Each client reparses its own canonical output and checks byte
        # stability. With mutated inputs we can only require that property
        # or a declared parser error. Known answers are tested separately.
        rng = random.Random(1908)
        alphabet = b" \n\t\r#012e-=_.,{}[]|:>\"\\'&*!?>~ABCabnyZ\x00\x88\xc3\xff"
        corpus = []
        for _ in range(2048):
            sample = bytearray(rng.choice(seeds).encode())
            for _ in range(1 + rng.randrange(5)):
                offset = rng.randrange(len(sample) + 1)
                sample[offset:offset + rng.randrange(4)] = bytes([rng.choice(alphabet)])
            corpus.append(sample.hex())
        path = binary.with_suffix(".mutations")
        path.write_text("\n".join(corpus))
        result = subprocess.run([binary, "batch", path], capture_output=True, text=True, timeout=90)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), len(corpus))
        known = {binary.name.title() + "Error." + kind for kind in errors}
        successes = 0
        for source, line in zip(corpus, lines):
            if line in known:
                continue
            self.assertRegex(line, r"^(?:[0-9a-f]{2})*$", source)
            bytes.fromhex(line).decode()
            successes += 1
        self.assertTrue(0 < successes < len(corpus))

    def document_suite(self, binary, mode, digest, total, invalid):
        cases = FIXTURES / (binary.name + "_suite") / "cases.jsonl"
        data = cases.read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), digest)
        rows = [json.loads(line) for line in data.splitlines()]
        self.assertEqual(len(rows), total)
        self.assertEqual(len({r["id"] for r in rows}), total)
        self.assertEqual(sum("invalid" in r for r in rows), invalid)
        inputs = binary.with_suffix(".inputs")
        inputs.write_text("\n".join(r["input"].encode().hex() if "input" in r else r["hex"] for r in rows))
        result = subprocess.run([binary, mode, inputs], text=True, capture_output=True, timeout=120)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), total)
        for row, line in zip(rows, lines):
            with self.subTest(case=row["id"]):
                if row.get("invalid"):
                    if mode == "documents":
                        self.assertIn(line, {
                            "YamlError.syntax_error", "YamlError.unexpected_eof", "YamlError.duplicate_key",
                            "YamlError.type_mismatch", "YamlError.unsupported_tag", "YamlError.invalid_anchor",
                            "YamlError.circular_reference",
                        })
                    else:
                        self.assertIn(line, {
                            "TomlError.syntax_error", "TomlError.unexpected_eof", "TomlError.duplicate_key",
                            "TomlError.invalid_datetime", "TomlError.type_mismatch", "TomlError.mixed_array",
                        })
                elif "error" in row:
                    self.assertEqual(line, "YamlError." + row["error"])
                elif "binary" in row:
                    # Decoded binary isn't necessarily UTF-8. Inspect the bytes
                    # of both binary scalars through their canonical YAML form.
                    self.assertNotIn("Error.", line)
                    decoded = json.loads(bytes.fromhex(line))
                    self.assertEqual(len(decoded), 1)
                    binary_doc = row["binary"]
                    text = subprocess.check_output([binary, row["input"]], text=True, timeout=30)
                    fields = dict(s.split(": ", 1) for s in text.splitlines())
                    self.assertEqual(fields.keys(), binary_doc.keys())
                    self.assertEqual(decoded[0].keys(), fields.keys())
                    self.assertEqual(decoded[0]["description"], binary_doc["description"])
                    self.assertEqual(fields["description"], binary_doc["description"])
                    for field in ("canonical", "generic"):
                        self.assertTrue(fields[field].startswith("!!binary "))
                        actual = json.loads(fields[field][len("!!binary "):])
                        self.assertEqual(base64.b64decode(actual, validate=True), base64.b64decode(binary_doc[field]))
                else:
                    self.assertNotIn("Error.", line)
                    value = json.loads(bytes.fromhex(line))
                    if mode == "tagged":
                        self.assertEqual(self.normal_toml(value), self.normal_toml(row["value"]))
                    else:
                        # JSON encoding distinguishes booleans from numbers
                        # and checks both the value and count of documents.
                        self.assertEqual(json.dumps(value, sort_keys=True), json.dumps(row["docs"], sort_keys=True))

    def normal_toml(self, value):
        if isinstance(value, list):
            return [self.normal_toml(item) for item in value]
        if not isinstance(value, dict):
            self.fail(f"untyped TOML value {value!r}")
        if set(value) != {"type", "value"} or not isinstance(value["type"], str):
            return {k: self.normal_toml(v) for k, v in value.items()}
        kind, raw = value["type"], value["value"]
        self.assertIsInstance(raw, str)
        if kind == "float":
            raw = float(raw).hex()  # Compare signed zero, infinities and NaN.
        if kind in {"datetime", "datetime-local", "time-local"}:
            import re
            raw = re.sub(r"(\.\d*?[1-9])0+(?=[Z+-]|$)", r"\1", raw.upper().replace(" ", "T"))
        return kind, raw

    def test_yaml(self):
        valid = [
            ("", "null\n"), ("# only comments", "null\n"), ("---\n...\n", "null\n"),
            ("{}\n", "{}\n"), ("[]", "[]\n"), ("a: b # x\nb: # y", "a: b\nb: null\n"),
            ("[true, False, NULL, ~, on, YES, off]", "- true\n- false\n- null\n- null\n- on\n- YES\n- off\n"),
            ("[0xFF,0o77,01,-3,+123,.4,1.,1e4,-.Inf,.NaN]",
             "- 255\n- 63\n- 1\n- -3\n- 123\n- 0.4\n- 1.0\n- 10000.0\n- -.inf\n- .nan\n"),
            ("['1e4', !!str 45, !!int '42', !!float 1]", "- '1e4'\n- '45'\n- 42\n- 1.0\n"),
            ("- - a\n  - b\n- - c", "-\n  - a\n  - b\n-\n  - c\n"),
            ("- name: one\n  list:\n  - a\n  - b", "-\n  list:\n    - a\n    - b\n  name: one\n"),
            ("{a: 2, b: [1, \n 3,],}", "a: 2\nb:\n  - 1\n  - 3\n"),
            ("? k\n: v", "k: v\n"), ("[a: b, x: y]", "-\n  a: b\n-\n  x: y\n"),
            ("{0': {0k.a: null, '1x: z': [], 2': 7}, 1': 10}", "0':\n  0k.a: null\n  '1x: z': []\n  2': 7\n1': 10\n"),
            ("- &f\n  k: value\n- *f", "-\n  k: value\n-\n  k: value\n"),
            ("z: &a [1, 2]\na: *a", "a:\n  - 1\n  - 2\nz:\n  - 1\n  - 2\n"),
            ("a: 'it''s me'\nb: http://host/#x", "a: it's me\nb: http://host/#x\n"),
            ("a: plain\n  text\n\n  again", "a: |2-\n  plain text\n  again\n"),
            ("a: >-\n  one\n  two\n\n  four\n", "a: |2-\n  one two\n  four\n"),
            ("a: |2\n  one\n    two\nb: 42", "a: |2\n  one\n    two\nb: 42\n"),
            ("|+\n  a\n\n", '"a\\x0a\\x0a"\n'),
            ("!!binary Zm9v", "foo\n"), ("!!binary /w==", '!!binary "/w=="\n'),
            ("%YAML 1.2\n%TAG !c! tag:yaml.org,2002:\n--- !c!str true\n", "'true'\n"),
            ('"one\\\n  two"', "onetwo\n"), ('"\\x61\\u00e9\\U0001F331"', "aé🌱\n"),
            ('"\\0\\a\\t\\N\\_\\L\\P\\u0021"', '!!binary "AAcJwoXCoOKAqOKAqSE="\n'),
            ("\ufeffkey: Zürich\r\n", "key: Zürich\n"),
        ]
        invalid = {
            "duplicate_key": ["k: 1\nk: 2", "{x: 1, x: 2}", "01: a\n'1': b", "true: a\nTRUE: b"],
            "circular_reference": ["&a [*a]", "foo: &a {value: *a}"],
            "invalid_anchor": ["*missing", "&", "x: *undef"],
            "type_mismatch": ["? [a, b]\n: complex", "!!int 'no'", "!!seq {a: 1}", "!!map []"],
            "unsupported_tag": ["!local foo", "!!timestamp 2024-01-03"],
            "unexpected_eof": ["[", "[1, 2", "{a:", "'unterminated", '"open'],
            "syntax_error": ["one\n---\ntwo", "\tbad: key", "key:\n\t- 1", "a: b: c", "[1,,2]", "|0\n x",
                             '"\\uD800"', '"\\U00110000"', '"\\X"', "a: 1\n   b: 2", "%YAML 1.2\nx: bad",
                             b"x: \xff", b"x: \x00", b"# \x08", "[" * 1001 + "0" + "]" * 1001],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self.run_fixture("yaml", root, "access"), [
                "YamlError.duplicate_key", '[true,null,{"s":"hello"}]', "counts:", "  - 0", "  - 1",
                "names:", "  - '123'", "  - run", "YamlError.type_mismatch"])
            binary = root / "yaml"
            streams = subprocess.run([binary, "streams"], capture_output=True, text=True, timeout=20)
            self.assertEqual((streams.returncode, streams.stderr), (0, ""))
            self.assertEqual(streams.stdout.splitlines(), [
                "YamlError.unexpected_eof", "123", "'true'", "k:", "  - 1", "  - 2", "null", "false",
                "YamlError.unexpected_eof", "output failed", "input failed", "IoError.brokenPipe",
                "IoError.brokenPipe", "IoError.invalidArgument"])

            def batch(mode, rows):
                path = root / "corpus"
                path.write_text("\n".join((s if isinstance(s, bytes) else s.encode()).hex() for s, _ in rows))
                result = subprocess.run([binary, mode, path], capture_output=True, text=True, timeout=120)
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertEqual(len(result.stdout.splitlines()), len(rows))
                for (text, expected), line in zip(rows, result.stdout.splitlines()):
                    if line.startswith("YamlError."):
                        self.assertEqual(line, expected, repr(text)[:180])
                    elif mode == "batch":
                        self.assertEqual(bytes.fromhex(line).decode(), expected, repr(text)[:180])
                    else:
                        self.assertEqual(json.loads(bytes.fromhex(line)), expected, repr(text)[:180])

            for error, examples in invalid.items():
                valid.extend((s, "YamlError." + error) for s in examples)
            batch("batch", valid)
            self.document_suite(binary, "documents",
                                "e99744734f1746e1f3fcd80f85cd7cab567c259b0c8a1546d09c84e6d45bca20", 402, 94)
            aliases = "- &a [x]\n" + "".join(
                f"- &{chr(i)} [" + ",".join(["*" + chr(i - 1)] * 10) + "]\n" for i in range(98, 107))
            deep_alias = "- &a " + "[" * 750 + "x" + "]" * 750 + "\n- " + "[" * 300 + "*a" + "]" * 300
            batch("batch", [(data, "YamlError.syntax_error") for data in (
                aliases, deep_alias, 'a: "value\n# text"', "a: 'a\n\tb'", "a: [b,\n\tc]",
            )])
            # JSON is a YAML subset. Exercise both tree and dynamic conversion
            # and compare the result with the independently generated input.
            rng = random.Random(527)
            corpus = []
            for _ in range(500):
                payload = rng.choice(["", "a'b", "1e4", "null", "🌱", " #", "a: b", "x\ny", "\n", "a\tb"])
                obj = {payload: [rng.randrange(-2**63, 2**63), None, False, [], {"text": payload}]}
                corpus.append((json.dumps(obj, ensure_ascii=False, separators=(",", ":")), obj))
            batch("json", corpus)
            # Check values independently of the emitter's preferred style.
            # Nested block scalars must preserve indentation and trailing LFs.
            batch("json", [
                ("- text: |2-\n    first\n      second\n  tail: '1e4'\n",
                 [{"text": "first\n  second", "tail": "1e4"}]),
                ("a: |+\n  last\n\n\nb: |-\n  end\n", {"a": "last\n\n\n", "b": "end"}),
                ("a: >-\n  one\n  two\n\n  three\n", {"a": "one two\nthree"}),
                ("a: |+\n\nb: '01'\n", {"a": "\n", "b": "01"}),
            ])
            self.check_document_mutations(binary, [
                "- &f\n  k: value\n- *f\n", "---\nfoo: ['42', null, true]\n...\n",
                "x: |\n  alpha\n  beta\n", '!!str "hello"\n', "{a: 2, b: [1, 3,],}",
                "abc: 42\nxyz: &key [1,3]\nhi: *key\n", "key: Zürich\n",
                "---\nx:\n- x: true\n  y: [{foo: ab}]\n",
            ], invalid)
            deep = "[" * 1000 + "1" + "]" * 1000
            result = subprocess.run([binary, deep], capture_output=True, timeout=90)
            self.assertEqual((result.returncode, result.stderr), (0, b""))
            self.assertEqual(result.stdout, b"".join(b"  " * i + b"-\n" for i in range(999)) + b"  " * 999 + b"- 1\n")

    def test_toml(self):
        # Each successful parse is serialized twice. The client checks that
        # the second result is byte-identical before printing the first.
        valid = [
            ("", ""), ("[x]", "[x]\n"), ("x.y=2", "[x]\ny = 2\n"), ("[[a]]", "[[a]]\n"),
            ("a.b=1\na.c=2", "[a]\nb = 1\nc = 2\n"),
            ("a = [1, # comment\r\n true, 'hi', [2],]", 'a = [1, true, "hi", [2]]\n'),
            ("x = {z = 'foo', a = {b = 0}}", '[x]\nz = "foo"\n[x.a]\nb = 0\n'),
            ("[[x]]\nk = 3\n[x.child]\nn = 1\n[[x]]\nk = 5",
             "[[x]]\nk = 3\n[x.child]\nn = 1\n[[x]]\nk = 5\n"),
            ("[a.b.c]\n[a]\nx=2", "[a]\nx = 2\n[a.b]\n[a.b.c]\n"),
            ("a=0xFF_FF\nb=0b101\nc=0o71", "a = 65535\nb = 5\nc = 57\n"),
            ("a=-9223372036854775808\nb=9223372036854775807", "a = -9223372036854775808\nb = 9223372036854775807\n"),
            ("k=+inf\nm=nan\np=-inf", "k = inf\nm = nan\np = -inf\n"),
            ("x=123e-2\ny=-0.0\nz=1e0", "x = 1.23\ny = -0.0\nz = 1.0\n"),
            ('k="""\r\nline\\  \n   two"""', 'k = "linetwo"\n'),
            ('"a.b" = "\\U0001F331"\n"" = "x"', '"" = "x"\n"a.b" = "🌱"\n'),
            ("k='''\nhi 'there'''", 'k = "hi \'there"\n'),
            ("\ufeffx = 'Zürich'\r\n", 'x = "Zürich"\n'),
        ]
        for timestamp in ("2000-02-29", "12:59:59.00001", "2024-02-29t01:02:03",
                          "2000-02-29 00:00:00.0001Z", "1979-05-27T07:32:00-07:00"):
            valid.append(("x=" + timestamp, "x = " + timestamp + "\n"))
        # Seeded generated documents exercise sorting, array values and
        # independent Python integer/string formatting even without tomllib.
        rng = random.Random(523)
        generated_start = len(valid)
        for _ in range(500):
            n = rng.randrange(-2**63, 2**63)
            text = json.dumps(rng.choice(["abc", "ø", "a.b", '"', "\\", ""]), ensure_ascii=False)
            valid.append((f"z=[{n},{text}]\n[a]\ny={n}\nx=true", f"z = [{n}, {text}]\n[a]\nx = true\ny = {n}\n"))
        generated_end = len(valid)
        deep = "[" * 256 + "42" + "]" * 256
        valid.append(("x=" + deep, "x = " + deep + "\n"))
        large = "x" * (1024 * 1024)
        valid.append(("v='" + large + "'", 'v = "' + large + '"\n'))
        invalid = {
            "duplicate_key": ["a=1\na=1", "[a]\n[a]", "a=1\n[a]", "a.b=1\n[a]",
                              "a={k=1,k=2}", "a={}\na.x=2", "a=[]\n[[a]]", "[a.b]\n[a]\nb.c=2"],
            "invalid_datetime": ["x=1900-02-29", "x=2020-13-01", "x=24:00:00", "x=12:59:60",
                                 "x=12:30:00Z", "x=2024-01-01T00:00:00+24:00"],
            "unexpected_eof": ["x=", "x=[1,", 's="open', "[a"],
            "syntax_error": ["x=" + "[" + deep + "]", "x=01", "x=0_2", "x=0x_0", "x=+0xff", "x=1.",
                             "x=1e", "x=-9223372036854775809", "x=9223372036854775808", "x=1e500",
                             "x=1\r", "x=1 y=2", "k = {x=3,}", 'k="\\a"', 'k="\\uD800"', 'k="\\U00110000"',
                             "x=1 # bad\x01", "x=[1,,2]", "x=TRUE", "a..b=1", b"x='\xff'"],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "run.toml"
            path.write_text('[package]\ncount=0\nactive=false\nname=""\nsize=1.5\nfeatures=["a",{key="value"}]\n')
            self.assertEqual(self.run_fixture("toml", root, "access", path), [
                "access ok", "n = 42", 'name = "test"', "", 'keys = ["a", "b"]', "sizes = [0, 7]",
                "TomlError.unexpected_eof", "[key]", 'a = [true, 1, "x"]', "TomlError.type_mismatch 81",
                "output failed", "IoError.brokenPipe", "input failed", "TomlError.type_mismatch"])
            corpus = [(data.encode(), text.encode().hex()) for data, text in valid]
            for code, cases in invalid.items():
                corpus.extend((s if isinstance(s, bytes) else s.encode(), "TomlError." + code) for s in cases)
            path.write_text("\n".join(data.hex() for data, _ in corpus))
            proc = subprocess.run([root / "toml", "batch", path], capture_output=True, text=True, timeout=60)
            self.assertEqual((proc.returncode, proc.stderr), (0, ""))
            lines = proc.stdout.splitlines()
            self.assertEqual(len(lines), len(corpus))
            for (data, expected), actual in zip(corpus, lines):
                self.assertEqual(actual, expected, data[:200])
            if sys.version_info >= (3, 11):
                import tomllib
                for i in range(generated_start, generated_end):
                    source = valid[i][0]
                    emitted = bytes.fromhex(lines[i]).decode()
                    self.assertEqual(tomllib.loads(source), tomllib.loads(emitted), source)
            self.document_suite(root / "toml", "tagged",
                                "fdbed6583493d4fceb88376c33187a3ba6f81fe6a7ea6693637b8becf4c8b3ab", 679, 474)
            self.check_document_mutations(root / "toml", [
                '[a]\nx=0xFF_FF\ny = [1, true, "text"]', "[[user]]\nid=-4.0\nname='user'\n",
                "x = 2000-02-29T00:00:00Z\n", 'key = """a\n\\u00e9"""\n',
                "k = {x = [3], y = {q = 0}}\n", '"a.b" = "Zürich"\n',
            ], invalid)

    def test_json_fields(self):
        inputs = [
            b'{}', b'[]', b'{"keep": 0, "keep": 7, "none": 1}',
            br'{"k\u0065ep": {"x": [false, 2, "a\tb", null]}, "ignored": [{"keep": 1}]}',
            br'{"k\u0065ep": [1], "keep": [2], "": 0, "drop": [[], [42], {"x": 2}]}',
            br'{"skip":"\ud800\udfff\n\t\u0000", "key": -0.5e-15}',
            b'{"keep":"\xff", "drop":"\xff"}', b'{"x": [1,]}', b'{"keep":0,"x":{"y":}}',
            br'{"drop":"\z"}', br'{"drop":"\u1fxx"}', br'{"drop":{"\x":1}}',
            b'{"drop":"\x00"}', b'{"drop":1e999}', b'{"drop":01}', b'{"drop":true}[]',
            b'{"drop":false', b'{"drop":1.}', b'{"drop":-1e+}', b'{"keep":1,"drop":[7}',
            b'{"drop":' + b'[' * 10000 + b']' * 10000 + b'}',
            b'null', b'42', b'[{"keep":1},null]', b'[1,]', b'',
        ]
        rng = random.Random(417)
        for i in range(24):
            record = {"keep": [rng.randrange(200), {"keep": i, "other": []}],
                      "ключ": "𐀀", "drop": [0, 42, None, True, "\t", i * 1e20]}
            value = [record, {}, {"key": "ok"}] if i % 2 else record
            inputs.append(json.dumps(value, ensure_ascii=i % 3 == 0).encode())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            corpus = root / "cases"
            corpus.write_text("\n".join(s.hex() for s in inputs))
            actual = self.run_fixture("json_fields", root, corpus)
        stream = ['{"keep":1}', '[{"keep":[2,3]},{}]', '{}', '7', 'JsonError.syntaxError', 'JsonError.syntaxError']
        self.assertEqual(actual[:25], stream * 4 + ['{}'])
        self.assertEqual(len(actual[25:]), len(inputs) * 2)
        for i, data in enumerate(inputs):
            full, selected = actual[25 + i * 2:27 + i * 2]
            if full.startswith("JsonError."):
                self.assertEqual(selected, full, data[:80])
                continue
            decoded = json.loads(full)
            records = decoded if isinstance(decoded, list) else [decoded]
            if any(not isinstance(record, dict) for record in records):
                self.assertEqual(selected, "JsonError.typeMismatch", data[:80])
                continue
            expect = [{k: v for k, v in record.items() if k in ("keep", "key", "ключ", "")} for record in records]
            self.assertEqual(json.loads(selected), expect if isinstance(decoded, list) else expect[0], data[:80])

    def test_json(self):
        expected = [
            "12", str(struct.unpack(">q", struct.pack(">d", .1))[0]), "false", "x",
            "JsonError.syntaxError", '{"a":[null,false,12,0.1,"x",{},[]],"b":null}',
            "JsonError.typeMismatch 99", "true x 123", *(["JsonError.typeMismatch"] * 4),
            r'"\u0000\b\t\n\f\r\u001f\"\\' + "\x7f" + r'\ufffd<>&"',
            "[true,false]", "[1,0.000001,1e-7,100000000000000000000,1e+21,-0]",
            "[-9223372036854775808,9223372036854775807]", '["","abc"]', "[null,true]",
            '{"a":8,"ы":-7}', '{"s":"text"}', '{"b":false}',
            "[-1,-222,-3,-4,255,65535,4000000000,18446744073709551615]",
        ]
        expected.extend([r'{"s":"\\\"{}["}', '{}', '[3]', "true", "false", "null", '"text"',
                         "-0.0000125", "36", "JsonError.unexpectedEof"] * 4)
        expected.extend([
            "JsonError.syntaxError", "JsonError.syntaxError", "input error",
            "JsonError.unexpectedEof", "output error", "IoError.brokenPipe", "IoError.brokenPipe",
            "{", '>"a": [', ">true,", ">2", ">],", '>"b": []', ">}",
            *json.dumps({"a": [True, 2], "b": []}, indent=2).splitlines(),
            "JsonError.syntaxError", "JsonError.syntaxError",
        ])
        cases = {
            b"": "unexpectedEof", b" \r\t": "unexpectedEof", b'"': "unexpectedEof",
            b'"\x1f"': "invalidCharacter", br'"\uXX00"': "invalidCharacter",
            br'"\u00': "unexpectedEof", br'"\q"': "invalidCharacter",
            b"+2": "invalidCharacter", b".3": "invalidCharacter", b"-": "unexpectedEof",
            b"01": "syntaxError", b"5.": "unexpectedEof", b"5e": "unexpectedEof",
            b"1e+": "unexpectedEof", b"1e-": "unexpectedEof", b"1e400": "overflow",
            b"1e" + b"9" * 2000: "overflow", b"null true": "syntaxError",
            b"false\x0c": "syntaxError", b"NaN": "invalidCharacter", b"tru": "unexpectedEof",
            b"[1,]": "syntaxError", b"[1 2]": "syntaxError", b"[": "unexpectedEof",
            b"{1:2}": "syntaxError", b'{"a"}': "syntaxError", b'{"x":3,}': "syntaxError",
        }
        lines = list(cases)
        expected.extend("JsonError." + code for code in cases.values())
        lines += [b'"\xff\xfe"', br'"\ud800\ud83d\ude00\udc00"', br'"\/\b\t\n\r\f"',
                  b'{"x":{"a":[1]},"x":2}', b"-0", b"9223372036854775808",
                  b"-9223372036854775809", b"5e-324", b"1.7976931348623157e308",
                  b"2.2250738585072014e-308", b"-123e-" + b"9" * 2000]
        expected += ['"��"', '"�😀�"', r'"/\b\t\n\r\f"', '{"x":2}', "0",
                     "9223372036854776000", "-9223372036854776000", "5e-324",
                     "1.7976931348623157e+308", "2.2250738585072014e-308", "-0"]
        rng = random.Random(476)
        def tree(depth):
            kind = rng.randrange(7 if depth else 5)
            if kind == 0:
                return None
            if kind == 1:
                return rng.choice([False, True])
            if kind == 2:
                return rng.randrange(-2**63, 2**63)
            if kind == 3:
                return rng.randrange(-10**10, 10**10) + 0.125
            if kind == 4:
                return "".join(rng.choices('abc/"\\\0\b\r\n\t<>&éÿλ☺😀[,]{}', k=rng.randrange(21)))
            if kind == 5:
                return [tree(depth - 1) for _ in range(rng.randrange(5))]
            return {rng.choice("zyxabcéλ😀") + str(i): tree(depth - 1) for i in range(rng.randrange(5))}
        for doc in [tree(5) for _ in range(512)] + [{"x": "a" * 50000 + "😀"}]:
            lines.append(json.dumps(doc).encode())
            expected.append(json.dumps(doc, separators=(",", ":"), sort_keys=True, ensure_ascii=False))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "json-lines"
            data.write_bytes(b"\n".join(lines) + b"\n")
            actual = self.run_fixture("json", root, data)
            self.assertEqual(len(actual), len(expected))
            for i, (got, want) in enumerate(zip(actual, expected)):
                self.assertEqual(got, want, f"output line {i + 1}")

    def test_sort(self):
        order = sorted(range(159), key=lambda i: i * 7 % 11)
        expected = [str(sum(i * 7 % 11 < 6 for i in order)), str(sum(order))] * 3
        values = sorted((4096 - i) * 293 % 997 for i in range(4096))
        words = sorted(map(str, values))
        index = sum(i < 400 for i in values)
        expected.extend(["0 2 5", f"{sum(w < '4' for w in words)} {index} {index}",
                         f"{words[333]} {values[333]} {values[333]}"])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_fixture("sort", Path(tmp)), expected)

    def test_errors(self):
        outer = "reading: open config at 5: missing"
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_fixture("errors", Path(tmp)), [
                outer + " open config at 5: missing", "true false true", "true true",
                "context: first 1", "second 2", "first 3", outer, "true true true",
                "3 context: first 1", "second 2", "true true", "1 2",
                "false false false", "1", "true", "missing", outer,
            ])

    def test_clock_events(self):
        import time

        expected = ["true true false -1 -1", "true true false false"]
        for sec in (-2208988801, -1, 0, 951868799, 951868800, 1709251199, 2147483648, 4107542400):
            stamp = time.gmtime(sec)
            fields = (*stamp[1:6], sec * 1000 + 123, sec * 10**9 + 123456789)
            expected.append(" ".join(map(str, fields)))
        with tempfile.TemporaryDirectory() as tmp:
            app = self.build_stdlib_client("clock_events", Path(tmp))
            for workers in (1, 4):
                start = time.time_ns()
                result = subprocess.run([app], capture_output=True, text=True, timeout=15,
                                        env=dict(os.environ, RUN_MAXPROCS=str(workers)))
                end = time.time_ns()
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                lines = result.stdout.splitlines()
                self.assertEqual(lines[:10], expected)
                self.assertLessEqual(start, int(lines[10]))
                self.assertLessEqual(int(lines[10]), end)
                self.assertEqual(lines[11:], ["true true", "true true", "true", "true false",
                                              "true false", "true true false", "true true"])
            invalid = subprocess.run([app, "invalid"], cwd=tmp, capture_output=True, timeout=10)
            self.assertNotEqual(invalid.returncode, 0)
            self.assertIn(b"ticker interval must be positive", invalid.stderr)

    def test_testing_flow(self):
        # The inner suite is an intentional mixture of outcomes. Its exit
        # status and diagnostics are the expected values of this outer test.
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "flow_test.run"
            shutil.copyfile(FIXTURES / "testing_flow.run", source)
            result = subprocess.run([RUN.resolve(), "test", "-v", "--timeout", "1m", "--parallel", "2",
                                     "--bench", ".", "--benchtime", "3x", source],
                                    cwd=tmp, env=dict(os.environ, RUN_MAXPROCS="4", PATH=""),
                                    capture_output=True, text=True, timeout=180)
            self.assertEqual(result.returncode, 1, result.stderr)
            out = result.stdout
            self.assertIn("6 passed, 5 failed, 11 total, 0 skipped", out)
            self.assertNotIn("unreachable", out)
            self.assertIn("empty result 0 true", out)
            self.assertIn("    log line\n    case describe 3\n", out)
            self.assertIn("--- SKIP: describe/skip_here", out)
            self.assertIn("    describe/skip_here\n    skipped: intentional child", out)
            self.assertLess(out.index("serial before resume"), out.index("parallel resumed"))
            self.assertIn("    one\n    two 2\n    state true\n", out)
            self.assertIn("cleanup ran\n--- FAIL: now", out)
            self.assertIn("    fatal message\n", out)
            self.assertIn("    fatal number 14\n", out)
            self.assertIn("parent observed true", out)
            self.assertIn("--- FAIL: child failure/failed_leaf", out)
            self.assertEqual([s for s in out.splitlines() if s.startswith("input ")], ["input 7 seed", "input 11 extra"])
            self.assertRegex(out, r"Benchmarkmetrics\s+3\s+[\d.]+ ns/op\s+[\d.]+ MB/s\s+9 items")
            self.assertRegex(out, r"Benchmarkparent/inner_work\s+3\s+[\d.]+ ns/op\s+5 things")
            folder = out.split("folder ", 1)[1].splitlines()[0]
            self.assertFalse(Path(folder).exists(), folder)

    def test_testing_operators(self):
        operators = ("eq ne gt gte lt lte between isTrue isFalse isNil notNil isErr isOk "
                     "hasPrefix hasSuffix contains matches hasLen hasCap isEmpty notEmpty "
                     "containsAll containsAny all any none not approx typeOf").split()
        # Each row contains two passing samples followed by two failures.
        expected = [f"1100 {name}" for name in operators]
        expected += ["1" * 15 + "0" * 8 + " edge", "false false", "true"]
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_fixture("testing_expect", Path(tmp)), expected)

    def test_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lines = self.run_fixture("flag", root)
            self.assertEqual(lines, [
                "abc 5 false 1.5 1500000000  0 0",
                "Usage: demo [flags]", "", "Example", "", "Flags:",
                "  --id string      identifier (required)",
                "  --n int          count (default: 5)",
                "  --v              verbose (default: false)",
                "  --wait duration  delay (default: 1.5s)",
                "  --word string    a string (default: abc)",
                "  --x float        factor (default: 1.5)",
                "  --help           Show this help",
                "required flag(s) not set: -id",
                " 16 true 1000 -5400000000000 abc 6 2", " file -n ",
                "id string  true true", "n int 5 false true", "v bool false false true",
                "wait duration 1.5s false true", "word string abc false true",
                "x float 1.5 false true",
                'invalid value "bad" for flag -n: ParseError.invalidSyntax',
                "16 0 false false true", "flag needs an argument: -n",
                "flag provided but not defined: -unknown",
                'invalid value "YES" for flag -v: ParseError.invalidSyntax',
                "16 false 5410250000001 3 2 -n", "n int 5 count false false",
                "true false 3", "- --v 1", "123 2 0",
                "Usage: root [flags] <command>", "", "A tool", "", "Commands:",
                "  ls     list", "  serve  serve files", "", "Flags:",
                "  --global int  global option (default: 1)",
                "  --help        Show this help",
                "9 serve start 1234 0 file true", "22 true", 'unknown command "other"',
                "true false", "required flag(s) not set: -b, -d, -f, -z", "4", "7 true 1",
            ])

            def run(*args):
                return subprocess.run([root / "flag", *args], capture_output=True, text=True,
                                      timeout=10, check=True, env=dict(os.environ, PATH=""))

            for value, forms in (("true", "1 t T TRUE true True"), ("false", "0 f F FALSE false False")):
                for form in forms.split():
                    proc = run("--name=Ada", "-n", "-42", f"-verbose={form}", "input")
                    self.assertEqual(proc.stdout, f"Ada -42 {value} input\n")
                    self.assertEqual(proc.stderr, "")
            for opts in (["-n", "16"], ["-n=0x10"], ["--n", "0o20"], ["--n=0b1_0000"]):
                self.assertEqual(run("--name", "A", *opts, "--", "-z").stdout, "A 16 false -z\n")
            self.assertIn("outOfRange", run("--n=9223372036854775808").stdout)
            for arg in ("--help", "-help", "-h"):
                proc = run(arg)
                self.assertEqual(proc.stdout, "FlagError.helpRequested\n")
                self.assertEqual(proc.stderr.splitlines()[1:], [
                    "", "Flags:", "  --n int        count (default: 9)",
                    "  --name string  user (required)", "  --verbose      verbose (default: false)",
                    "  --help         Show this help",
                ])
            durations = {
                "0": "0 0s", "1h": "3600000000000 1h0m0s", "2h45m": "9900000000000 2h45m0s",
                "-2ms": "-2000000 -2ms", ".5µs": "500 500ns", "1.25us": "1250 1.25µs",
                "1.12345678999999999999s": "1123456789 1.123456789s",
                "9223372036854775807ns": "9223372036854775807 2562047h47m16.854775807s",
                "-9223372036854775808ns": "-9223372036854775808 -2562047h47m16.854775808s",
            }
            invalid = ["", "+", ".s", "1", "0.1", "5x", "1h-1m", "9223372036854775808ns",
                       "-9223372036854775809ns", "18446744073709551617ns"]
            self.assertEqual(run("duration", *durations, *invalid).stdout.splitlines(),
                             list(durations.values()) + ["error"] * len(invalid))

    def test_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lines = self.run_fixture("cli", root, "inspect")
            self.assertEqual(lines, [
                "true app server app", "true false true", "true true true", "start (go, up)",
                "app server start --config|server|--bind=a|-port|30|file", "app --|server",
                "Product tools", "", "Usage:", "  app [command]", "", "Available Commands:",
                "  list     List items", "  server   Manage servers", "", "Flags:",
                "  --color          use color (default: false)",
                "  --config string  config file (default: none)",
                "  --debug          debug mode (default: false)",
                "  -h, --help       help for app", "",
                'Use "app [command] --help" for more information about a command.',
                "before app server start", "run app server start file", "after app server start",
                "color string false", "port int true", "bind string true", "config string true",
                "debug bool false", "server false false auto 30 a", "true", "app server list",
            ])

            def invoke(args, code=0, error=""):
                result = subprocess.run([root / "cli", *args.split()], capture_output=True,
                                        text=True, timeout=10, cwd=root)
                self.assertEqual(result.returncode, code, (args, result.stdout, result.stderr))
                self.assertEqual(result.stderr, error, args)
                return result.stdout.splitlines()

            self.assertEqual(invoke("validate"), [
                'unknown command "bad" for "app list"', "accepts 1 arg(s), received 0",
                "requires at least 2 arg(s), only received 1", "accepts at most 1 arg(s), received 2",
                "accepts between 1 and 2 arg(s), received 0", 'invalid argument "other" for "app list"',
            ])
            self.assertEqual(invoke("server go arg --port=7070 --config path --color=red --debug --bind=addr"), [
                "before app server start", "run app server start arg", "after app server start",
                "path true false red 7070 addr",
            ])
            self.assertEqual(invoke("server up --help"), [
                "Start it", "", "Usage:", "  app server start [flags]", "", "Aliases:",
                "  start (go, up)", "", "Examples:", "  app server start a", "", "Flags:",
                "  --color string  output color (default: auto)",
                "  --port int      port number (default: 80)",
                "  -h, --help      help for start", "", "Global Flags:",
                "  --bind string    bind address (default: any)",
                "  --config string  config file (default: none)",
                "  --debug          debug mode (default: false)",
            ])
            self.assertEqual(invoke("default arg"), ["run cli default arg"])
            self.assertEqual(invoke("server stop"), ["run app server stop "])
            self.assertEqual(invoke("ls -- --help"), ["run app list --help"])
            self.assertEqual(invoke("--version"), ["app version 1.2.3"])
            self.assertEqual(invoke("old", error='Command "app old" is deprecated, use list\n'), ["run app old "])
            self.assertEqual(invoke("serve", 2, 'Error: unknown command "serve" for "app"\n\n'
                                    'Did you mean this?\n    server\nUsage:\n  app [command]\n'), [])
            self.assertEqual(invoke("server go silent", 2), ["before app server start", "run app server start silent"])
            self.assertEqual(invoke("server go error", 2, "Error: handler failed\n"),
                             ["before app server start", "run app server start error"])
            self.assertEqual(invoke("server start", 2, "Error: accepts 1 arg(s), received 0\n"
                                    "Usage:\n  app server start [flags]\n"), [])
            self.assertEqual(invoke("quiet server start --bad", 2), [])
            for cmd, message in [("duplicate", 'duplicate command "ls"'), ("cycle", "command cycle")]:
                result = subprocess.run([root / "cli", cmd], capture_output=True, text=True,
                                        timeout=10, cwd=root)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("cli: " + message, result.stderr)

    def test_zstd(self):
        cli = shutil.which("zstd")
        self.assertIsNotNone(cli, "zstd CLI is required for the interoperability check")
        rng = random.Random(8878)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "in", root / "out"
            encoder, decoder = root / "zstd_encode", root / "zstd_decode"
            error = "ZstdError.corruptInput"
            short = "ZstdError.unexpectedEof"
            self.assertEqual(self.run_fixture("zstd_encode", root, "check"),
                             [error] * 3 + ["true abc"] + ["sink failed"] * 3 + ["2"]
                             + ([error] * 3 + ["2"]) * 2)
            empty = bytes.fromhex("28b52ffd240001000099e9d851")
            source.write_bytes(empty)
            self.assertEqual(self.run_fixture("zstd_decode", root, source, output), [])
            self.assertEqual(output.read_bytes(), b"")

            def tool(args, data=b""):
                result = subprocess.run(args, input=data, capture_output=True, timeout=90)
                self.assertEqual(result.returncode, 0, (args, result.stderr[:500]))
                self.assertEqual(result.stderr, b"", args)
                return result.stdout

            def native(app, payload, *args, failure=None):
                source.write_bytes(payload)
                if output.exists():
                    output.unlink()
                status = tool([app, source, output, *map(str, args)])
                if failure is not None:
                    self.assertEqual(status.decode().strip(), failure, args)
                    self.assertFalse(output.exists())
                    return
                self.assertEqual(status, b"", args)
                return output.read_bytes()

            def compress(data, level=3, *flags):
                source.write_bytes(data)
                return tool([cli, "-q", "--ultra", f"-{level}", *flags, "-c", source])

            def unpack(frame, *flags):
                return tool([cli, "-q", "-d", *flags, "-c"], frame)

            self.assertEqual(native(decoder, b""), b"")
            self.assertEqual(native(encoder, b""), empty)
            # A stable, mixed English corpus, independent of the implementation.
            prose = (ROOT / "LICENSE").read_bytes()
            text = (prose * (2**20 // len(prose) + 1))[:2**20]
            random_bytes = rng.randbytes(2**20)
            zeros = bytes(2**20)
            cases = [b"x", b"abc" * 32, bytes(range(256)) * 101, zeros, random_bytes, text]
            cases += [text[:2**17 + delta] for delta in (-1, 0, 1)]
            cases += [bytes(rng.randrange(35, 101) for _ in range(35000))]
            for data in cases:
                for level in (1, 3, 10, 19):
                    with self.subTest(length=len(data), level=level):
                        reference = compress(data, level)
                        self.assertEqual(native(decoder, reference), data)
                        frame = native(encoder, data, level)
                        self.assertEqual(unpack(frame), data)
                        self.assertEqual(native(decoder, frame), data)
                        self.assertTrue(frame[4] & 4)
                        if level == 3:
                            self.assertEqual(native(encoder, data), frame)
                        if data is zeros:
                            self.assertLess(len(frame), 100)
                        elif data is random_bytes:
                            self.assertLess(len(frame), len(data) * 1.001 + 20)
                        elif data is text and level in (1, 3, 19):
                            self.assertLessEqual(len(frame), len(reference) * (1.15 if level == 3 else 1.25))
            for flags in (("--no-check",), ("--no-content-size",), ("--zstd=wlog=10",), ("--long=27",)):
                frame = compress(text[:131073], 22, *flags)
                self.assertEqual(native(decoder, frame, 7, 4096), text[:131073])

            skip = bytes.fromhex("5f2a4d1803000000") + b"xyz"
            payload = text[:3200]
            frame = compress(payload)
            multi = skip + empty + frame + skip + frame + empty
            self.assertEqual(native(decoder, multi), payload * 2)
            for step in (1, 13, 4096, 2**20):
                self.assertEqual(native(decoder, multi, 1, step), payload * 2)
            for size in (1, 100, 131072):
                data = payload if size == 1 else text[:190000]
                stream = native(encoder, data, 3, size)
                self.assertEqual(unpack(stream), data)
                self.assertEqual(unpack((root / "out.again").read_bytes()), data)
                # End the flushed prefix with an empty last block. It has
                # no checksum yet, so clear only the frame checksum bit.
                prefix = bytearray((root / "out.prefix").read_bytes())
                prefix[4] &= ~4
                flushed = (len(data) // 2 + size - 1) // size * size
                self.assertEqual(unpack(prefix + b"\x01\0\0"), data[:flushed])
            raw = root / "raw.dict"
            raw.write_bytes(text[:4096])
            formatted = root / "trained.dict"
            samples = []
            for n in range(112):
                sample = root / f"sample{n}"
                sample.write_bytes(text[n:n + 700] + rng.randbytes(75))
                samples.append(sample)
            tool([cli, "-q", "--train", "--maxdict=3072", "--dictID=9000", *samples, "-o", formatted])
            for dictionary in (raw, formatted):
                data = text[100:7300]
                ref = compress(data, 5, "-D", dictionary)
                self.assertEqual(native(decoder, ref, 1, 13, dictionary), data)
                frame = native(encoder, data, 5, 23, dictionary)
                self.assertEqual(unpack(frame, "-D", dictionary), data)
                self.assertEqual(unpack((root / "out.again").read_bytes(), "-D", dictionary), data)
                if dictionary == formatted:
                    for f in (ref, frame):
                        native(decoder, f, failure="ZstdError.dictionaryMismatch")
                        native(decoder, f, 1, 13, raw, failure="ZstdError.dictionaryMismatch")

            magic = empty[:4]
            for invalid, expected in (
                (b"abcd", error), (magic + b"\x18", error), (magic + b"\x00\x90", "ZstdError.windowTooLarge"),
                (magic + b"\x20\x01\x07\0\0", error), (magic + b"\x20\x01\x01\0\0", error),
                (magic + b"\x20\x01\x11\0\0ab", error), (magic + b"\x20\x04\x15\0\0\x03\0", error),
                (magic + b"\x80\0\xff\xff\xff\x7f\x01\0\0", error),
                (empty[:-1] + b"\0", error), (skip[:-1], short), (frame[:3], short),
            ):
                native(decoder, invalid, failure=expected)
                native(decoder, invalid, 1, 17, failure=expected)
            for level in (0, 20):
                native(encoder, payload, level, failure=error)
                native(encoder, payload, level, 7, failure=error)
            for step, expected in ((-1, "source error"), (-2, error), (-3, "source error")):
                native(decoder, empty, step, 1, failure=expected)

            # Every non-empty truncated prefix, then deterministic bit
            # changes. Padding changes can leave a valid frame unchanged.
            original = bytes(rng.randrange(32, 67) for _ in range(500))
            gold = compress(original, 5)
            bad = [gold[:i] for i in range(1, len(gold))]
            for _ in range(2000):
                i = rng.randrange(10, len(gold))
                bad.append(gold[:i] + bytes([gold[i] ^ (1 << rng.randrange(8))]) + gold[i + 1:])
            for i in range(0, len(bad), 64):
                group = bad[i:i + 64]
                source.write_text("\n".join(x.hex() for x in group))
                rows = tool([decoder, source, "batch"]).decode().splitlines()
                self.assertEqual(len(rows), len(group))
                for test, result in zip(group, rows):
                    if len(test) < len(gold):
                        self.assertEqual(result, short)
                    elif result.startswith("ok "):
                        self.assertEqual(bytes.fromhex(result[3:]), original)
                        self.assertEqual(unpack(test), original)
                    else:
                        self.assertIn(result, (short, error))
            # A one-GiB stream with a 128 KiB window. The client checks
            # every output byte without accumulating all the blocks.
            block = (131072 * 8 + 2).to_bytes(3, "little") + b"\0"
            source.write_bytes(magic + b"\0\x38" + block * 8191 + b"\x03" + block[1:])
            self.assertEqual(tool([decoder, source, "zeros"]), b"1073741824\n")

    def test_flate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            internal = "FlateError.internalError"
            self.assertEqual(self.run_fixture("flate", root),
                             ["sink failure", "sink failure", internal, internal, "fresh",
                              internal, internal, internal])
            src, dst, dictionary = root / "in", root / "out", root / "dict"

            def invoke(mode, data, step=65536, level=-1, preset=None):
                src.write_bytes(data)
                args = [root / "flate", mode, src, dst, str(step), str(level)]
                if preset is not None:
                    dictionary.write_bytes(preset)
                    args.append(dictionary)
                p = subprocess.run(args, capture_output=True, text=True, timeout=30)
                self.assertEqual((p.returncode, p.stderr), (0, ""), (mode, level, len(data), p.stderr))
                return p.stdout.splitlines()

            def encode(data, level, step=65536, preset=None, sync=False):
                lines = invoke("sync" if sync else "write", data, step, level, preset)
                result = dst.read_bytes()
                self.assertEqual(lines[-1], str(len(result)))
                decoder = zlib.decompressobj(-15, zdict=preset or b"")
                if sync:
                    self.assertEqual(result[:5], b"\0\0\0\xff\xff")
                    for row in lines[:-1]:
                        plain, pos = map(int, row.split())
                        self.assertEqual(result[pos - 4:pos], b"\0\0\xff\xff")
                        partial = zlib.decompressobj(-15)
                        self.assertEqual(partial.decompress(result[:pos]), data[:plain])
                        self.assertFalse(partial.eof)
                self.assertEqual(decoder.decompress(result) + decoder.flush(), data)
                self.assertTrue(decoder.eof)
                self.assertFalse(decoder.unused_data)
                return result

            def decode(data, stream, step=4096, preset=None):
                # Exact consumption matters to the wrapper reading the checksum.
                self.assertEqual(invoke("read", stream + b"trailer", step, preset=preset),
                                 [f"{len(data)} 7"])
                self.assertEqual(dst.read_bytes(), data)

            rng = random.Random(1951)
            for bad in (-3, 10):
                self.assertEqual(invoke("write", b"x", level=bad), [internal])
            self.assertEqual(encode(b"", -1), b"\x03\x00")
            for n in (1, 255, 256, 257, 65535, 65536, 65537):
                data = rng.randbytes(n)
                self.assertEqual(len(encode(data, 0)), n + 5 * ((n + 65534) // 65535))
            zeros = bytes(1 << 20)
            self.assertLessEqual(len(encode(zeros, 1)), 2048)
            self.assertGreater(len(encode(bytes(65536), -2)), 8000)
            noise = rng.randbytes(131072)
            self.assertLess(len(encode(noise, 6)), len(noise) * 1.001 + 12)
            text = (ROOT / "SPEC.md").read_bytes()
            sample = (text * (1 + (1 << 20) // len(text)))[:1 << 20]
            self.assertLessEqual(len(encode(sample, 6)), 1.1 * len(zlib.compress(sample, 1)))
            for level in range(-2, 10):
                data = bytes(range(256)) + b"a" * 258 + bytes(range(255, -1, -1))
                encoded = encode(data, level, 1)
                decode(data, encoded, 1)
            encode(b"repeat" * 1200, 5, step=997, sync=True)
            preset = rng.randbytes(40000)
            data = preset[-10000:] + b" world"
            compressed = encode(data, 9, preset=preset)
            self.assertLess(len(compressed), 256)
            decode(data, compressed, 7, preset)
            compressor = zlib.compressobj(6, wbits=-15, zdict=preset)
            decode(data, compressor.compress(data) + compressor.flush(), 19, preset)

            for level, strategy in [(0, 0), (1, zlib.Z_FIXED), (6, 0), (9, zlib.Z_HUFFMAN_ONLY)]:
                data = sample[:90000]
                compressor = zlib.compressobj(level, wbits=-15, strategy=strategy)
                stream = (compressor.compress(data[:11000]) + compressor.flush(zlib.Z_SYNC_FLUSH)
                          + compressor.compress(data[11000:]) + compressor.flush())
                decode(data, stream, 1023)
                self.assertEqual(invoke("read", stream[:-1]), ["FlateError.unexpectedEof"])

            def bits(*fields):
                word, n = 0, 0
                for value, count in fields:
                    word |= value << n
                    n += count
                return word.to_bytes((n + 7) // 8, "little")

            for bad in [
                b"\x07", b"\x01\x01\x00\xff\xff",                 # reserved block, invalid LEN
                bits((5, 3), (30, 5), (0, 5), (0, 4)),           # HLIT > 286
                bits((5, 3), (0, 5), (31, 5), (0, 4)),           # HDIST > 30
                bits((5, 3), (0, 14), (0, 12)),                  # empty code-length tree
                bits((5, 3), (0, 14), (0o1111, 12)),             # oversubscribed tree
                bits((5, 3), (0, 14), (0o0022, 12)),             # incomplete tree
                bits((5, 3), (0, 14), (0o0011, 12), (0, 1)),    # repeat with no predecessor
                bits((3, 3), (64, 7), (0, 5)),                   # match before beginning
                bits((3, 3), (99, 8)),                           # fixed literal 286
                bits((3, 3), (64, 7), (15, 5)),                  # distance code 30
            ]:
                with self.subTest(bad=bad.hex()):
                    self.assertEqual(invoke("read", bad), ["FlateError.corruptInput"])
            for short in [b"", b"\x01", b"\x01\x02\x00\xfd\xffx", b"\x03"]:
                self.assertEqual(invoke("read", short), ["FlateError.unexpectedEof"])

    def test_wrapped_compression(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self.run_fixture("wrapped", root), ["sink failed"] * 4)
            src, dst, dictionary = root / "in", root / "out", root / "dict"

            def invoke(mode, data, value=4096, preset=None):
                src.write_bytes(data)
                args = [root / "wrapped", mode, src, dst, str(value)]
                if preset is not None:
                    dictionary.write_bytes(preset)
                    args.append(dictionary)
                p = subprocess.run(args, capture_output=True, text=True, timeout=30)
                self.assertEqual((p.returncode, p.stderr), (0, ""), (mode, len(data), p.stderr))
                return p.stdout.splitlines()

            def check_read(mode, stream, data, preset=None, step=4096, first="  0 ", last=None):
                lines = invoke(mode, stream, step, preset)
                expected = [str(len(data))]
                if mode != "unzlib":
                    expected = [first, *expected, first if last is None else last]
                self.assertEqual(lines, expected)
                self.assertEqual(dst.read_bytes(), data)

            def encode(mode, data, level, preset=None):
                is_gzip = mode in ("gzip", "meta")
                lines = invoke(mode, data, level, preset)
                encoded = dst.read_bytes()
                wbits = 31 if is_gzip else 15
                for frame, expected in [(encoded, data), (bytes.fromhex(lines[-1]), b"fresh")]:
                    reader = zlib.decompressobj(wbits, zdict=preset or b"")
                    self.assertEqual(reader.decompress(frame) + reader.flush(), expected)
                    self.assertTrue(reader.eof)
                    self.assertEqual(reader.unused_data, b"")
                    if is_gzip:
                        self.assertEqual(gzip.decompress(frame), expected)
                        self.assertEqual(frame[8:10], bytes([{1: 4, 9: 2}.get(level, 0), 255]))
                        self.assertEqual(frame[-8:], struct.pack("<II", zlib.crc32(expected), len(expected)))
                    else:
                        flevel = 2 if level == -1 or level == 6 else 0 if level <= 1 else 1 if level <= 5 else 3
                        flg = ([0x20, 0x7D, 0xBB, 0xF9] if preset else [1, 0x5E, 0x9C, 0xDA])[flevel]
                        self.assertEqual(frame[:2], bytes([0x78, flg]))
                        if preset:
                            self.assertEqual(frame[2:6], struct.pack(">I", zlib.adler32(preset)))
                        self.assertEqual(frame[-4:], struct.pack(">I", zlib.adler32(expected)))
                if mode in ("zsync", "meta"):
                    reader = zlib.decompressobj(wbits, zdict=preset or b"")
                    self.assertEqual(reader.decompress(encoded[:int(lines[0])]), data[:len(data) // 2])
                    self.assertFalse(reader.eof)
                return encoded

            rng = random.Random(1950)
            for mode, limits in [("gzip", (-2, 10)), ("zlib", (-3, 10))]:
                for level in limits:
                    self.assertEqual(invoke(mode, b"data", level), [mode.capitalize() + "Error.corruptData"])
            for mode in ("nul", "rune", "long"):
                self.assertEqual(invoke(mode, b"abc", 1), ["GzipError.corruptData"])
            self.assertEqual(encode("zlib", b"", -1), bytes.fromhex("789c030000000001"))
            for level in range(-2, 10):
                data = rng.randbytes(107) + b"ab" * 258
                encode("zlib", data, level)
                if level != -2:
                    encode("gzip", data, level)
            for level, data in [(0, rng.randbytes(65537)), (1, b"x"), (6, b""), (9, b"abcd" * 32768)]:
                step = 1 if level != 0 else 239
                check_read("gunzip", gzip.compress(data, compresslevel=level, mtime=0), data, step=step)
                check_read("unzlib", zlib.compress(data, level), data, step=step)
            text = b"dictionary example " * 5400
            preset = rng.randbytes(40000) + text[:750]
            coder = zlib.compressobj(6, zdict=preset)
            stream = coder.compress(text) + coder.flush()
            check_read("unzlib", stream, text, preset, 1)
            for wrong in (None, b"wrong"):
                self.assertEqual(invoke("unzlib", stream, 1, wrong), ["ZlibError.dictionaryMismatch"])
            check_read("unzlib", zlib.compress(text), text, b"ignored")
            check_read("unzlib", encode("zsync", text, 6, preset), text, preset)

            meta = "café résumé 3456789012 010200ff"
            frame = encode("meta", text, 9)
            header = (bytes.fromhex("1f8b081c") + struct.pack("<I", 3456789012)
                      + b"\x02\xff\x04\x00\x01\x02\0\xffcaf\xe9\0r\xe9sum\xe9\0")
            self.assertTrue(frame.startswith(header))
            check_read("gunzip", frame, text, first=meta)
            if shutil.which("gunzip"):
                p = subprocess.run(["gunzip", "-c"], input=frame, capture_output=True, timeout=10)
                self.assertEqual((p.returncode, p.stdout), (0, text))
            header = header[:3] + b"\x1e" + header[4:]
            body = frame[len(header):]
            header += struct.pack("<H", zlib.crc32(header) & 0xffff)
            check_read("gunzip", header + body, text, step=1, first=meta)
            bad_header = header[:-1] + bytes([header[-1] ^ 1])
            self.assertEqual(invoke("gunzip", bad_header + body), ["GzipError.invalidHeader"])
            first = gzip.compress(b"first", mtime=0)
            stream = first + gzip.compress(b"", mtime=0) + frame
            check_read("gunzip", stream, b"first")
            check_read("multi", stream, b"first" + text, last=meta)
            check_read("multi", frame + first, text + b"first", first=meta, last="  0 ")
            self.assertEqual(invoke("multi", first + b"x")[-1], "GzipError.invalidHeader")
            for pos in [0, 2, 3]:
                bad = bytearray(first)
                bad[pos] ^= 0x80
                self.assertEqual(invoke("gunzip", bad), ["GzipError.invalidHeader"])
            for pos in [-8, -4]:
                bad = bytearray(first)
                bad[pos] ^= 0x33
                self.assertEqual(invoke("gunzip", bad)[-1], "GzipError.invalidChecksum")
            self.assertEqual(invoke("gunzip", first[:10] + b"\x07")[-1], "GzipError.corruptData")
            full = gzip.compress(rng.randbytes(80), mtime=0)
            for i in range(len(full)):
                with self.subTest(truncated=i):
                    self.assertEqual(invoke("gunzip", full[:i])[-1], "GzipError.unexpectedEof")
            for bad in [b"\x77\x09", b"\x88\x1c", b"\x78\x9d"]:
                self.assertEqual(invoke("unzlib", bad), ["ZlibError.invalidHeader"])
            complete = zlib.compress(b"text")
            for i in range(len(complete)):
                self.assertEqual(invoke("unzlib", complete[:i]), ["ZlibError.unexpectedEof"])
            self.assertEqual(invoke("unzlib", complete[:-1] + bytes([complete[-1] ^ 1])),
                             ["ZlibError.invalidChecksum"])
            self.assertEqual(invoke("unzlib", b"\x78\x9c\x07"), ["ZlibError.corruptData"])

    def test_tar(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = "TarError.invalidHeader"
            eof = "IoError.unexpectedEof"
            self.assertEqual(self.run_fixture("tar", root), [
                "TarError.nameToolong", "TarError.nameToolong", bad, bad, bad,
                "TarError.writeTooLong", bad, "2048 ab 0", "disk full", "disk full",
            ])
            archive = root / "entries.tar"

            def run(mode="read", data=None):
                if data is not None:
                    archive.write_bytes(data)
                p = subprocess.run([root / "tar", mode, archive], capture_output=True, timeout=20, text=True)
                self.assertEqual((p.returncode, p.stderr), (0, ""), p.stderr)
                return p.stdout.splitlines()

            def compare():
                expected, skipped = [], []
                with tarfile.open(archive) as tf:
                    for info in tf:
                        name = info.name + ("/" if info.isdir() else "")
                        data = tf.extractfile(info).read() if info.isreg() else b""
                        value = Decimal(str(info.pax_headers.get("mtime", info.mtime)))
                        seconds = math.floor(value)
                        nanos = int((value - seconds) * 1000000000)
                        expected.append("|".join(map(str, [
                            name, info.linkname, info.type.decode(), info.size, info.mode, info.uid, info.gid,
                            info.uname, info.gname, seconds, nanos, info.devmajor, info.devminor,
                            f"{zlib.crc32(data):x}",
                        ])))
                        skipped.append(f"{name} {min(1, len(data))}")
                self.assertEqual(run(), expected + ["end"])
                self.assertEqual(run("skip"), skipped + ["end"])

            self.assertEqual(run("write"), [])
            raw = archive.read_bytes()
            self.assertEqual(len(raw) % 512, 0)
            self.assertEqual(raw[-1024:], bytes(1024))
            compare()
            with tarfile.open(archive) as tf:
                info = tf.getmember("sample")
                self.assertEqual(info.tobuf(tarfile.USTAR_FORMAT), raw[:512])
                self.assertEqual(tf.extractfile(info).read(), b"a" * 512 + b"Z")
                self.assertEqual(tf.extractfile("x" * 120 + "/part").read(), b"")
                self.assertTrue(tf.getmember("dir").isdir())
                name = "dir/é" + "p" * 300
                info = tf.getmember(name)
                self.assertEqual((info.uid, info.gid, info.mtime), (2500000, 9000000, -0.25))
                self.assertEqual((info.uname, info.gname), ("owner" * 9, "group" * 9))
                self.assertEqual(tf.extractfile(info).read(), b"X")
                self.assertEqual(tf.getmember("link").linkname, name)
                self.assertEqual(tf.getmember("link").pax_headers["mtime"], "2026.123456789")
            if shutil.which("tar"):
                p = subprocess.run(["tar", "-tf", archive], capture_output=True, timeout=15)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn(b"sample\n", p.stdout)

            for fmt in [tarfile.USTAR_FORMAT, tarfile.GNU_FORMAT, tarfile.PAX_FORMAT]:
                kwargs = {"pax_headers": {"gname": "group", "comment": "ignore"}} if fmt == tarfile.PAX_FORMAT else {}
                long_name = "x" * 120 + "/entry" if fmt == tarfile.USTAR_FORMAT else "é" * 185 + "/entry"
                with tarfile.open(archive, "w", format=fmt, **kwargs) as tf:
                    for i, size in enumerate([0, 1, 511, 512, 513, 100000]):
                        info = tarfile.TarInfo(f"file{i}" if i else long_name)
                        info.size = size
                        info.mtime = 123456 if not fmt else -123.25
                        info.mode = 0o660
                        info.uid = 50 if not fmt else 1 << 30
                        info.gid = 23
                        info.uname = "owner"
                        if fmt == tarfile.PAX_FORMAT and i == 1:
                            info.pax_headers = {"mtime": "1709251199.123456789", "uid": "99"}
                        tf.addfile(info, io.BytesIO(random.Random(i).randbytes(size)))
                    for kind in (tarfile.DIRTYPE, tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE,
                                 tarfile.CHRTYPE, tarfile.BLKTYPE):
                        info = tarfile.TarInfo(f"kind{kind.decode()}")
                        info.type = kind
                        if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                            info.linkname = "file1" if not fmt else long_name
                        if kind in (tarfile.CHRTYPE, tarfile.BLKTYPE):
                            info.devmajor, info.devminor = 10, 20
                        tf.addfile(info)
                compare()

            def checked(block):
                buf = bytearray(block)
                buf[148:156] = b" " * 8
                buf[148:156] = f"{sum(buf):06o}\0 ".encode()
                return bytes(buf)

            base = tarfile.TarInfo("entry")
            base.size = 1
            block = base.tobuf(tarfile.USTAR_FORMAT)
            for cut in (1, 113, 511, 512, 513, 514, 1023, 1025, 1501, 1537, 2047):
                self.assertEqual(run(data=(block + bytes(1536))[:cut])[-1], eof)
            self.assertEqual(run(data=b""), ["end"])
            self.assertEqual(run(data=bytes(512)), ["end"])
            self.assertEqual(run(data=bytes(512) + block), [bad])
            self.assertEqual(run(data=b"A" + block[1:]), [bad])
            self.assertEqual(run(data=checked(block[:124] + b"9" + block[125:])), [bad])
            self.assertEqual(run(data=checked(block[:156] + b"S" + block[157:])), ["TarError.unsupportedFormat"])
            base.size = 1 << 40
            base.uid = 1 << 30
            base.mtime = -9
            self.assertEqual(run("first", base.tobuf(tarfile.GNU_FORMAT)), [f"entry {1 << 40} {1 << 30} 0 -9"])
            base.type = tarfile.XHDTYPE
            for malformed in (b"0 x=y\n", b"500 path=no\n", b"8 x=a\n", b"6 x=y!", b"6 x?y\n", b"6 x=\xff\n"):
                base.size = len(malformed)
                data = base.tobuf(tarfile.GNU_FORMAT) + malformed.ljust(512, b"\0") + block + bytes(512)
                self.assertEqual(run(data=data), [bad])
            base.size = (1 << 20) + 1
            self.assertEqual(run(data=base.tobuf(tarfile.GNU_FORMAT)), [bad])

    def test_ip(self):
        import ipaddress

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = "NetError.invalidAddress"
            self.assertEqual(self.run_fixture("ip", root), [
                "0.0.0.0 127.0.0.1 255.255.255.255 :: ::1",
                "[2001:db8::ffff%eth0]:80 :0 <nil>", "?000fff false 127.0.0.1/ff00ff00 0",
                "127.0.0.0 127.0.0.0 <nil>", "127.0.0.1:80", "[::1]:80", ":0",
                "[fe80::1%eth0]:65535", *([bad] * 7),
            ])
            cases = {}
            for addr, expected, flags in [
                ("::ffff:7f00:1", "127.0.0.1", "101000000"),
                ("127.0.0.1", "127.0.0.1", "101000000"),
                ("::1", "::1", "011000000"),
                ("0.0.0.0", "0.0.0.0", "100010000"),
                ("::", "::", "010010000"),
                ("255.255.255.255", "255.255.255.255", "100000000"),
                ("::ffff:10.2.3.4", "10.2.3.4", "100100001"),
                ("172.31.2.3", "172.31.2.3", "100100001"),
                ("172.32.2.3", "172.32.2.3", "100000001"),
                ("FC00::", "fc00::", "010100001"),
                ("feBF::1", "febf::1", "010000100"),
                ("169.254.1.1", "169.254.1.1", "100000100"),
                ("224.0.0.1", "224.0.0.1", "100001010"),
                ("ff12::1", "ff12::1", "010001010"),
                ("1:0:0:2:0:0:0:3", "1:0:0:2::3", "010000001"),
                ("1:0:0:2:0:0:3:0", "1::2:0:0:3:0", "010000001"),
                ("64:ff9b::192.0.2.33", "64:ff9b::c000:221", "010000001"),
            ]:
                cases[addr] = " ".join([expected] + ["true" if c == "1" else "false" for c in flags])
            loopback = ipaddress.ip_address("127.0.0.1")
            for addr in ["192.0.2.19", "2001:db8:1234::89"]:
                bits = len(ipaddress.ip_address(addr).packed) * 8
                for ones in range(bits + 1):
                    key = f"{addr}/{ones}"
                    block = ipaddress.ip_network(key, strict=False)
                    cases[key] = (f"{block} {block.netmask.packed.hex()} {ones} {bits} true true "
                                  f"{str(loopback in block).lower()}")
            cases["::ffff:1.2.3.4/120"] = "1.2.3.0/24 " + "ff" * 15 + "00 120 128 true true false"
            for invalid in ["", "1.2", "1.2.3.4.", "1.02.3.4", "1.2.3.256", "1.2.3.-1", " 1.2.3.4",
                            ":", ":::", "1::2::3", "1:2:3:4:5:6:7::8", "1:2:3:4:5:6:7:8:9", "12345::",
                            "ffff:1.2.3.4", "::01.2.3.4", "fe80::1%eth0", "[::1]", "/24", "2001::/129",
                            "10.0.0.0/33", "10.0.0.0/-1", "10.0.0.0/024", "10.0.0.0/", "1::/1/2"]:
                cases[invalid] = bad
            (root / "input").write_text("\n".join(cases))
            proc = subprocess.run([root / "ip", root / "input"], capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.splitlines(), list(cases.values()))

    def test_sockets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self.run_fixture("sockets", root, "tcp4"), ["tcp4 ok"])

            def test_mode(mode, *args):
                proc = subprocess.run([root / "sockets", mode, *args], capture_output=True, text=True, timeout=30)
                self.assertEqual((proc.returncode, proc.stderr, proc.stdout), (0, "", mode + " ok\n"))

            test_mode("udp4")
            if socket.has_ipv6:
                try:
                    with socket.socket(socket.AF_INET6) as probe:
                        probe.bind(("::1", 0))
                except OSError:
                    pass
                else:
                    test_mode("tcp6")
                    test_mode("udp6")
            if os.name == "posix":
                # Short paths also fit Darwin's 104-byte sockaddr_un.sun_path.
                with tempfile.TemporaryDirectory(dir="/tmp") as short:
                    path = Path(short) / "server.sock"
                    test_mode("unix", path)
                    self.assertTrue(path.is_socket())

    @unittest.skipUnless(os.name == "posix", "POSIX resolver configuration")
    def test_net_dns(self):
        import runpy

        # Use the installed SDK unmodified and route only this process to the test server.
        server = runpy.run_path(str(FIXTURES / "dns_server.py"))["server"]
        with tempfile.TemporaryDirectory() as tmp, server() as (port, requests):
            root = Path(tmp)
            (root / "server.conf").write_text(
                f"nameserver 127.0.0.1:{port}\nsearch example\noptions timeout:1 attempts:1 ndots:1\n")
            (root / "server.hosts").write_text("127.0.0.1 localhost\n192.0.2.12 fixture.local other.local\n")
            binary = self.build_stdlib_client("net_dns", root)

            def check(args, expected):
                command = [binary, root / "server.conf", root / "server.hosts", *args]
                result = subprocess.run(command, capture_output=True, text=True, timeout=30,
                                        env=dict(os.environ, PATH=""))
                self.assertEqual((result.returncode, result.stderr), (0, ""), (result.stdout, result.stderr))
                self.assertEqual(result.stdout.splitlines(), expected)

            invalid = "NetError.invalidAddress"
            check([], [
                "127.0.0.1:80 [fe80::1%eth0]:443 :53", "::ffff:127.0.0.1 127.0.0.1",
                "fixture.local 192.0.2.12", "dual.example 192.0.2.1", "dual.example 2001:db8::1",
                "short 192.0.2.1", "alias.example 192.0.2.1", "alias.example 2001:db8::1",
                "fixture.local other.local", "v4.example v6.example", "dual.example. dual.example.",
                "mail1.dual.example. 10", "mail2.dual.example. 20", "abcdef", "xyz", "ns.dual.example.",
                "_chat._tcp.dual.example.", "server1.example. 8081 10 1", "server2.example. 8082 20 2",
                "ok", "ok", *([invalid] * 5), "NetError.dnsNotFound", invalid, "0", "65535", "80", "22",
                "25", "143", "389", "995", "993", *([invalid] * 4),
            ])
            self.assertIn(("stream.example", 16, False), requests)
            self.assertIn(("stream.example", 16, True), requests)
            self.assertNotIn(("short", 28, False), requests)
            self.assertFalse(any(name == "fixture.local" for name, _, _ in requests))
            bad = ["pointer", "short-label", "short-data", "short-txt", "bad-question", "bad-qr"]
            check([name + ".example." for name in ["nodata", "fail", *bad, "timeout"]],
                  ["NetError.dnsNotFound", "NetError.hostUnreachable", *([invalid] * len(bad)), "NetError.timeout"])
            # Every truncation with an intact transaction ID must be rejected.
            check([f"cut-{i:02d}.example." for i in range(2, 52)], [invalid] * 50)
            before = len(requests)
            (root / "server.conf").write_text("# No usable nameserver\n")
            check(["dual.example."], [invalid])
            self.assertEqual(len(requests), before)

    def test_url(self):
        from urllib.parse import quote, quote_plus, urljoin, urlsplit

        # All normal and abnormal references in RFC 3986 section 5.4.
        references = {
            "g:h": "g:h", "g": "/b/c/g", "./g": "/b/c/g", "g/": "/b/c/g/", "/g": "/g",
            "//g": "http://g", "?y": "/b/c/d;p?y", "g?y": "/b/c/g?y", "#s": "/b/c/d;p?q#s",
            "g#s": "/b/c/g#s", "g?y#s": "/b/c/g?y#s", ";x": "/b/c/;x", "g;x": "/b/c/g;x",
            "g;x?y#s": "/b/c/g;x?y#s", "": "/b/c/d;p?q", ".": "/b/c/", "./": "/b/c/",
            "..": "/b/", "../": "/b/", "../g": "/b/g", "../..": "/", "../../": "/", "../../g": "/g",
            "../../../g": "/g", "../../../../g": "/g", "/./g": "/g", "/../g": "/g",
            "g.": "/b/c/g.", ".g": "/b/c/.g", "g..": "/b/c/g..", "..g": "/b/c/..g",
            "./../g": "/b/g", "./g/.": "/b/c/g/", "g/./h": "/b/c/g/h", "g/../h": "/b/c/h",
            "g;x=1/./y": "/b/c/g;x=1/y", "g;x=1/../y": "/b/c/y", "g?y/./x": "/b/c/g?y/./x",
            "g?y/../x": "/b/c/g?y/../x", "g#s/./x": "/b/c/g#s/./x", "g#s/../x": "/b/c/g#s/../x",
            "http:g": "http:g",
        }
        expected = ["http://a" + path if path.startswith("/") else path for path in references.values()]
        base = "http://a/b/c/d;p?q"
        extra = [f"{prefix}p{i}/../file?i={i}#part" for i in range(50)
                 for prefix in ["", "../", "/a/", "//[2001:db8::1]:88/"]]
        special = ["http://u:p%40ss@[fe80::1%25eth0]:81/a%2fb?q#x", "/a b/é", "/one/..//two"]
        bad = ["http://a b/", "http://[::1", "http://[::42]x", "http://h:port/", "http://h%zz/",
               "http://h%0d/", "http://h\x01/", "http://u%xx@h/", "http://[::1%zone]", "1a:b", "/%fg"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "urls"
            src.write_text("\n".join([*references, *extra, *special, *bad]))
            output = self.run_fixture("url_resolve", root, src)
            self.assertEqual([line.rsplit("|", 1)[-1] for line in output[:len(references)]], expected)
            for i, ref in enumerate(extra, len(references)):
                parts = output[i].split("|")
                self.assertEqual(parts[2], urlsplit(ref).hostname or "")
                # Python preserves dot segments on an authority change.
                # RFC 3986 requires removal for both kinds of reference.
                expected_url = urljoin(base, ref)
                if ref.startswith("//"):
                    expected_url = f"http://[2001:db8::1]:88/file?i={(i - len(references)) // 4}#part"
                self.assertEqual(parts[-1], expected_url)
            self.assertEqual(output[-len(bad):], ["invalid"] * len(bad))
            self.assertEqual(output[-len(bad)-3:-len(bad)], [
                special[0] + "|/a%2fb?q|fe80::1%eth0|/a/b|/a%2fb|x|" + special[0],
                "/a%20b/%C3%A9|/a%20b/%C3%A9||/a b/é|/a b/é||http://a/a%20b/%C3%A9",
                "/one/..//two|/one/..//two||/one/..//two|||http://a//two",
            ])
            text = [chr(i) + " é" for i in range(32, 127)]
            src.write_text("\n".join(text))
            proc = subprocess.run([root / "url_resolve", src, "escape"], capture_output=True,
                                  text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.splitlines(),
                             [quote_plus(s) + "|" + quote(s, safe="$&+:=@")
                              for s in text] + [
                                  "a+space=a%2Bb&b=x%2By&empty=&z=1&z=2&z=3 a+b",
                                  "x=first&x=second", "true", "a/b p@ss 81 /foo/bar /foo%2Fbar",
                                  "http://a%2Fb:p%40ss@[::1]:81/a%20b",
                              ])

    def test_calendar(self):
        import datetime
        from time import localtime
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self.run_fixture("calendar", root)
            if hasattr(localtime(), "tm_gmtoff"):
                self.assertEqual(int(result[0]), localtime().tm_gmtoff)
            self.assertEqual(result[1:], [
                "2000-02-29 00:00:00", "2024-02-29 00:00:00",
                *(["TimeError.invalidFormat"] * 10),
                "Sun, 06 Nov 1994 08:49:37 GMT true true 784111777",
                "2024-12-31T23:59:59.999999999Z",
                "1970-01-01 13:59:01 1970-01-01T16:29:01.120000000Z",
                "true true Z",
            ])
            if os.name == "posix":
                for tz, offset in (("UTC0", 0), ("ABC7", -25200), ("DEF-5:45", 20700)):
                    output = subprocess.check_output([root / "calendar"],
                                                     env=dict(os.environ, TZ=tz), timeout=15)
                    self.assertEqual(int(output.splitlines()[0]), offset)
            rng = random.Random(0xCA1)
            billion = 10**9
            cases = [(-62135596800, 0, 0, 13), (253402300799, billion - 1, 0, 99),
                     (-1, 500000000, 0, billion), (0, -1, -3600, 0),
                     (0, billion * 2, 0, -1)]
            for i in range(2048):
                d = (1, 77, 5 * billion, 86400 * billion, 2**63 - 1,
                     rng.randrange(1, 2**63), rng.randrange(1, 10**13))[i % 7]
                cases.append((rng.randrange(-62135424000, 253402128000),
                              rng.randrange(-2 * billion, 2 * billion),
                              rng.randrange(-1439, 1440) * 60, d))
            path = root / "dates"
            path.write_text("".join("%d %d %d %d\n" % c for c in cases))
            lines = subprocess.check_output([root / "calendar", path], timeout=60,
                                            text=True).splitlines()
            self.assertEqual(len(lines), len(cases))
            for (s, ns, offset, d), actual in zip(cases, lines):
                t = s * billion + ns
                secs, nanos = divmod(t, billion)
                wall = datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=secs + offset)
                hours, minutes = divmod(abs(offset) // 60, 60)
                suffix = ("-" if offset < 0 else "+") + f"{hours:02}:{minutes:02}" if offset else "Z"
                text = f"{wall.isoformat()}.{nanos:09}{suffix}"
                trunc = t - t % d if d > 0 else t
                rounded = trunc + d if d > 0 and (t - trunc) * 2 >= d else trunc
                expected = (text, wall.isoweekday() % 7, secs, *divmod(trunc, billion),
                            *divmod(rounded, billion))
                self.assertEqual(actual, " ".join(map(str, expected)), (s, ns, offset, d))

    def test_mime(self):
        import mimetypes
        with tempfile.TemporaryDirectory() as tmp:
            got = self.run_fixture("mime", Path(tmp))
        types = mimetypes.MimeTypes()
        types.add_type("text/x-run", ".runx")
        types.add_type("text/x-run", ".runz")
        self.assertEqual(got, [
            "text/html .jpg", types.guess_type("file.RUNX")[0] + " .runx",
            ",".join(sorted(types.guess_all_extensions("text/x-run"))),
            "application/x-run; charset=UTF-8 .runx .runz", ".jpeg .jpg,.runx",
            r'text/plain; a="x;y\"z"; b=""; charset=utf-8',
            "MimeError.invalidMediaType", *(["MimeError.invalidParameter"] * 5),
            "0 16",
        ])

    def build_stdlib_client(self, name, root):
        binary = root / name
        result = subprocess.run([RUN.resolve(), "build", "-o", binary, FIXTURES / (name + ".run")],
                                env=dict(os.environ, PATH=""), capture_output=True, timeout=240)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        return binary

    def protocol_peer(self, name, *apps, timeout=180):
        python = os.environ.get("RUN_PROTOCOL_PYTHON", sys.executable)
        result = subprocess.run([python, FIXTURES / (name + ".py"), *apps, "-v"],
                                text=True, capture_output=True, timeout=timeout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("\nOK\n", result.stderr)
        self.assertNotIn("skipped", result.stderr)

    def test_grpc_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            got = self.run_fixture("grpc_status", Path(tmp))
        codes = ("OK Canceled Unknown InvalidArgument DeadlineExceeded NotFound "
                 "AlreadyExists PermissionDenied ResourceExhausted FailedPrecondition "
                 "Aborted OutOfRange Unimplemented Internal Unavailable DataLoss Unauthenticated")
        self.assertEqual(got, [
            "0 0", *(f"{i} rpc error: code = {name} desc = table" for i, name in enumerate(codes.split())),
            "2 2", "3 input 3 = x", "3 input 3 = x", "a,example-bin,x-id one,two one 3",
            "0 1 reset 0", "metadata validated",
        ])

    def test_grpc(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self.build_stdlib_client("grpc_client", Path(tmp))
            server = self.build_stdlib_client("grpc_server", Path(tmp))
            self.protocol_peer("grpc_peer", client, server)
            self.protocol_peer("grpc_wire", client, server)

    def test_hpack(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self.build_stdlib_client("hpack", Path(tmp))
            self.protocol_peer("hpack_peer", app)

    def test_http2_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self.build_stdlib_client("http2_engine", Path(tmp))
            self.protocol_peer("http2_engine_peer", app)

    def test_http2(self):
        from xml.etree import ElementTree
        from stdlib.tls_interop import server_process

        with tempfile.TemporaryDirectory() as tmp:
            app = self.build_stdlib_client("http2", Path(tmp))
            self.protocol_peer("http2_peer", app)
            tool = os.environ.get("RUN_H2SPEC") or shutil.which("h2spec")
            self.assertTrue(tool, "Set RUN_H2SPEC as described in docs/stdlib/GOAL.md")
            report = Path(tmp) / "h2spec.xml"
            with server_process([app, "config", "127.0.0.1:0"]) as (server, (host, port)):
                result = subprocess.run([tool, "-h", host, "-p", str(port), "-S", "-o", "2", "-j", report],
                                        text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90)
                self.assertIsNone(server.poll(), result.stdout)
                self.assertEqual(result.returncode, 0, result.stdout)
            root = ElementTree.parse(report)
            cases = root.findall(".//testcase")
            self.assertEqual(len(cases), 146)
            self.assertEqual(len({(c.attrib["package"], c.attrib["classname"]) for c in cases}), 146)
            for field in ("failures", "errors", "skipped"):
                self.assertTrue(all(s.attrib[field] == "0" for s in root.findall(".//testsuite")), result.stdout)
            self.assertFalse(any(len(c) for c in cases), result.stdout)
            print("HTTP/2 strict conformance passed 146/146", flush=True)

    def test_http_middleware(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self.build_stdlib_client("http_middleware", Path(tmp))
            run = subprocess.run([app], text=True, capture_output=True, timeout=25)
            self.assertEqual(run.returncode, 0, run.stderr)
            lines = run.stdout.splitlines()
            self.assertEqual([line for line in lines if "|" in line], [
                "yes|https://allowed.test|true||||X-Handled|", "yes|||||||",
                "|https://allowed.test|true|GET, HEAD, POST|Content-Type, X-Key|42||",
                "|||||||", "|||||||", "|||||||",
                "|https://allowed.test|true|GET, HEAD, POST|Accept, X-Meta|42||",
                "yes|*|||||X-Handled|",
            ])
            self.assertEqual(sorted(line for line in lines if line.startswith("http_requests_total{")), [
                'http_requests_total{method="GET",path="/user/{id}",status="201"} 2',
                'http_requests_total{method="OPTIONS",path="/user/{id}",status="204"} 4',
            ])
            for value in [r'labels{path="a\n\"b\\c"} 2', "http_requests_in_flight 0",
                          "http_request_duration_seconds_count 6", "http_response_size_bytes_count 6",
                          "http_response_size_bytes_sum 6"]:
                self.assertEqual(lines.count(value), 1, run.stdout)
            events = run.stderr.splitlines()
            self.assertEqual(len(events), 6, events)
            for idx, name in enumerate("abcdef"):
                method, status, count = ("GET", 201, 3) if idx < 2 else ("OPTIONS", 204, 0)
                self.assertRegex(events[idx], rf"^INFO http method={method} path=/user/{name} "
                                 rf"status={status} bytes={count} duration_ms=\d+ remote=127\.0\.0\.1:8888$")

    def test_http_server(self):
        from stdlib.tls_interop import peer_python
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = self.build_stdlib_client("http_server", root)
            result = subprocess.run([peer_python(), "-m", "stdlib.http_server_peer", app, "-v"],
                                    cwd=FIXTURES.parent, capture_output=True, timeout=180, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("Ran 7 tests", result.stderr)
            self.assertNotIn("skipped", result.stderr)

    def test_http_router(self):
        import urllib.parse
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = self.build_stdlib_client("http_router", root)
            chain = "outer,inner,/inner,/outer"
            allow = "DELETE, GET, HEAD, OPTIONS, PATCH, POST, PUT"
            expected = [line + "|" + chain for line in (
                "static||||", "parameter|a/b|||", "rest||a/b c||", "backtrack|fixed|||")]
            expected += ["grouped|123||||outer,inner,group,/group,/inner,/outer",
                         "custom|||||outer,inner,custom,/custom,/inner,/outer"]
            expected += [line + "|" + chain for line in (
                "mounted|||/|", "mounted||abc|/abc?q=yes|", "stripped||a+b|/a+b|",
                "missing||||", "all||||", "||||", "parameter|123|||", "put|123|||", "post|123|||",
                "patch|123|||", "delete|123|||", "||||" + allow, "unsupported||||" + allow,
                "head||||", "options||||", "trace||||")]
            self.assertEqual(subprocess.check_output([app], timeout=30, text=True).splitlines(), expected)
            for pattern, message in [("/v/{id}", "duplicate route"), ("v", "must start with /"),
                                     ("/v/{name}", "conflicting wildcard"), ("/v/{}", "empty wildcard"),
                                     ("/r/{id}/{id}", "duplicate parameter"),
                                     ("/r/{name...}/tail", "catch-all must be last")]:
                run = subprocess.run([app, pattern], timeout=10, capture_output=True, text=True)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn(message, run.stderr)

            # Compare with a flat list of full matches ranked lexicographically
            # by literal, single wildcard and catch-all segment specificity.
            rng = random.Random(9277)
            paths = []
            patterns = []
            for n in range(250):
                prefix = f"/p{rng.randrange(1 << 48):x}"
                leaf = f"l{rng.randrange(1 << 16):x}"
                patterns.extend([prefix + suffix for suffix in
                                 ("/{rest...}", "/{id}", "/{id}/end", "/" + leaf)])
                paths.extend([prefix + suffix for suffix in
                              ("/" + leaf, "/a%2fb", "/a%20b/end", "/a/b/c", "/", "/x+y", "/%2B")])
            rng.shuffle(patterns)
            rng.shuffle(paths)
            lines = [f"+ {pattern} route{i}" for i, pattern in enumerate(patterns)]
            routes = [(pat.split("/")[1:], f"route{i}") for i, pat in enumerate(patterns)]

            def match(parts, route):
                scores, captures = [], {}
                for i, segment in enumerate(route):
                    if i >= len(parts):
                        return
                    if segment == "{rest...}":
                        scores.append(0)
                        captures["rest"] = urllib.parse.unquote("/".join(parts[i:]))
                        break
                    if segment == "{id}" and parts[i]:
                        scores.append(1)
                        captures["id"] = urllib.parse.unquote(parts[i])
                    elif segment == parts[i]:
                        scores.append(2)
                    else:
                        return
                else:
                    if len(route) != len(parts):
                        return
                return scores, captures

            expected = []
            for path in paths:
                parts = path.split("/")[1:]
                candidates = [(candidate[0], name, candidate[1]) for route, name in routes
                              if (candidate := match(parts, route)) is not None]
                _, name, params = max(candidates)
                expected.append("|".join((name, params.get("id", ""), params.get("rest", ""), "", "", "")))
                lines.append("? " + path)
            data = root / "routes"
            data.write_text("\n".join(lines))
            actual = subprocess.run([app, "matrix", data], text=True, timeout=90, capture_output=True)
            self.assertEqual(actual.returncode, 0, actual.stderr)
            self.assertEqual(actual.stdout.splitlines(), expected)

    def test_http_wire(self):
        from stdlib.http_peers import wire_cases
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "package"
            source.mkdir()
            for path in (ROOT / "src/library/net/http").glob("*.run"):
                if not path.name.endswith("_test.run"):
                    shutil.copy(path, source)
            shutil.copy(FIXTURES / "http_wire.run", source / "main.run")
            app = root / "wire"
            build = subprocess.run([RUN.resolve(), "build", "-o", app, source],
                                   env=dict(os.environ, PATH=""), capture_output=True, timeout=240)
            self.assertEqual(build.returncode, 0, build.stderr.decode())
            cases = list(wire_cases())
            data = root / "input"
            data.write_text("".join(f"{mode} {step} x{message.hex()}\n" for mode, step, message, _ in cases))
            result = subprocess.run([app, data], text=True, capture_output=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            lines = result.stdout.splitlines()
            self.assertEqual(len(lines), len(cases))
            for actual, (mode, step, message, expected) in zip(lines, cases):
                self.assertEqual(actual, expected, (mode, step, message[:96]))

    def test_http_client(self):
        from stdlib.tls_interop import peer_python
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = self.build_stdlib_client("http_client", root)
            result = subprocess.run([peer_python(), "-m", "stdlib.http_peers", app],
                                    cwd=FIXTURES.parent, capture_output=True, timeout=150, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("Ran 1 test", result.stderr)
            self.assertNotIn("skipped", result.stderr)

    def test_http_transport(self):
        from stdlib.http_peers import check_transport
        with tempfile.TemporaryDirectory() as tmp:
            check_transport(self, self.build_stdlib_client("http_transport", Path(tmp)))

    def test_http_headers(self):
        expired = "a=; Expires=Sun, 06 Nov 1994 08:49:37 GMT; Max-Age=0; SameSite=None"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self.run_fixture("http_headers", root), [
                "GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "CONNECT",
                *(["HttpError.protocolError"] * 3),
                "first true test false", "A-B-C,Cookie,X-Test first,second",
                "A-B-C: x  y", "X-Test: first", "X-Test: second", "X-Test: third", "HttpError.writeFailed",
                'abc="h, i"; Path=/; Domain=example.test; Expires=Sun, 06 Nov 1994 08:49:37 GMT; '
                'Max-Age=120; HttpOnly; Secure; SameSite=Strict',
                expired, expired, '1 4 a=1; bad name=b; a=2; b=3; abc="h, i"', '2 h, i',
            ])
            statuses = subprocess.check_output([root / "http_headers", "codes"], text=True, timeout=15)
            # Wire phrases from Go net/http.StatusText for every code in 0..600.
            self.assertEqual(statuses, (FIXTURES / "http_status.txt").read_text())

    def test_http_forms(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            auth = base64.b64encode(b"user:p:a:ss").decode()
            self.assertEqual(self.run_fixture("http_forms", root), [
                "example.com:8000 HTTP/1.1 true 11",
                f"reader https://example.org Basic {auth} user p:a:ss true",
                "false", "false", "false", "false", "true", "1 1 +", "ok 1 +", "ok 1 +",
                "x=1&x=2&x=q&y=%2B&z=3 1,2,q", "reader copy 1 new",
                "http://example.com:8000/new?v=1", "true 0 true true", "ok q +", "x=ignored",
                "HttpError.protocolError", "HttpError.protocolError", "HttpError.bodyTooLarge",
                "HttpError.protocolError", "HttpError.invalidUrl",
            ])
            source, target = root / "input", root / "payload"
            media = 'multipart/form-data; boundary="a=b"'
            def post(data, kind=media, *args):
                source.write_bytes(data)
                return subprocess.check_output([root / "http_forms", source, kind, *args],
                                               timeout=45, text=True).splitlines()
            prefix = (b'preamble\r\n--a=b\r\nContent-Disposition: form-data; name="x"\r\n\r\nvalue\r\n'
                      b'--a=b\r\nContent-Disposition: form-data; name="upload"; filename="../one;two.bin"\r\n'
                      b'Content-Type: application/octet-stream\r\n\r\n')
            end = b"\r\n--a=b--\r\ntrailing"
            for content in (b"", b"\x00\x80\xff\r\n--a=bX" + random.Random(14).randbytes(262145)):
                self.assertEqual(post(prefix + content + end, media, target), [
                    f"one;two.bin {len(content)} application/octet-stream", "ok value +",
                ])
                self.assertEqual(target.read_bytes(), content)
            for invalid in (prefix, prefix + b"x\r\n--a=b-", b"missing",
                            prefix.replace(b"Content-Type:", b"Content-Type :") + end,
                            prefix.replace(b'upload"', b'upload"; name="x"') + end):
                self.assertEqual(post(invalid), ["HttpError.protocolError"])
            for bad in ("", '; boundary=""', "; boundary=" + "a" * 71, "; boundary=abc"):
                self.assertEqual(post(prefix + end, "multipart/form-data" + bad), ["HttpError.protocolError"])
            self.assertEqual(post(b"--a=b\r\n" + b"x" * 65537 + end), ["HttpError.headerTooLarge"])
            self.assertEqual(post(b"".join([b"--a=b\r\nContent-Disposition: form-data; name=x\r\n\r\nv\r\n"]
                                           * 1001) + b"--a=b--"), ["HttpError.bodyTooLarge"])

    def test_http_sniff(self):
        text = "text/plain; charset=utf-8"
        binary = "application/octet-stream"
        cases = {
            b"": text, b"<html>": "text/html; charset=utf-8", b" \t\n<hTmL lang=en>": "text/html; charset=utf-8",
            b"<html": text, b"<html5>": text, b" <?xml": "text/xml; charset=utf-8",
            b"%PDF-1.0": "application/pdf", b" %PDF-": text, b"%!PS-Adobe-": "application/postscript",
            b"\xfe\xff\x00a": "text/plain; charset=utf-16be", b"\xff\xfea\x00": "text/plain; charset=utf-16le",
            b"\xef\xbb\xbf\0": text, b"BM": "image/bmp", b"\x00\x00\x01\x00": "image/x-icon",
            b"\x89PNG\r\n\x1a\n": "image/png", b"GIF89a": "image/gif", b"\xff\xd8\xff": "image/jpeg",
            b"RIFF1234WEBPVP": "image/webp", b"RIFF1234WAVE": "audio/wave", b"RIFF1234AVI ": "video/avi",
            b"FORM1234AIFF": "audio/aiff", b"ID3": "audio/mpeg", b"\xff\xfb\x90\x64": "audio/mpeg",
            b"OggS\0": "application/ogg", b"MThd\0\0\0\x06": "audio/midi", b"\x1aE\xdf\xa3": "video/webm",
            b"\0\0\0\x14ftypisom0000mp42": "video/mp4", b"\0\0\0\x10ftypisommp42": binary,
            b"wOFF": "font/woff", b"wOF2": "font/woff2", b"\0\1\0\0": "font/ttf", b"ttcf": "font/collection",
            b"OTTO": "font/otf", b"?" * 34 + b"LP": "application/vnd.ms-fontobject",
            b"PK\x03\x04": "application/zip", b"\x1f\x8b\x08": "application/x-gzip",
            b"Rar!\x1a\x07\x01\0": "application/x-rar-compressed", b"7z\xbc\xaf'\x1c": "application/x-7z-compressed",
            b"\0asm": "application/wasm", b"x" * 512 + b"\0": text, b"x" * 511 + b"\0": binary,
        }
        for i in range(256):
            cases[bytes([i])] = binary if i <= 8 or i == 11 or 14 <= i <= 26 or 28 <= i <= 31 else text
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "samples"
            path.write_text("".join(":" + data.hex() + "\n" for data in cases))
            self.assertEqual(self.run_fixture("http_sniff", root, path), list(cases.values()))

    def test_xxhash64(self):
        # https://github.com/Cyan4973/xxHash/blob/v0.8.2/cli/xsum_sanity_check.c
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_fixture("xxhash64", Path(tmp)), [
                "ef46db3751d8e999", "ac75fda2929b17ef",
                "e934a84adb052768", "5014607643a9b4c3",
                "9136a0dca57457ee", "8282dcc4994e35c8",
                "c3bd6bf63deb6df0", "b641ae8cb691c174", "20cb8ab7ae10c14a",
            ])

    def test_zip(self):
        class Streaming(io.BytesIO):
            def seekable(self):
                return False

            def seek(self, *args):
                raise io.UnsupportedOperation

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self.run_fixture("zip", root), ["disk failure"] * 2)
            src, dst = root / "python.zip", root / "run.zip"
            content = root / "entry"

            def invoke(*args):
                p = subprocess.run([root / "zip", *args], cwd=root, capture_output=True,
                                   timeout=30, text=True)
                self.assertEqual((p.returncode, p.stderr), (0, ""), (args, p.stderr))
                return p.stdout.splitlines()

            def read(path, name, data):
                count = min(len(data), 4)
                self.assertEqual(invoke("read", path, name, content), [f"{count} {len(data) - count}"])
                self.assertEqual(content.read_bytes(), data)

            date = (2024, 2, 29, 23, 59, 58)
            expected = ["written by Python"]
            raw = random.Random(488).randbytes(71537)
            entries = [
                ("sample.txt", date, zipfile.ZIP_STORED, b"123456789"),
                ("deflated", (2107, 12, 31, 23, 59, 58), zipfile.ZIP_DEFLATED, b"abcd" * 100),
                ("start", (1980, 1, 1, 0, 0, 0), zipfile.ZIP_STORED, b""),
                ("dir/", date, zipfile.ZIP_STORED, b""),
                ("dir/ёж", date, zipfile.ZIP_DEFLATED, raw),
            ]
            with zipfile.ZipFile(src, "w") as z:
                z.comment = b"written by Python"
                for name, stamp, method, data in entries:
                    info = zipfile.ZipInfo(name, stamp)
                    info.comment = b"note"
                    info.extra = b"\x55\x54\x05\x00\x01\x00\x00\x00\x00"
                    z.writestr(info, data, compress_type=method)
                    expected.append(f"{name} note {calendar.timegm(stamp)} {len(data)} {zlib.crc32(data):x}"
                                    f" {str(method == 8).lower()} {str(name.endswith('/')).lower()}")
            self.assertEqual(invoke("list", src), expected)
            for name, stamp, method, data in entries:
                read(src, name, data)

            data = b"123456789" * 12000
            content.write_bytes(data)
            invalid = "ZipError.invalidFormat"
            self.assertEqual(invoke("write", content, dst), ["4 5", invalid, invalid, invalid])
            with zipfile.ZipFile(dst) as z:
                self.assertIsNone(z.testzip())
                self.assertEqual(z.comment, b"written by Run")
                self.assertEqual(z.namelist(), ["sample.txt", "empty", "dir/", "dir/été", "wide"])
                self.assertEqual(z.read("sample.txt"), b"123456789")
                self.assertEqual(z.getinfo("sample.txt").CRC, 0xcbf43926)
                self.assertEqual(z.getinfo("sample.txt").date_time, date)
                self.assertEqual(z.getinfo("empty").date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(z.getinfo("dir/").flag_bits & 8, 0)
                self.assertTrue(z.getinfo("dir/").is_dir())
                info = z.getinfo("dir/été")
                self.assertEqual((info.compress_type, info.flag_bits, info.comment),
                                 (8, 0x808, "écrit".encode()))
                self.assertEqual(z.read(info), data)
                self.assertLess(info.compress_size, len(data) // 10)
                self.assertEqual(z.getinfo("wide").extract_version, 45)
                self.assertEqual(z.read("wide"), b"compressed")
            read(dst, "dir/été", data)
            read(dst, "wide", b"compressed")
            if shutil.which("unzip"):
                p = subprocess.run(["unzip", "-t", dst], capture_output=True, timeout=15)
                self.assertEqual(p.returncode, 0, p.stdout)

            stream = Streaming()
            with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as z:
                z.writestr("plain", data)
                with z.open("forced", "w", force_zip64=True) as f:
                    f.write(raw)
            src.write_bytes(stream.getvalue())
            read(src, "plain", data)
            read(src, "forced", raw)

            # A small ZIP64 directory exercises all three per-entry fields
            # without needing a four-gigabyte test file.
            with zipfile.ZipFile(src, "w", compression=zipfile.ZIP_DEFLATED) as z:
                z.writestr("a", data)
            original = src.read_bytes()
            end = len(original) - 22
            cd = struct.unpack_from("<I", original, end + 16)[0]
            compressed, size = struct.unpack_from("<II", original, cd + 20)
            ext = struct.pack("<HHQQQ", 1, 24, size, compressed, 0)
            directory = bytearray(original[cd:end] + ext)
            struct.pack_into("<II", directory, 20, 0xffffffff, 0xffffffff)
            struct.pack_into("<H", directory, 30, len(ext))
            struct.pack_into("<I", directory, 42, 0xffffffff)
            wide = (original[:cd] + directory
                    + struct.pack("<IQHHIIQQQQ", 0x06064b50, 44, 45, 45, 0, 0, 1, 1, len(directory), cd)
                    + struct.pack("<IIQI", 0x07064b50, 0, cd + len(directory), 1)
                    + struct.pack("<IHHHHIIH", 0x06054b50, 0, 0, 65535, 65535, 0xffffffff, 0xffffffff, 0))
            src.write_bytes(wide)
            read(src, "a", data)

            def rejected(blob, message=invalid):
                src.write_bytes(blob)
                self.assertEqual(invoke("read", src, "a", content), [message])

            def patch(blob, pos, fmt, new):
                modified = bytearray(blob)
                struct.pack_into("<" + fmt, modified, pos, new)
                return modified

            for cut in range(0, len(original), 16):
                rejected(original[:cut])
            rejected(patch(original, end + 16, "I", end))
            rejected(patch(original, end + 12, "I", len(original)))
            rejected(patch(original, cd + 20, "I", len(original)))
            rejected(patch(original, cd + 24, "I", 1))
            rejected(patch(original, cd + 24, "I", len(data) + 1))
            rejected(patch(original, cd + 46, "B", 0))
            rejected(patch(original, 30, "B", 98))
            rejected(patch(original, 31, "B", 7))
            rejected(patch(original, cd + 16, "I", 0), "ZipError.checksum")
            rejected(patch(original, cd + 10, "H", 12), "ZipError.unsupportedCompression")
            rejected(patch(original, cd + 8, "H", 1), "ZipError.unsupportedCompression")
            rejected(patch(wide, cd + 51, "Q", (1 << 53) + 1))
            rejected(patch(wide, cd + 51, "Q", 1 << 63), "ZipError.fileTooLarge")
            rejected(patch(wide, len(wide) - 34, "Q", len(wide)))
            with zipfile.ZipFile(src, "w") as z:
                z.writestr("a", b"first")
                with self.assertWarns(UserWarning):
                    z.writestr("a", b"second")
            read(src, "a", b"first")
            rejected(patch(src.read_bytes(), 31, "B", 0), "ZipError.checksum")

    def test_template_engine(self):
        # template_go.json stores the rendered bytes from Go text/template
        # with the same nested map, slices and function as sample() in the client.
        pairs = json.loads((FIXTURES / "template_go.json").read_text())
        pairs.extend([
            ['{{.name | upper | lower}}', 'bob'],
            ['{{eq 3 3.0}} {{gt 3 2.5}} {{le 0.5 1}}', 'true true true'],
            ['{{gt 9007199254740993 9007199254740992.0}}', 'true'],
            ['{{(index .rows 0).a}}', 'a'],
            ['{{if true}}' * 100 + 'ok' + '{{end}}' * 100, 'ok'],
            ['{{' + '(' * 100 + '42' + ')' * 100 + '}}', '42'],
            ['{{$x := 1}}', ''],
            ['{{block "x" .name}}{{.}}{{end}} {{$.name}}', 'bob bob'],
        ])
        failures = {
            "parse_error": [
                '{{', '{{}}', '{{"abc}}', '{{/*}}', '{{1.2.3}}', '{{break}}', '{{continue}}',
                '{{end}}', '{{else}}', '{{if}}', '{{if true}}', '{{range .s}}',
                '{{if .a}}a{{else}}b{{else}}c{{end}}', '{{with .m}}{{else if .b}}{{end}}',
                '{{if true}}' * 101 + '{{end}}' * 101, '{{' + '(' * 101 + '1' + ')' * 101 + '}}',
                '{{.name | }}', '{{| .m}}', '{{.a..b}}', '{{(.s}}', '{{.a | end}}',
                '{{define "x"}}a{{end}}{{define "x"}}b{{end}}', '{{template .name}}',
                '{{$x, $y := .s}}', '{{/* ok */ .n}}', '{{0b123}}', '{{"\\uD800"}}',
            ],
            "undefined_variable": [
                '{{$x}}', '{{$x = .name}}', '{{if .a}}{{$x := 1}}{{end}}{{$x}}',
                '{{$x := 1}}{{define "bad"}}{{$x}}{{end}}',
            ],
            "exec_error": [
                '{{block "fo,o" .name}}{{.}}c!{{end}}/{{template "foo" $}}',
                '{{template "absent" .}}', '{{lt 1 "x"}}', '{{ne true 0}}', '{{gt true false}}',
                '{{index .s 6}}', '{{index .s -1}}', '{{index .nothing "a"}}', '{{.nothing.x}}',
                '{{slice .s 1 0}}', '{{slice .name 1 4}}', '{{slice .s 0 4 3}}',
                '{{call .name}}', '{{range .name}}{{end}}', '{{len 1}}',
                '{{define "self"}}{{template "self" .}}{{end}}{{template "self" .}}',
            ],
            "wrong_arg_count": ['{{len}}', '{{eq 1}}', '{{le 1 2 3}}', '{{not 1 2}}',
                                '{{and}}', '{{index}}', '{{printf}}', '{{call}}'],
            "undefined_function": ['{{missingFunc 4}}', '{{.s | missingFunc}}'],
        }
        cases = [(text, "TemplateError." + kind) for kind, texts in failures.items() for text in texts]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(self.run_fixture("template_engine", root), [
                "empty true", "0+2+6+6 2 [ok] 0+2+6+6 2 [3]", "[chunked]",
                "TemplateError.exec_error", "TemplateError.exec_error", "TemplateError.exec_error",
                '"true"', '"[1 2 hi]"', '"[0.1 1e+06 1e+21 1e-07]"',
            ])
            app = root / "template_engine"
            failure = subprocess.run([app, "--must-error"], text=True, capture_output=True, timeout=10)
            self.assertNotEqual(failure.returncode, 0)
            self.assertEqual((failure.stdout, failure.stderr.strip()), ("", "TemplateError.parse_error"))
            data = subprocess.run([app, *(text for text, _ in pairs + cases)], capture_output=True,
                                  text=True, timeout=30, check=True)
            self.assertEqual(data.stderr, "")
            lines = data.stdout.splitlines()
            self.assertEqual(len(lines), len(pairs) + len(cases))
            for (text, expected), actual in zip(pairs, lines):
                self.assertEqual(json.loads(actual), expected, text)
            for (text, expected), actual in zip(cases, lines[len(pairs):]):
                self.assertEqual(actual, expected, text)
            result = subprocess.run([app, "--bench"], capture_output=True, timeout=15, check=True)
            self.assertEqual(result.stderr, b"")
            size, elapsed = map(int, result.stdout.split())
            self.assertEqual(size, 1_000_000)
            self.assertGreater(elapsed, 0)
            self.assertLess(elapsed, 2_000_000_000)

    def test_template_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, second = root / "first.txt", root / "second.txt"
            first.write_text('Hello {{ .name }}! {{template "second.txt" .name}} {{template "short" .}}')
            second.write_text('Second {{.}}{{define "short"}}{{.name | upper}}{{end}}')
            self.assertEqual(self.run_fixture("template", root, first, second, root / "missing"), [
                "first.txt Hello Bob! Second Bob BOB", "read error", "template: no files",
            ])

    def test_float_format(self):
        rng = random.Random(0xF10A7)
        values = [0., -0., float("inf"), -float("inf"), float("nan"),
                  5e-324, -5e-324, 2.2250738585072014e-308, 1e-308, 1e308,
                  1.7976931348623157e308, 2.5, 3.5, -1.125, 9.5, 99.5,
                  999999.5, 0.00009999999999999999, 1e-4, 1e-5, 1e6]
        for _ in range(4096):
            word = rng.getrandbits(64)
            values.append(struct.unpack("=d", struct.pack("=Q", word))[0])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "values.bin"
            path.write_bytes(b"".join(struct.pack("=d", x) for x in values))
            lines = self.run_fixture("float_format", root, path)
        self.assertEqual(len(lines), len(values))
        # Native %v uses the runtime's default %g. NaN sign varies by host.
        specs = "%e %E %.0e %.2E %.17e %g %G %.0g %.3G %.17g %g".split()
        for x, line in zip(values, lines):
            expected = "|".join(spec % x for spec in specs)
            self.assertEqual(line.replace("-nan", "nan").replace("-NAN", "NAN"), expected, x.hex())

    def test_jwk_lookup_and_errors(self):
        from stdlib.jwk_checks import vectors
        from stdlib.tls_interop import peer_python
        with tempfile.TemporaryDirectory() as tmp:
            app = self.build_stdlib_client("jwk", Path(tmp))
            vectors(self, app)
            result = subprocess.run([peer_python(), "-m", "stdlib.jwk_checks", app],
                                    cwd=FIXTURES.parent, capture_output=True, timeout=130, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("JWKS transfer checks passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
