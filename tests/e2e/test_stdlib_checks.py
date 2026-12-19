"""Run after zig build, with Zig on PATH."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
RUN = Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run"))

# Require every previously compilable package to keep producing an object.
# Other packages may start working as the native backend gains new features.
NATIVE_PACKAGES = set("""
    bufio bytes cmp compress/flate compress/zlib compress/zstd
    crypto/jwk crypto/rand crypto/subtle debug encoding/base64 encoding/csv
    encoding/hex encoding/json encoding/toml encoding/xml encoding/yaml hash hash/crc32 html maps
    math math/bits mime os/exec os/signal path regex runtime slices sort
    strconv strings sync time unicode unicode/utf8 unsafe url
""".split())


def shipped_sources():
    return sorted(p for p in (ROOT / "stdlib").rglob("*.run")
                  if not p.name.endswith("_test.run"))


class StdlibChecks(unittest.TestCase):
    def test_shipped_sources(self):
        files = shipped_sources()
        self.assertTrue(files)
        for path in files:
            with self.subTest(source=path.relative_to(ROOT)):
                result = subprocess.run([RUN, "check", path], capture_output=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_shipped_objects(self):
        built = set()
        for package in sorted({p.parent for p in shipped_sources()}):
            name = package.relative_to(ROOT / "stdlib").as_posix()
            with self.subTest(package=name), tempfile.TemporaryDirectory() as tmp:
                obj, code = Path(tmp) / "library.o", Path(tmp) / "library.c"
                result = subprocess.run([RUN, "build", "-c", "--no-dce", "--emit-c", code,
                                         "-o", obj, package], capture_output=True, timeout=90)
                if result.returncode:
                    # An unsupported construct must stop before writing C. A
                    # crash or a failed downstream C compilation is a regression.
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertTrue(result.stderr.strip())
                    self.assertFalse(code.exists(), result.stderr)
                    self.assertFalse(obj.exists(), result.stderr)
                    self.assertNotIn(name, NATIVE_PACKAGES, result.stderr)
                    continue
                self.assertGreater(code.stat().st_size, 0)
                self.assertGreater(obj.stat().st_size, 0)
                built.add(name)
        self.assertFalse(NATIVE_PACKAGES - built, NATIVE_PACKAGES - built)
        print(f"{len(built)} standard library packages built as native objects")

    def test_jwk_lookup_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copy(ROOT / "stdlib/crypto/jwk/jwk.run", root / "jwk.run")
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
