"""Check a source installation, including native-only and explicit C output."""
import calendar
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
import random
import struct
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import zipfile
import zlib


ROOT = Path(__file__).resolve().parents[2]
RUN = Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run"))

# Optional C exports have a separate coverage floor. Do not let a C export
# error hide regressions in the native build.
EXPORT_PACKAGES = set("""
    archive/zip bufio bytes cmp fmt compress/flate compress/zlib compress/zstd
    crypto/argon2 crypto/internal/b2core crypto/internal/bigmod crypto/internal/field25519 crypto/internal/nistec
    crypto/blake2b crypto/blake3 crypto/md5 crypto/sha1 crypto/sha256 crypto/sha3 crypto/sha512
    crypto/x509 flag net
    crypto/jwk crypto/rand crypto/subtle debug encoding/base64 encoding/csv
    encoding/hex encoding/json encoding/toml encoding/xml encoding/yaml hash hash/crc32 html io maps
    math math/bits mime os/exec os/signal path regex runtime slices sort
    strconv strings sync time unicode unicode/utf8 unsafe unsafe/memory url
""".split())


NATIVE_PACKAGES = EXPORT_PACKAGES | set("""
    archive/tar asm crypto/aes crypto/chacha20 crypto/cipher embed encoding/proto
    errors io/fs iter math/rand net/grpc net/http2 numa simd
    compress/gzip context crypto/jwt net/http testing text/template
    cli crypto/chacha20poly1305 crypto/hkdf crypto/hmac crypto/pbkdf2
    hash/fnv log metrics os crypto/tls
    crypto crypto/ecdh crypto/ecdsa crypto/ed25519 crypto/rsa
    crypto/scrypt crypto/x25519
""".split())


def shipped_sources():
    return sorted(p for p in (ROOT / "src/library").rglob("*.run")
                  if not p.name.endswith("_test.run"))


FIXTURES = ROOT / "tests/e2e/stdlib"
# Drivers that import the SDK packages instead of joining one.
MAIN_FIXTURES = {"crypto_vectors", "crypto_client", "hashes", "ciphers"}


