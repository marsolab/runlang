"""Black-box cache tests using an installed Run SDK with no executable search path."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
COMPILER = Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run")).resolve()


class InstalledCompiler(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / "private" / "cache"
        self.env = dict(os.environ, PATH="", RUN_PROFILE="1", RUN_CACHE_DIR=str(self.cache))
        self.app = self.root / ("app.exe" if os.name == "nt" else "app")
        self.prefix = self.root / "sdk"
        self.share = self.prefix / "share/run"
        shutil.copytree(COMPILER.parent.parent / "share/run", self.share)
        self.source = self.root / "input.run"
        self.write(1)

    def write(self, n):
        self.source.write_text(f'package main\nuse "fmt"\npub fun main() {{ fmt.println({n}) }}\n')

    def cli(self, *args, env=None, fail=False):
        cmd = [COMPILER, args[0], "--runtime-prefix", self.prefix, *args[1:]]
        p = subprocess.run(cmd, cwd=self.root, capture_output=True, text=True,
                           env=self.env if env is None else env, timeout=300)
        self.assertEqual(p.returncode != 0, fail, (cmd, p.stdout, p.stderr))
        return p

    def build(self, output=None, **kwargs):
        return self.cli("build", "-o", output or self.app, self.source, **kwargs)

    def require_hit(self, result):
        lines = [s for s in result.stderr.splitlines() if "phase=runtime " in s]
        self.assertEqual(len(lines), 1, result.stderr)
        self.assertIn("count=0 detail=hit", lines[0])


class RuntimeCache(InstalledCompiler):
    def test_edits_and_corruption(self):
        cold = self.build()
        self.assertIn("count=1 detail=miss", cold.stderr)
        for phase in ["load", "lex", "parse", "check", "lower", "encode", "link"]:
            self.assertIn("phase=" + phase + " ", cold.stderr)
        self.assertNotIn("run-profile", cold.stdout)
        entry, = self.cache.glob("runtime-*.o")
        if os.name != "nt":
            self.assertEqual(self.cache.stat().st_mode & 0o077, 0)
            self.assertEqual(entry.stat().st_mode & 0o077, 0)
        good = entry.read_bytes()
        self.write(2)
        self.require_hit(self.build())
        self.assertEqual(subprocess.check_output([self.app]), b"2\n")
        warm = self.app.read_bytes()
        for damaged in [good[:24], good[:16] + bytes([good[16] ^ 1]) + good[17:]]:
            entry.write_bytes(damaged)
            self.assertIn("count=1 detail=corrupt", self.build().stderr)
            self.assertEqual(entry.read_bytes(), good)
            self.assertEqual(self.app.read_bytes(), warm)
        result = self.build(env=dict(self.env, RUN_PROFILE="", RUN_CACHE_DIR=""))
        self.assertEqual(result.stderr, "")
        self.assertEqual(subprocess.check_output([self.app]), b"2\n")

    def test_implicit_link_observes_source(self):
        policy = self.share / "runtime/policy.run"
        ordinary = policy.read_text()
        self.source.write_bytes((ROOT / "tests/native_codegen/runtime/policy.run").read_bytes())
        self.build()
        self.cli("build", "-c", "-o", "main.o", self.source)
        link = ("link", "-o", self.app, "main.o")
        self.require_hit(self.cli(*link))
        policy.write_text(ordinary.replace("return count", "return 37"))
        timestamp = policy.stat().st_mtime_ns
        self.assertIn("detail=miss", self.build().stderr)
        self.assertEqual(subprocess.check_output([self.app]), b"37\n")
        policy.write_text(policy.read_text().replace("return 37", "return 38"))
        os.utime(policy, ns=(timestamp, timestamp))
        self.assertIn("detail=miss", self.cli(*link).stderr)
        self.assertEqual(subprocess.check_output([self.app]), b"38\n")
        self.cli("build-runtime", "-o", "explicit.o", policy.parent)
        expected = self.app.read_bytes()
        policy.write_text("package runtimepolicy\npub fun malformed(\n")
        for result in (self.build(fail=True), self.cli(*link, fail=True)):
            self.assertIn("policy.run", result.stderr)
            self.assertEqual(self.app.read_bytes(), expected)
        self.cli(*link, "explicit.o")
        self.assertEqual(subprocess.check_output([self.app]), b"38\n")

    def test_generation_profile(self):
        arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(platform.machine().lower(),
                                                          platform.machine().lower())
        host = {"Darwin": "macos", "Linux": "linux-gnu", "Windows": "windows-gnu"}[platform.system()]
        profile = self.share / "runtime/abi" / f"{arch}-{host}.abi"
        # Toggle just the host ABI input in a private copy of the installed SDK.
        checked = profile.read_bytes().replace(b"const RUN_NO_GEN_CHECKS 1\n", b"")
        self.source.write_bytes((ROOT / "tests/native_codegen/runtime/generation_checks.run").read_bytes())
        for i, (layout, expected) in enumerate([
            (checked, b"42 true\n"),
            (checked + b"\nconst RUN_NO_GEN_CHECKS 1\n", b"42 false\n"),
            (checked, b"42 true\n"),
        ]):
            profile.write_bytes(layout)
            result = self.build()
            if i == 2:
                self.require_hit(result)
            else:
                self.assertIn("count=1 detail=miss", result.stderr)
            self.assertEqual(subprocess.check_output([self.app]), expected)

    def test_targets_and_inputs(self):
        args = ["build", "--target", "x86_64-linux-gnu", "-o", self.app, self.source]
        self.assertIn("count=1 detail=miss", self.cli(*args).stderr)
        self.require_hit(self.cli(*args))
        x86 = self.app.read_bytes()
        args[2] = "aarch64-linux-gnu"
        self.assertIn("count=1 detail=miss", self.cli(*args).stderr)
        self.assertNotEqual(x86, self.app.read_bytes())
        self.require_hit(self.cli(*args))
        for path in [self.share / "stdlib/unsafe/memory/memory.run",
                     self.share / "runtime/simd/host.run", self.share / "native-abi"]:
            original = path.read_bytes()
            path.write_bytes(original + b"\n")
            self.assertIn("count=1 detail=miss", self.cli(*args).stderr)
            path.write_bytes(original)
            self.require_hit(self.cli(*args))
        layout = self.share / "runtime/abi/aarch64-linux-gnu.abi"
        original = layout.read_bytes()
        layout.write_bytes(b"broken layout\n")
        self.cli(*args, fail=True)
        layout.write_bytes(original)
        added = self.share / "runtime/core/added.run"
        added.write_text("package rtcore\npub fun invalid(\n")
        self.cli(*args, fail=True)
        added.unlink()
        self.require_hit(self.cli(*args))

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_readonly_sdk(self):
        dirs = [self.share, *(path for path in self.share.rglob("*") if path.is_dir())]
        try:
            for path in dirs:
                path.chmod(0o555)
            self.assertIn("count=1 detail=miss", self.build().stderr)
            self.require_hit(self.build())
        finally:
            for path in dirs:
                path.chmod(0o755)

    def test_concurrent_publish(self):
        outputs = [self.root / ("o" + str(i)) / self.app.name for i in range(3)]
        for file in outputs:
            file.parent.mkdir()
        with ThreadPoolExecutor(max_workers=len(outputs)) as pool:
            list(pool.map(self.build, outputs))
        self.assertEqual(len(list(self.cache.iterdir())), 1)
        self.require_hit(self.build())
        for file in outputs:
            self.assertEqual(file.read_bytes(), self.app.read_bytes())
        unavailable = self.root / "file"
        unavailable.write_text("unchanged")
        cold = self.build(env=dict(self.env, RUN_CACHE_DIR=str(unavailable)))
        self.assertIn("detail=unwritable", cold.stderr)
        self.assertEqual(unavailable.read_text(), "unchanged")

    def test_cache_is_not_a_test_result(self):
        path = self.root / "sample"
        path.mkdir()
        helper = path / "helper.run"
        helper.write_text("package sample\nfun leaf() int { return 1 }\nfun call() int { return leaf() }\n")
        for n in (1, 10, 100):
            cases = "".join(f'test "example {i}" (t) {{ t.assert(call() == 1) }}\n' for i in range(n))
            (path / "cases_test.run").write_text("package sample\n" + cases)
            result = self.cli("test", path)
            self.assertIn(f"{n} passed, 0 failed", result.stdout)
            self.assertEqual(result.stderr.count("phase=runtime "), 1)
            if n > 1:
                self.require_hit(result)
            repeated = self.cli("test", path)
            self.require_hit(repeated)
            self.assertIn(f"{n} passed, 0 failed", repeated.stdout)
        helper.write_text(helper.read_text().replace("return 1", "return 2"))
        result = self.cli("test", "--filter", "example 99", path, fail=True)
        self.require_hit(result)
        self.assertIn("0 passed, 1 failed", result.stdout)
        helper.write_text(helper.read_text().replace("return 2", "return 1"))
        result = self.cli("test", "--filter", "example 99", path)
        self.require_hit(result)
        self.assertIn("1 passed, 0 failed", result.stdout)


if __name__ == "__main__":
    unittest.main()
