#!/usr/bin/env python3
"""Check SIMD lane semantics on real native and C executables."""

import argparse
import os
from pathlib import Path
import platform
import shutil
import signal
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
UNIT = ROOT / "tests/unit"
ARM64 = platform.machine().lower() in ("arm64", "aarch64")
CASES = {
    UNIT / "simd.run": b"110 9\n",
    UNIT / "simd_intrinsics.run": b"20 4 2 4 2\n12 2 1 12 3\n16 3 2\n20\n2.25 true true\n",
    HERE / "masks.run": b"true false false true\ntrue true true true\n4 -6 10 4\n2 2.5 true\n24\n",
    HERE / "memory.run": b"0\n2 12\n12 99 12\n-5 24\n",
    HERE / "map2.run": b"9 0 8 32 0 128 0\n",
    HERE / "math.run": b"2 6 3 10 8\n3.75 -2 -4 2\n8 392\n6 3\n-0 -0\n" + (b"-0 0\n" if ARM64 else b"0 -0\n"),
}
BOUNDS = b"run: SIMD lane out of bounds\n"
STALE = b"run: use-after-free detected (memory has been freed)\n"


def widths(work):
    """Cover each numeric vector and its mask, including the last lane."""
    types = [(4, "f32"), (8, "f32"), (2, "f64"), (4, "f64"), (4, "i32"),
             (8, "i32"), (8, "i16"), (16, "i16"), (16, "i8"), (32, "i8")]
    program = ['package main', 'use "fmt"']
    calls = []
    expected = []
    for size, elem in types:
        ty = f"v{size}{elem}"
        lanes = [1 + i % 4 for i in range(size)]
        values = ", ".join(map(str, lanes))
        reverse = ", ".join(map(str, reversed(range(size))))
        mask = ", ".join("true" if i % 2 == 0 else "false" for i in range(size))
        program.append(f"""
fun test_{ty}() {{
    let x = {ty}{{{values}}}
    let factor = simd.broadcast({ty},2)
    let unit = simd.broadcast({ty},1)
    let flags = v{size}bool{{{mask}}}
    let y = (x + factor) * factor / factor - factor
    let same = x == y
    let diff = x != unit
    var v = simd.shuffle(y,{reverse})
    let last = {size - 1}
    let before = v[last]
    v[last] = -3
    var dst {ty}
    simd.store(&dst,v)
    let z = simd.loadUnaligned(@dst)
    fmt.println(unsafe.alignof({ty}), same[last], diff[0], z[0], before, z[last],
        simd.dot(x,unit), simd.hadd(y), simd.select(flags,unit,factor)[last])
}}""")
        calls.append(f"    test_{ty}()")
        align = size * int(elem[1:]) // 8
        expected.append(f"{align} true false {lanes[-1]} 1 -3 {sum(lanes)} {sum(lanes)} 2\n")
    source = work / "widths.run"
    source.write_text("\n".join([*program, "pub fun main() {", *calls, "}"]) + "\n")
    return source, "".join(expected).encode()


def traps(work):
    yield HERE / "stale_load.run", STALE
    yield HERE / "stale_store.run", STALE
    for operation, statement in (("read", "fmt.println(v[i])"), ("write", "v[i] = 8")):
        for bad in (-1, 4):
            label = "negative" if bad < 0 else "past_end"
            source = work / f"{operation}_{label}.run"
            source.write_text(f"""package main
use "fmt"
fun test(v v4i32, i int) {{ {statement} }}
pub fun main() {{ test(v4i32{{1,2,3,4}}, {bad}) }}
""")
            yield source, BOUNDS


def invoke(args, work, env):
    proc = subprocess.run(args, cwd=work, env=env, timeout=90, capture_output=True)
    return proc.returncode, proc.stdout, proc.stderr


def verify(compiler, prefix, zig, work):
    native = dict(os.environ, PATH="", RUN_RUNTIME_PREFIX=str(prefix))
    c_env = dict(native, PATH=str(zig.parent) + os.pathsep + os.environ.get("PATH", ""))
    cases = [(path, (0, output, b"")) for path, output in [*CASES.items(), widths(work)]]
    cases.extend((path, (-signal.SIGABRT, b"", diagnostic)) for path, diagnostic in traps(work))
    for path, expected in cases:
        checked = invoke([compiler, "check", "--no-color", path], work, native)
        if checked[0]:
            raise AssertionError(f"{path.name} check: {checked!r}")
        for mode, flags, env in (("C", [], c_env), ("native", ["--backend=native"], native)):
            app = work / (path.stem + "-" + mode)
            built = invoke([compiler, "build", *flags, "--runtime-prefix", prefix, "-o", app, path], work, env)
            if built[0]:
                raise AssertionError(f"{path.name} {mode} build: {built!r}")
            result = invoke([app], work, native)
            if result != expected:
                raise AssertionError(f"{path.name} {mode}: expected {expected!r}, got {result!r}")
        print(f"PASS {path.name} (check, native and C)", flush=True)

    invalid = [
        ("let m = v4i32{1,2,3,4} == v4i32{1,2,3,4}\n var x bool = m", "type mismatch"),
        ("var x = v4i32{1,2,3}", "wrong SIMD lane count"),
        ("let x = v4i32{1,2,3,4}\n x[3]=4", "cannot assign to immutable variable"),
        ("var x v4f32\n simd.store(@x,x)", "store requires a mutable pointer"),
        ("var x v4i32\n simd.select(x,x,x)", "simd.select mask type mismatch"),
        ("var x v4f32\n simd.shuffle(x,0,1,2,4)", "shuffle index outside lane range"),
        ("var x v4f32\n var i = 3\n simd.shuffle(x,0,1,2,i)", "shuffle indices must be integer literals"),
        ("var x v4i32\n simd.sqrt(x)", "expected floating point vector"),
    ]
    for body, reason in invalid:
        source = work / "bad.run"
        source.write_text("package main\npub fun main() {\n " + body + "\n}\n")
        if "==" in body:
            checked = invoke([compiler, "check", "--no-color", source], work, native)
            if checked[0] != 1 or reason.encode() not in checked[2]:
                raise AssertionError(f"equality must return a lane mask: {checked!r}")
        obj = work / "bad.o"
        obj.write_bytes(b"preserved")
        result = invoke([compiler, "build", "--backend=native", "-c", "-o", obj, source], work, native)
        if result[0] != 1 or reason.encode() not in result[2] or obj.read_bytes() != b"preserved":
            raise AssertionError(f"expected {reason!r} for {body}: {result!r}")
    print(f"PASS {len(invalid)} invalid SIMD inputs, existing output preserved")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", required=True, type=Path)
    parser.add_argument("--zig", type=Path, default=shutil.which("zig"))
    args = parser.parse_args()
    if not args.zig:
        parser.error("supply --zig for C reference builds")
    prefix = args.prefix.resolve()
    (ROOT / ".zig-cache").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / ".zig-cache") as work:
        verify(prefix / "bin/run", prefix, args.zig.resolve(), Path(work))


if __name__ == "__main__":
    main()
