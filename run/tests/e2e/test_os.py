"""Run after zig build, with Zig on PATH: python3 tests/e2e/test_os.py."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
COMPILER = Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run"))
SOURCE = ROOT / "tests/e2e/cases/os_copy.run"


class OsIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.program = cls.root / "copy"
        subprocess.run([COMPILER, "build", "-o", cls.program, SOURCE], cwd=cls.root, check=True)

    def invoke(self, *args):
        return subprocess.run(args, cwd=self.root, capture_output=True, text=True, timeout=30)

    def test_source_and_binary_files(self):
        src = self.root / "-source with spaces;é.run"
        dest = self.root / "copied"
        for data in (SOURCE.read_bytes(), bytes(range(256)) * 129, b""):
            with self.subTest(size=len(data)):
                src.write_bytes(data)
                result = self.invoke(self.program, src.name, dest.name)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), [str(self.program), str(len(data))])
                self.assertEqual(dest.read_bytes(), data)

    def test_errors(self):
        for src, dest, message in (
            ("missing", "unused", "read: file not found"),
            (".", "unused", "read: is a directory"),
            (SOURCE, "missing/child", "write: file not found"),
        ):
            with self.subTest(src=src, dest=dest):
                result = self.invoke(self.program, src, dest)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout.splitlines(), [str(self.program), message])

    def test_cli_forwards_literal_arguments_and_exit_status(self):
        src = self.root / "--input"
        src.write_bytes(b"hello")
        result = self.invoke(COMPILER, "run", SOURCE, "--", src.name, "cli copy")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "cli copy").read_bytes(), b"hello")
        result = self.invoke(COMPILER, "run", SOURCE, "--", "")
        self.assertEqual(result.returncode, 64, result.stderr)


if __name__ == "__main__":
    unittest.main()
