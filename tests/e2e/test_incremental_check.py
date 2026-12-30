"""Compare opt-in check snapshots with the same compiler on a fresh graph."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "benchmarks/performance"))
from compiler import scale_source

COMPILER = Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run")).resolve()


class IncrementalCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.prefix = None
        self.package = self.root / "src"
        self.package.mkdir()
        self.cache = self.root / "cache"
        self.a = self.package / "a.run"
        self.b = self.package / "b.run"

    def invoke(self, cache=True):
        env = dict(os.environ, PATH="")
        env.pop("RUN_PROFILE", None)
        env.pop("RUN_CACHE_DIR", None)
        if cache:
            env.update(RUN_PROFILE="1", RUN_CACHE_DIR=str(self.cache))
        sdk = ["--runtime-prefix", self.prefix] if self.prefix else []
        return subprocess.run([COMPILER, "check", *sdk, "--no-color", self.package],
                              env=env, cwd=self.root, capture_output=True, text=True, timeout=180)

    def check(self, count=None, error=None, reason=None):
        p = self.invoke()
        reference = self.invoke(False)
        lines = p.stderr.splitlines(keepends=True)
        stderr = "".join(s for s in lines if not s.startswith("run-profile "))
        self.assertEqual((p.returncode, p.stdout, stderr),
                         (reference.returncode, reference.stdout, reference.stderr))
        self.assertEqual(reference.returncode, 0 if error is None else 1, reference.stderr)
        if error is not None:
            self.assertIn(error, stderr)
        if count is not None or reason:
            profile = re.search(r"phase=bodies ms=\d+ count=(\d+) detail=(\S+)", p.stderr)
            self.assertIsNotNone(profile, p.stderr)
            if count is not None:
                self.assertEqual(int(profile[1]), count, p.stderr)
            if reason:
                self.assertEqual(profile[2], reason, p.stderr)

    def test_independent_chains(self):
        for i in range(64):
            (self.package / f"p{i}.run").write_text(scale_source(i, 1))
        self.check(2048)
        self.check(0, reason="hit")
        first = self.package / "p0.run"
        first.write_text(scale_source(0, 99))
        self.check(1, reason="partial")
        broken = scale_source(0, 99).replace("int { return x + 99", "bool { return true")
        first.write_text(broken)
        self.check(2, "p0.run:3:", "partial")
        first.write_text(broken.replace("return f0(x) + 5", "return if f0(x) :: 5 else x"))
        self.check(2)
        self.check(0)

    def test_files_imports_and_signatures(self):
        lib = self.package / "lib"
        lib.mkdir()
        value = lib / "value.run"
        value.write_text("package lib\npub fun value() int { return 4 }\n")
        original = 'package app\nuse "lib"\npub fun answer() int { return lib.value() + 1 }\n'
        self.a.write_text(original)
        self.check(2)
        self.check(0)
        value.write_text("package lib\npub fun value() bool { return false }\n")
        self.check(2, "a.run:3:")
        value.write_text("package lib\npub fun value() int { return 5 }\n")
        self.check(1)
        self.a.rename(self.b)
        self.check(2)
        self.b.write_text(original.replace('"lib"', '"missing"'))
        self.check(error="missing")
        self.b.write_text(original)
        self.check(0)
        value.unlink()
        self.check(error="lib")
        value.write_text("package lib\npub fun value() int { return 6 }\n")
        self.check(1)
        extra = lib / "added.run"
        extra.write_text("package lib\npub fun other() bool { return 1 }\n")
        self.check(error="added.run")
        extra.unlink()
        self.check(0)

    def test_methods_readonly_and_locations(self):
        header = "package m\ntype Box struct { value int }\n"
        method = "fun (b @Box) get() int { return b.value }\n"
        self.a.write_text(header + method)
        self.b.write_text("package m\nfun read(b @Box) int { return b.get() }\n")
        self.check(2)
        self.a.write_text(header)
        self.check(error="b.run")
        self.a.write_text(header + method.replace("int { return b.value", "bool { return false"))
        self.check(error="b.run")
        self.a.write_text(header + method + "fun (b &Box) set() { b.value = 9 }\n")
        self.check(3)
        self.b.write_text("package m\nfun read(b @Box) int {\n\n    b.value = 4\n    return b.get()\n}\n")
        self.check(1, "b.run:4:")
        self.b.write_text("package m\nfun read(b @Box) int {\n\n\n    return b.get(\n}\n")
        self.check(error="b.run")
        self.b.write_text("package m\nfun read(b @Box) int { return b.value }\n")
        self.check(1)
        self.check(0)

    def test_method_contract_and_ownership(self):
        header = "package m\ntype Box struct { value int }\n"
        method = "fun (b @Box) get() int { return b.value }\n"
        self.a.write_text(header + method)
        self.b.write_text("package m\nfun read(b @Box) int { return b.get() }\n"
                          "fun unrelated() int { return 1 }\n")
        self.check(3)
        self.a.write_text(header + method.replace("int { return b.value", "bool { return true"))
        self.check(2, "b.run:2:", "partial")
        self.a.write_text(header + method.replace("@Box", "&Box"))
        self.check(2, "read-only", "partial")
        self.a.write_text(header + "fun get(b @Box) int { return b.value }\n")
        self.b.write_text(self.b.read_text().replace("b.get()", "get(b)"))
        self.check(3)
        self.a.write_text(self.a.read_text().replace("@Box", "&Box"))
        self.check(2, "b.run:2:", "partial")
        self.a.write_text(self.a.read_text().replace("&Box", "@Box"))
        self.check(0, reason="hit")

    def test_layout_and_failed_method_lookup(self):
        header = "package m\ntype Box struct { value int }\n"
        self.a.write_text(header)
        self.b.write_text("package m\nfun read(b @Box) int { return b.value }\n"
                          "fun spare() int { return 0 }\n")
        self.check(2)
        self.a.write_text(header.replace("value int", "value bool"))
        self.check(1, "b.run:2:", "partial")
        self.a.write_text(header.replace("value int", "value int, more bool"))
        self.check(1, reason="partial")
        self.check(0)
        # A callable field is chosen only in the absence of a method.
        self.a.write_text("package m\ntype Box struct { get fun() int }\n"
                          "fun (b @Box) other() bool { return true }\n")
        self.b.write_text(self.b.read_text().replace("b.value", "b.get()"))
        self.check(3)
        self.a.write_text(self.a.read_text().replace(" other()", " get()"))
        self.check(2, "b.run:2:", "partial")
        self.a.write_text(self.a.read_text().replace("bool { return true", "int { return 1"))
        self.check(2, reason="partial")
        self.check(0)

    def test_new_reference_in_unchanged_namespace(self):
        self.a.write_text("package m\ninline pub fun hidden(x int) bool { return x == 3 }\n")
        self.b.write_text("package m\nfun read() int { return 4 }\nfun spare() int { return 7 }\n")
        self.check(3)
        self.b.write_text("package m\nfun read() int { return hidden(3) }\nfun spare() int { return 7 }\n")
        self.check(1, "b.run:2:")
        self.b.write_text(self.b.read_text().replace("return hidden(3)", "return if hidden(3) :: 4 else 0"))
        self.check(1)
        self.a.write_text(self.a.read_text().replace("bool { return x == 3", "int { return x"))
        self.check(2, "b.run:2:")
        self.a.write_text(self.a.read_text().replace("int { return x", "bool { return x != 2"))
        self.check(1)
        self.check(0)

    def test_installed_contract_and_profile(self):
        self.prefix = self.root / "sdk"
        sdk = self.prefix / "share/run"
        shutil.copytree(COMPILER.parent.parent / "share/run", sdk)
        api = sdk / "stdlib/bytes/bytes.run"
        signature = "package bytes\npub fun countByte(data []byte, value byte) int { return 0 }\n"
        api.write_text(signature)
        self.a.write_text('package m\nuse "bytes"\nfun n() int { return bytes.countByte("x", 120) }\n')
        self.check(2, reason="full")
        self.check(0, reason="hit")
        timestamp = api.stat().st_mtime_ns
        api.write_text(signature.replace("value byte", "value bool"))
        os.utime(api, ns=(timestamp, timestamp))
        self.check(2, "a.run:3:", "partial")
        api.write_text(signature)
        self.check(0, reason="hit")
        flags = sdk / "native-abi"
        flags.write_bytes(flags.read_bytes() + b"\n")
        self.check(2, reason="full")
        self.check(0, reason="hit")

    def test_initializers_and_callbacks(self):
        self.a.write_text("package m\nlet result = outer()\nfun outer() int { return inner() }\n")
        self.b.write_text("package m\nfun inner() int { return 1 }\nfun other() int { return 0 }\n")
        self.check(3)
        self.b.write_text(self.b.read_text().replace("return 0", "return 2"))
        self.check(1)
        self.b.write_text(self.b.read_text().replace("return 1", "return result"))
        self.check(error="global initialization cycle", reason="globals")
        self.b.write_text(self.b.read_text().replace("return result", "return 10"))
        self.check(3, reason="globals")
        self.a.write_text("package m\nfun outer() int { cb := inner\n return cb() + 2 }\n")
        self.check(3)
        self.b.write_text(self.b.read_text().replace("int { return 10", "bool { return true"))
        self.check(2, "a.run")

    def test_assets_and_corruption(self):
        self.a.write_text('package app\n#embed "value.txt"\nvar data string\n')
        asset = self.package / "value.txt"
        asset.write_text("hello")
        self.check()
        asset.unlink()
        self.check(error="value.txt")
        self.a.write_text("package app\nfun f() int { return 1 }\n")
        self.check(1)
        entry, = self.cache.glob("check-*.bin")
        entry.write_bytes(entry.read_bytes()[:-3])
        self.check(1, reason="full")
        self.check(0)
        entry.unlink()
        with ThreadPoolExecutor(3) as pool:
            for result in pool.map(lambda _: self.invoke(), range(3)):
                self.assertEqual(result.returncode, 0, result.stderr)
        self.check(0, reason="hit")


if __name__ == "__main__":
    unittest.main()
