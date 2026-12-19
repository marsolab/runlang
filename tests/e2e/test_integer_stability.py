"""Integer arithmetic and diagnostics through the installed default C backend."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
RUN = Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run")).resolve()

ARITHMETIC = """package main
use "fmt"
use "os"

fun quotient(n int, d int) int { return n / d }
fun remainder(n int, d int) int { return n % d }
fun unsignedQ(n uint, d uint) int { return n / d }
fun unsignedR(n uint, d uint) int { return n % d }

fun foldedQ() int { var n uint = -1
    return n / 2 }
fun foldedR() int { var n uint = -1
    return n % 2 }
fun foldedNarrow() int { var n byte = 257
    return 7 / n }
fun foldedByteNeg() int { var n byte = 1
    return 512 / (-n) }
fun foldedMin() int { return (-0x8000_0000_0000_0000) / -1 }
fun foldedZero() int { return -9223372036854775808 % -1 }
fun conditional(n int) int {
    if n == 0 { var zero = 0
        return 7 / zero }
    return 42
}

pub fun main() {
    args := os.args()
    if len(args) > 1 {
        switch args[1] {
            "sq" :: { fmt.println(quotient(7, 0)) }
            "sr" :: { fmt.println(remainder(7, 0)) }
            "uq" :: { fmt.println(unsignedQ(7, 0)) }
            "ur" :: { fmt.println(unsignedR(7, 0)) }
        }
        return
    }
    low := -9223372036854775808
    fmt.println(quotient(low,-1), remainder(low,-1), -low, low-1)
    fmt.println(quotient(-7,3), remainder(-7,3), quotient(7,-3), remainder(7,-3))
    fmt.println(foldedQ(), foldedR(), foldedNarrow(), foldedByteNeg(), foldedMin(), foldedZero(), conditional(1))
    fmt.println(0X7fff_ffff_ffff_ffff, 0o1_7, 0B10_01)
}
"""


class IntegerStability(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.source = self.work / "probe.run"
        self.binary = self.work / ("probe.exe" if os.name == "nt" else "probe")
        self.cfile = self.work / "probe.c"

    def invoke(self, *args):
        return subprocess.run(args, cwd=self.work, capture_output=True, timeout=90,
                              env={**os.environ, "UBSAN_OPTIONS": "halt_on_error=1"})

    def test_runtime(self):
        self.source.write_text(ARITHMETIC)
        expected = (b"-9223372036854775808 0 -9223372036854775808 9223372036854775807\n"
                    b"-2 -1 -2 1\n"
                    b"9223372036854775807 1 7 2 -9223372036854775808 0 42\n"
                    b"9223372036854775807 15 9\n")
        for flags in [(), ("-g",)]:
            with self.subTest(flags=flags):
                build = self.invoke(RUN, "build", *flags, "-o", self.binary, self.source)
                self.assertEqual(build.returncode, 0, build.stderr)
                result = self.invoke(self.binary)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, b""))
                for operation in ["sq", "sr", "uq", "ur"]:
                    with self.subTest(operation=operation):
                        result = self.invoke(self.binary, operation)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(result.stdout, b"")
                        self.assertEqual(result.stderr.splitlines(), [b"run: division by zero"])

    def test_folded_return_values(self):
        self.source.write_text(ARITHMETIC)
        for flags in [(), ("--no-dce",)]:
            result = self.invoke(RUN, "ir", "--no-color", *flags, self.source)
            self.assertEqual(result.returncode, 0, result.stderr)
            ir = result.stdout.decode()
            for name, expected in [("foldedQ", 2**63-1), ("foldedR", 1), ("foldedNarrow", 7),
                                   ("foldedByteNeg", 2), ("foldedMin", -(2**63)), ("foldedZero", 0)]:
                with self.subTest(flags=flags, name=name):
                    body = ir.split(f"fn run_main__{name} -> ", 1)[1].split("\nfn ", 1)[0]
                    ref = re.search(r" = ret (\d+) 0\b", body).group(1)
                    words = re.search(rf"%{ref} = const_int (\d+) (\d+)", body)
                    self.assertIsNotNone(words, body)
                    lo, hi = map(int, words.groups())
                    self.assertEqual((hi << 32) | lo, expected % 2**64)

    def test_contextual_unsigned_limits(self):
        self.source.write_text("""package main
