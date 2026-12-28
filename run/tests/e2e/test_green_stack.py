"""Check page probes in the installed compiler and optional C comparison SDK."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
PREFIX = Path(os.environ.get("RUN_RUNTIME_PREFIX", ROOT / "zig-out"))
COMPILER = Path(os.environ.get("RUN_COMPILER", PREFIX / "bin/run"))


@unittest.skipUnless(os.name == "posix", "POSIX green stacks")
class GreenStack(unittest.TestCase):
    def test_large_native_frame(self):
        # A repeated read of the same slot fits in 32 KiB in the native
        # backend. Produce a separate computed argument for each position
        # so the frame alone exceeds 64 KiB. Keep the values dependent on argv.
        count = 4096
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "large_frame.run"
            source.write_text(
                'package main\nuse "fmt"\nuse "os"\npub fun main() {\n'
                '    n := len(os.args())\n    fmt.println(len(fmt.sprint('
                + ", ".join(f"n + {i}" for i in range(count)) + ')))\n}\n'
            )
            modes = [("native", COMPILER, dict(os.environ, PATH=""))]
            comparison = PREFIX / "comparison/bin/run"
            if comparison.exists():
                zig = shutil.which("zig")
                self.assertIsNotNone(zig)
                wrapper = root / "zig"
                wrapper.write_text('#!/bin/sh\nexec "$REAL_ZIG" "$@" "$TEST_OPT" -fsanitize=undefined\n')
                wrapper.chmod(0o755)
                for opt in ["-O0", "-O2"]:
                    modes.append((opt, comparison, dict(os.environ, REAL_ZIG=zig, TEST_OPT=opt,
                                                       PATH=str(root) + os.pathsep + os.environ["PATH"])))
            for mode, compiler, env in modes:
                with self.subTest(mode=mode):
                    app = root / "app"
                    build = subprocess.run([compiler, "build", "-o", app, source], env=env,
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
