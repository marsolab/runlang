"""After zig build, run with Zig on PATH: python3 tests/e2e/test_crypto_rand.py."""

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

# Replace only the system call inside run_os.c in the test executable.
# stdin supplies exact bytes, then EOF simulates the OS refusing entropy.
PROVIDER = """
#include <errno.h>
#include <stdio.h>
#include <unistd.h>
#ifdef __APPLE__
#include <sys/random.h>
#else
#include <sys/syscall.h>
#endif

static ssize_t read_bytes(void *out, size_t n) {
    static int interrupted = 0;
    if (!interrupted) {
        interrupted = 1;
        errno = EINTR;
        return -1;
    }
    size_t count = fread(out, 1, n, stdin);
    if (count < n)
        errno = EIO;
    return count ? (ssize_t)count : -1;
}

#ifdef __APPLE__
#define getentropy(out, n) (read_bytes(out, n) == (ssize_t)(n) ? 0 : -1)
#else
#define syscall(id, out, n, flags) read_bytes(out, n)
#endif
#include "run_os.c"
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
        (work / "provider.c").write_text(PROVIDER)
        (work / "main.run").write_text(PROGRAM)
        subprocess.run([COMPILER, "build", "-c", "-o", "main.o", "main.run"],
                       cwd=work, check=True)
        cls.program = work / "sample"
        # The fixture supplies the full run_os translation unit with its OS
        # entropy call replaced. Link exactly one copy on both ELF and Mach-O.
        runtime = work / "librunrt.a"
        shutil.copyfile(PREFIX / "lib/librunrt.a", runtime)
        subprocess.run(["zig", "ar", "d", runtime, "run_os.o"], check=True)
        libs = [runtime]
        bridge = PREFIX / "lib/librunxev.a"
        if bridge.exists():
            libs.append(bridge)
        subprocess.run(["zig", "cc", "-D_GNU_SOURCE", "-fno-stack-protector",
                        "-I", ROOT / "src/runtime", "-c", "provider.c", "-o", "provider.o"], cwd=work, check=True)
        subprocess.run(["zig", "cc", "-fsanitize=undefined", "provider.o", "main.o", *libs,
                        "-lpthread", "-o", cls.program], cwd=work, check=True)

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