use "fmt"
let largest u64 = 18_446_744_073_709_551_615
fun top() uint { return 0x8000_0000_0000_0000 }
fun quotient(x uint) int { return x / 2 }
pub fun main() {
    var word uint = 0xffff_ffff_ffff_ffff
    fmt.println(largest, word, top(), quotient(18446744073709551615))
}
""")
        for command in [("check",), ("ir",), ("build", "-o", self.binary)]:
            result = self.invoke(RUN, *command, self.source)
            self.assertEqual(result.returncode, 0, result.stderr)
        result = self.invoke(self.binary)
        expected = b"18446744073709551615 18446744073709551615 9223372036854775808 9223372036854775807\n"
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, b""))

    def test_word_operations_on_signed_storage(self):
        mask = (1 << 64) - 1

        def signed(value):
            return ((value + (1 << 63)) & mask) - (1 << 63)

        pairs = [(0, 0), (-1, 1), (-2, -2), (-(1 << 63), 1), ((1 << 63) - 1, 63),
                 (-(1 << 63) + 1, -65), (0x12345678ABCDEF00, 8), (-123, -(1 << 63))]
        expected = []
        calls = []
        for x, n in pairs:
            u = x & mask
            low = u & 0xffffffff
            k = n % 64
            values = (64 - u.bit_length(), (u & -u).bit_length() - 1 if u else 64, bin(u).count("1"),
                      signed((u << k) | (u >> (64 - k))), signed((u >> k) | (u << (64 - k))),
                      signed(int(f"{u:064b}"[::-1], 2)), signed(int.from_bytes(u.to_bytes(8, "little"), "big")),
                      u.bit_length(), signed(x + n + 1), signed(x - n - 1), signed(x * n),
                      32 - low.bit_length(), (low & -low).bit_length() - 1 if low else 32, bin(low).count("1"))
            expected.append(" ".join(map(str, values)))
            calls.append(f"    show({x}, {n})")
        self.source.write_text("""package main
use "fmt"
use "math/bits"
fun show(x int, n int) {
    fmt.println(bits.leadingZeros(x), bits.trailingZeros(x), bits.onesCount(x),
        bits.rotateLeft(x, n), bits.rotateRight(x, n), bits.reverse(x), bits.reverseBytes(x),
        bits.len(x), bits.add(x, n, 1), bits.sub(x, n, 1), bits.mul(x, n),
        bits.leadingZeros32(x), bits.trailingZeros32(x), bits.onesCount32(x))
}
pub fun main() {
""" + "\n".join(calls) + "\n}\n")
        for command in [("check",), ("ir",), ("build", "-o", self.binary)]:
            result = self.invoke(RUN, *command, self.source)
            self.assertEqual(result.returncode, 0, result.stderr)
        result = self.invoke(self.binary)
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        self.assertEqual(result.stdout.decode().splitlines(), expected)

    def test_errors_before_output(self):
        cases = [
            ("0x", "expected integer digits"), ("0o8", "invalid digit"),
            ("0b102", "invalid digit"), ("0x_FF", "invalid separator"),
            ("123_", "invalid separator"), ("1__2", "invalid separator"),
            ("9223372036854775808", "outside int range"),
            ("-9223372036854775809", "outside int range"),
            ("0x" + "f"*256, "outside int range"),
            ("7 / (5-5)", "division by zero"), ("5 % (3*0)", "division by zero"),
        ]
        statements = [(f"fmt.println({value})", error) for value, error in cases]
        statements += [("x := 123junk()\nfmt.println(x)", "invalid suffix"),
                       ("var x uint = 18446744073709551616", "outside uint64 range"),
                       ("var y u64 = 0x1_0000_0000_0000_0000", "outside uint64 range"),
                       ("var a [4294967296]int\nfmt.println(len(a))", "array length outside"),
                       ("var a [1_]int\nfmt.println(len(a))", "invalid separator")]
        for statement, error in statements:
            self.source.write_text('package main\nuse "fmt"\nfun junk() {}\npub fun main() {\n'
                                   + statement + '\n}\n')
            for cmd in [("check",), ("ir",), ("build", "--emit-c", self.cfile, "-o", self.binary)]:
                with self.subTest(statement=statement, command=cmd[0]):
                    result = self.invoke(RUN, *cmd, "--no-color", self.source)
                    self.assertEqual((result.returncode, result.stdout), (1, b""), result.stderr)
                    self.assertIn(error.encode(), result.stderr)
                    self.assertFalse(self.binary.exists())
                    self.assertFalse(self.cfile.exists())


if __name__ == "__main__":
    unittest.main()