def crypto_case(name, fixture=None, *, include_hex=True):
    """Run either an SDK client or a driver alongside the actual package."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = "main" if name in MAIN_FIXTURES else name
        if package != "main":
            lib = ROOT / "src/library/crypto"
            if package != "crypto":
                lib /= package
            shutil.copy(lib / (package + ".run"), root / "library.run")
        shutil.copy(FIXTURES / ((fixture or name) + ".run"), root / "main.run")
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
        for path in files:
            with self.subTest(source=path.relative_to(ROOT)):
                result = subprocess.run([RUN, "check", path], capture_output=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_shipped_objects(self):
        self.check_objects(False, NATIVE_PACKAGES)

    def test_explicit_c_exports(self):
        self.check_objects(True, EXPORT_PACKAGES)

    def check_objects(self, export, required):
        built = set()
        failed = 0
        for package in sorted({p.parent for p in shipped_sources()}):
            name = package.relative_to(ROOT / "src/library").as_posix()
            with self.subTest(package=name), tempfile.TemporaryDirectory() as tmp:
                obj, code = Path(tmp) / "library.o", Path(tmp) / "library.c"
                flags = ["--emit-c", code] if export else []
                result = subprocess.run([RUN.resolve(), "build", "-c", "--no-dce", *flags,
                                         "-o", obj, package], capture_output=True, timeout=90,
                                        env={**os.environ, "PATH": ""})
                if result.returncode:
                    failed += 1
                    if not export:
                        lines = result.stderr.decode(errors="replace").splitlines()
                        first = next((line for line in lines if line.strip()), "no diagnostic")
                        print(f"FAIL {name}: {first}", flush=True)
                    # Unsupported input must fail before either file is written.
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertTrue(result.stderr.strip())
                    self.assertFalse(code.exists(), result.stderr)
                    self.assertFalse(obj.exists(), result.stderr)
                    self.assertNotIn(name, required, result.stderr)
                    continue
                if export:
                    self.assertGreater(code.stat().st_size, 0)
                else:
                    self.assertFalse(code.exists())
                self.assertGreater(obj.stat().st_size, 0)
                built.add(name)
                if not export:
                    print(f"PASS {name}", flush=True)
        self.assertFalse(required - built, required - built)
        mode = "with a C export" if export else "without a C compiler"
        print(f"{len(built)} standard library packages built as native objects {mode}, {failed} failed")

    def test_native_no_dce_examples(self):
        # Run native-only features separately from the optional C exporter.
        cases = [
            ("defaults", None, "17 42 0 0\ntrue false\ntrue\n", ""),
            ("dynamic", None, "run 18 true\n", ""),
            ("metrics", "metrics", "# TYPE queries counter\nqueries 42\ninvalidArgument\n", ""),
            ("log", "log", "redirected10\n", "INFO ready port=42\n"),
            ("fnv", "hash/fnv", "1335831723 4\n2166136261\n11831194018420276491 8\n", ""),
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

    def test_tls_rejects_placeholder_handshake(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copy(ROOT / "src/library/crypto/tls/tls.run", root / "tls.run")
            shutil.copy(ROOT / "tests/e2e/stdlib/tls.run", root / "main.run")
            app = root / "tls.exe"
            subprocess.run([RUN.resolve(), "build", "--no-dce", "-o", app, root],
                           env={**os.environ, "PATH": ""}, check=True, timeout=120)
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen()
                listener.settimeout(5)
                address = f"127.0.0.1:{listener.getsockname()[1]}"
                result = subprocess.run([app, address], cwd=root, capture_output=True,
                                        text=True, check=True, timeout=15)
                self.assertEqual(result.stdout.strip(), "tls: record layer is not implemented")
                with listener.accept()[0] as conn:
                    conn.settimeout(5)
                    self.assertEqual(conn.recv(1), b"")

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

        # net.listen has no implementation yet. Use a real loopback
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
        build = subprocess.run([RUN, "build", "-o", binary, source],
                               capture_output=True, timeout=90)
        self.assertEqual(build.returncode, 0, build.stderr)
        result = subprocess.run([binary, *args], capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, (result.stderr, result.stdout))
        self.assertEqual(result.stderr, b"")
        return result.stdout.decode().splitlines()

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
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src, dst = root / "python.zip", root / "run.zip"
            date = (2024, 2, 29, 23, 59, 58)
            expected = ["written by Python"]
            with zipfile.ZipFile(src, "w") as z:
                z.comment = b"written by Python"
                for name, stamp, method, data in [
                    ("sample.txt", date, zipfile.ZIP_STORED, b"123456789"),
                    ("deflated", (2107, 12, 31, 23, 59, 58), zipfile.ZIP_DEFLATED, b"abcd" * 100),
                    ("start", (1980, 1, 1, 0, 0, 0), zipfile.ZIP_STORED, b""),
                ]:
                    info = zipfile.ZipInfo(name, stamp)
                    info.comment = b"note"
                    z.writestr(info, data, compress_type=method)
                    expected.append(f"{name} note {calendar.timegm(stamp)} {len(data)} {zlib.crc32(data):x}")
            expected.extend(["4 5 123456789", "zip: unsupported compression or encryption",
                             "zip: checksum mismatch", "4 5"])
            self.assertEqual(self.run_fixture("zip", root, src, dst, package="archive/zip/zip.run"), expected)
            with zipfile.ZipFile(dst) as z:
                self.assertIsNone(z.testzip())
                self.assertEqual(z.comment, b"written by Run")
                self.assertEqual(z.namelist(), ["sample.txt", "empty"])
                self.assertEqual(z.read("sample.txt"), b"123456789")
                self.assertEqual(z.getinfo("sample.txt").CRC, 0xcbf43926)
                self.assertEqual(z.getinfo("sample.txt").date_time, date)
                self.assertEqual(z.getinfo("empty").date_time, (1980, 1, 1, 0, 0, 0))

    def test_template_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first, second = root / "first.txt", root / "second.txt"
            first.write_text("Hello {{ .name }}!")
            second.write_text("Second")
            self.assertEqual(self.run_fixture("template", root, first, second, root / "missing",
                                              package="text/template/template.run"), [
                "first.txt 3 Hello ", "second.txt 1 Second", "read error", "template: no files",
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
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copy(ROOT / "src/library/crypto/jwk/jwk.run", root / "jwk.run")
            shutil.copy(ROOT / "tests/e2e/stdlib/jwk.run", root / "main.run")
            binary = root / "test-jwk"
            subprocess.run([RUN, "build", "-o", binary, root], check=True, capture_output=True)
            result = subprocess.run([binary], check=True, capture_output=True, text=True)
            self.assertEqual(result.stderr, "")
            self.assertEqual(result.stdout.splitlines(), [
                "jwk: parseKey is not implemented",
                "jwk: parseKeySet is not implemented",
                "jwk: fetchKeySet is not implemented",
                "first match", "second match", "absent",
                "jwk: toJSON is not implemented", "jwk: toJSON is not implemented",
            ])


if __name__ == "__main__":
    unittest.main()
