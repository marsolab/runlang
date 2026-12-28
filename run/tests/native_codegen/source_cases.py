"""Deterministic clients shared by the native SDK-independent target checks."""
from matrix import INTERFACES, OUTPUT, target_output
from slices.run import OUTPUTS
from simd.run import CASES as SIMD
from source_bootstrap import HERE, ROOT, SYSTEM_PROGRAMS

PACKETS = b"copied 42\nbefore 36\n8386560\nworker 55\n"
FILES = (b"already exists\ntrue false 7 0\n2 a file z 1 sub\n"
         b"output collides with another build path\n9 0\n9 false true\n"
         b"true true cache payload\noutput path is inside the compiler cache\n8\n")


def programs(target):
    yield ROOT.parent / "examples/hello/main.run", "Hi there! 👋\n".encode()
    yield HERE / "app.run", OUTPUT
    yield HERE / "channels/packets.run", PACKETS
    yield from SYSTEM_PROGRAMS
    yield HERE / "runtime/target.run", (target + "\n").encode()
    yield HERE / "runtime/conversions.run", (
        b"-4294967297 9223372036854777856 -4294967296 9223372036854775808\n"
        b"-9223372036854775808 18446742974197923840 -9223372036854775808 18446742974197923840\n"
        b"18446744073709549568\n-4294967296 4294967296\ntrue\n")
    for name, expected in INTERFACES.items():
        yield ROOT / "tests/bootstrap/cases" / name, expected
    for name, expected in OUTPUTS.items():
        directory = HERE / "slices" if name in ("values", "empty") else ROOT / "tests/e2e/cases"
        yield directory / f"{name}.run", expected
    for case, expected in SIMD.items():
        if case.name == "math.run":
            expected = expected.rsplit(b"\n", 2)[0] + (b"\n-0 0\n" if target.startswith("aarch64") else b"\n0 -0\n")
        yield case, target_output(target, case, expected)
