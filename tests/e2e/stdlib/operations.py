"""Extended native SDK checks run on an isolated candidate after tracing."""
import base64
import gzip
import os
from pathlib import Path
import random
import subprocess
import tempfile
import time
import unittest
import zlib

import gmpy2

from gen_math_vectors import inputs, verify
from tls_interop import identity, peer_python


HERE = Path(__file__).resolve().parent
RUN = Path(os.environ.get("RUN_COMPILER", HERE.parents[2] / "zig-out/bin/run")).resolve()
MIB = 1024 * 1024


class Operations(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def build(self, name):
        binary = self.root / name
        result = subprocess.run([RUN, "build", "-o", binary, HERE / (name + ".run")],
                                env=dict(os.environ, PATH=""), capture_output=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        return binary

    def test_math(self):
        self.assertEqual(gmpy2.version(), "2.3.2")
        print(gmpy2.version(), gmpy2.mpfr_version(), flush=True)
        with gmpy2.context(precision=185):
            cases = list(inputs(100000))
            self.assertEqual(len(cases), 100113)
            verify(self.build("math_values"), cases)

    def test_base64(self):
        src, dst = self.root / "raw", self.root / "base64"
        data = random.Random(5319).randbytes(10 * MIB)
        src.write_bytes(data)
        result = subprocess.run([self.build("codecs"), src, dst, "bench"],
                                capture_output=True, check=True, timeout=60)
        self.assertEqual(result.stderr, b"")
        elapsed = int(result.stdout)
        self.assertTrue(dst.read_bytes() == base64.b64encode(data), "incorrect Base64 encoding")
        print("Base64", len(data), "bytes round-tripped in", elapsed, "nanoseconds", flush=True)
        self.assertGreater(elapsed, 0)
        self.assertLess(elapsed, 2_000_000_000)

    def test_gzip_stream(self):
        src = self.root / "zeros.gz"
        with gzip.GzipFile(src, "wb", mtime=0) as stream:
            block = bytes(MIB)
            for _ in range(64):
                stream.write(block)
        # The client verifies the entire output in 4096-byte chunks and
        # retains only a count. No uncompressed file or output buffer.
        result = subprocess.run([self.build("wrapped"), "zero", src, "-", "4096"],
                                text=True, capture_output=True, timeout=300)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, f"{64 * MIB}\n", ""))
        print("gzip", result.stdout.strip(), "bytes verified", flush=True)

    def encode_block(self, app, level):
        src, dst = self.root / "data", self.root / "encoded"
        data = random.Random(5319).randbytes(16 * MIB)
        src.write_bytes(data)
        command = ([app, "write", src, dst, "65536", level] if app.name == "flate"
                   else [app, src, dst, level])
        start = time.monotonic()
        encoded = subprocess.run(command, capture_output=True, check=True, timeout=60)
        elapsed = time.monotonic() - start
        self.assertEqual(encoded.stderr, b"")
        if app.name == "zstd_encode":
            self.assertEqual(encoded.stdout, b"")
            decoded = subprocess.run(["zstd", "-dq", "-c", dst], capture_output=True, check=True, timeout=60).stdout
        else:
            self.assertEqual(int(encoded.stdout), dst.stat().st_size)
            decoded = zlib.decompress(dst.read_bytes(), -15)
        self.assertTrue(decoded == data, "independent decode differs")
        print(app.name, "level", level, len(data), "bytes encoded in", round(elapsed, 3), "seconds", flush=True)
        self.assertLess(elapsed, 20)

    def test_deflate_level_6(self):
        self.encode_block(self.build("flate"), "6")

    def test_zstd_level_3(self):
        self.encode_block(self.build("zstd_encode"), "3")

    def test_tls_bulk(self):
        identity(self.root, ("ec",))
        result = subprocess.run([peer_python(), HERE / "tls_interop.py", self.build("tls"), "--bulk"],
                                text=True, capture_output=True, timeout=1320)
        self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 2)
        for cipher, line in zip(("CHACHA20-POLY1305", "AES128-GCM-SHA256"), lines):
            self.assertTrue(line.startswith(f"ECDHE-ECDSA-{cipher} {10 * MIB} bytes each way "), line)
            print(line, flush=True)


if __name__ == "__main__":
    unittest.main()
