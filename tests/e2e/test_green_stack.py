"""Run with Zig on PATH after zig build stage1 (POSIX host)."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
PREFIX = Path(os.environ.get("RUN_RUNTIME_PREFIX", ROOT / "zig-out"))
COMPILER = Path(os.environ.get("RUN_COMPILER", PREFIX / "bin/run"))


@unittest.skipUnless(os.name == "posix", "uses a POSIX compiler wrapper")
class GreenStack(unittest.TestCase):
    def test_large_native_frame(self):
        # Both backends materialize a typed array at this variadic call. Values
        # depend on argv so an optimizing compiler cannot put it in rodata.
        count = 4096
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "large_frame.run"
            source.write_text(
                'package main\nuse "fmt"\nuse "os"\npub fun main() {\n'
                '    n := len(os.args())\n    fmt.println(len(fmt.sprint('
                + ", ".join(["n"] * count) + ')))\n}\n'
            )
            # Preserve the driver's probe flags and link Debug runtime UBSan handlers.
            zig = shutil.which("zig")
            self.assertIsNotNone(zig)
            wrapper = root / "zig"
            wrapper.write_text('#!/bin/sh\nexec "$REAL_ZIG" "$@" "$TEST_OPT" -fsanitize=undefined\n')
            wrapper.chmod(0o755)
            env = {**os.environ, "PATH": str(root) + os.pathsep + os.environ["PATH"],
                   "REAL_ZIG": zig}
            for opt in ["-O0", "-O2"]:
                with self.subTest(opt=opt):
                    app = root / "app"
                    build = subprocess.run([COMPILER, "build", "-o", app, source],
                                   env={**env, "TEST_OPT": opt},
                                   capture_output=True, timeout=120)
                    self.assertEqual(build.returncode, 0, build.stderr[-4000:])
                    # The same binary must grow through multiple pages and
                    # finish with a larger, non-power-of-two reservation.
                    result = subprocess.run([app], env={**env, "RUN_STACK_MAX": "786437"},
                                            capture_output=True, timeout=15)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertGreaterEqual(int(result.stdout), count)
                    for _ in range(3):
                        overflow = subprocess.run([app], env={**env, "RUN_STACK_MAX": "65536"},
                                                  capture_output=True, timeout=15)
                        self.assertEqual(overflow.returncode, 1, overflow.stderr)
                        self.assertEqual(overflow.stderr, b"run: stack overflow in green thread\n")
                        self.assertEqual(overflow.stdout, b"")

if __name__ == "__main__":
    unittest.main()
