"""Windows os.args() on both runtime entry paths.

Run on Windows after zig build. For Wine cross-testing, set RUN_WINDOWS_TARGET
(e.g. x86_64-windows-gnu), RUN_RUNTIME_PREFIX (that target's SDK), RUN_COMPILER
(the host compiler), and RUN_WINDOWS_RUNNER (wine or an equivalent wrapper).
"""
import ntpath
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
COMPILER = Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run"))
TARGET = os.environ.get("RUN_WINDOWS_TARGET")
RUNNER = os.environ.get("RUN_WINDOWS_RUNNER")
SDK = Path(os.environ.get("RUN_RUNTIME_PREFIX", COMPILER.parent.parent))
PROGRAM = """package main
use "fmt"
use "os"

pub fun main() {
    args := os.args()
    fmt.println(len(args))
    for arg in args { fmt.println(arg) }
}
"""


@unittest.skipUnless(os.name == "nt" or (TARGET and RUNNER), "requires Windows or a Windows runner")
class WindowsArguments(unittest.TestCase):
    def test_startup(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source = directory / "args.run"
            source.write_text(PROGRAM, encoding="utf-8")
            build = [COMPILER, "build", "--runtime-prefix", SDK]
            for shared in (False, True):
                with self.subTest(shared=shared):
                    output = directory / "args.exe"
                    if shared:
                        target = ["--target", TARGET] if TARGET else []
                        subprocess.run([*build, "--linker=run", *target, "-o", output, source],
                                       check=True)
                        shutil.copyfile(SDK / "bin/runrt-link.dll", directory / "runrt-link.dll")
                    elif TARGET:
                        # The normal static C driver targets its host. Cross-link
                        # its emitted C with the same two Windows SDK archives.
                        generated = directory / "args.c"
                        subprocess.run([*build, "--emit-c-only", generated, source], check=True)
                        subprocess.run(["zig", "cc", "-target", TARGET, "-O1", "-fsanitize=undefined",
                                        "-I", SDK / "include/run", generated, SDK / "lib/runrt.lib",
                                        SDK / "lib/runxev.lib", "-lws2_32", "-lmswsock", "-o", output],
                                       check=True)
                    else:
                        subprocess.run([*build, "-o", output, source], check=True)

                    exe = directory / "args λ😀.exe"
                    output.replace(exe)
                    for arguments in ([], ["", "two words", "tab\tspace", 'say "hi"', "a\\b",
                                           "space and trailing slash\\", 'slash\\"quote', "*.exe",
                                           "é", "λ😀", ""]):
                        with self.subTest(arguments=arguments):
                            result = subprocess.run([*([RUNNER] if RUNNER else []), exe, *arguments],
                                                    capture_output=True, timeout=60)
                            self.assertEqual(result.returncode, 0, result.stderr)
                            count, argv0, *rest = result.stdout.splitlines()
                            self.assertEqual(count, str(len(arguments) + 1).encode("ascii"))
                            self.assertEqual(ntpath.basename(argv0), exe.name.encode("utf-8"))
                            self.assertEqual(rest, [arg.encode("utf-8") for arg in arguments])


if __name__ == "__main__":
    unittest.main()
