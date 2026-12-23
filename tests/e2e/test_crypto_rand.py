"""Inject entropy at the Run platform ABI and exercise interrupted and short reads."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
PREFIX = Path(os.environ.get("RUN_RUNTIME_PREFIX", ROOT / "zig-out"))
COMPILER = Path(os.environ.get("RUN_COMPILER", PREFIX / "bin/run"))

# Keep runHostEntropy and its EINTR handling intact. Only the underlying
# OS calls read from stdin here so EOF deterministically simulates failure.
PROVIDER = """
fun read(fd i32, out CPtr, count CSize) int
fun ___error() &i32
fun ___errno_location() &i32
var interrupted bool

fun readBytes(out CPtr, size CSize) int {
    var code &i32
    if unsafe.defined(__APPLE__) { code = ___error() }
    else { code = ___errno_location() }
    if not interrupted {
        interrupted = true
        code.* = i32(unsafe.constant(EINTR))
        return -1
    }
    count := read(0, out, size)
    if count < int(size) { code.* = i32(unsafe.constant(EIO)) }
    return if count > 0 :: count else -1
}

fun testEntropy(out CPtr, size CSize) i32 {
    return if readBytes(out, size) == int(size) :: 0 else -1
}
"""

PROGRAM = """
package main

use "crypto/rand"
use "fmt"

fun sample() !int {
    buf := try rand.bytes(3)
    count := try rand.read(buf[1..2])
    if count != 1 or buf[0] != 10 or buf[1] != 42 or buf[2] != 30 {
        return errors.new("buffer mismatch")
    }
    small := try rand.intn(3)
    if small != 2 {
        return errors.new("small sample mismatch")
    }
    return rand.int(9223372036854775807)
}

pub fun main() {
    switch sample() {
        .ok(v) :: fmt.println(v),
        .err(e) :: fmt.println(e),
    }
    switch rand.bytes(257) {
        .ok(buf) :: fmt.println(len(buf)),
        .err(e) :: fmt.println(e),
    }
}
"""


@unittest.skipUnless(sys.platform in ("darwin", "linux"), "POSIX system-call fixture")
class CryptoRand(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        work = Path(temp.name)
        (work / "main.run").write_text(PROGRAM)
        runtime = work / "runtime"
        shutil.copytree(ROOT / "src/runtime", runtime,
                        ignore=shutil.ignore_patterns("*.inc", "*.h", "*.S", "tests"))
        platform = runtime / "posix.run"
        bindings = platform.read_text()
        for original, substitute in [
            ("syscall(unsafe.constant(SYS_getrandom), out, length, 0)", "readBytes(out, length)"),
            ("getentropy(out, CSize(n))", "testEntropy(out, CSize(n))"),
        ]:
            if bindings.count(original) != 1:
                raise AssertionError(f"missing entropy binding {original}")
            bindings = bindings.replace(original, substitute)
        platform.write_text(bindings + PROVIDER)
        cls.program = work / "sample"
        subprocess.run([COMPILER, "build", "--runtime-source", runtime, "-o", cls.program, "main.run"],
                       cwd=work, env=dict(os.environ, PATH=""), check=True)

    def test_exact_results_and_errors(self):
        buf = bytes([10, 20, 30, 42])
        small = bytes([255, 254])  # Low two bits: reject 3, accept 2.
        large = bytes([255]) * 8 + bytes.fromhex("fffffffffffffffe")
        sample = buf + small + large
        for data, first, second in (
            (sample + bytes(257), "9223372036854775806", "257"),
            (sample + bytes(256), "9223372036854775806", "readFailed"),
            (buf + small + large[:8], "readFailed", "readFailed"),
            (buf[:3], "readFailed", "readFailed"),
            (b"", "readFailed", "readFailed"),
        ):
            with self.subTest(size=len(data)):
                result = subprocess.run([self.program], input=data, capture_output=True,
                                        check=True, timeout=10)
                self.assertEqual(result.stdout.decode().splitlines(), [first, second])


if __name__ == "__main__":
    unittest.main()
