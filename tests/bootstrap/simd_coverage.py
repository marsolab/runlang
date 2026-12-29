"""Compare numeric SIMD lanes to an independent scalar oracle."""

import argparse
import difflib
import os
from pathlib import Path
import subprocess
import tempfile

from simd_codegen import ROOT, kernel
from simd_partial import TYPES, compile_export


EXTRA = """
fun counted(calls &int, x v8i32) v8i32 {
    calls.* = calls.* + 1
    return x
}

fun edges() {
    a := v8i32{4,3,2,1,-4,-3,-2,-1}
    b := v8i32{1,2,3,4,-1,-2,-3,-4}
    var calls = 0
    v := simd.select(counted(&calls,a) < counted(&calls,b),counted(&calls,a),counted(&calls,b))
    fmt.println(calls,v[0],v[3],v[4],v[7])
    xs := []v8i32{a,b}
    xs[0] = (xs[1] - xs[0]) * xs[0]
    fmt.println(xs[0][0],xs[0][3],xs[0][4],xs[0][7])

    x := v4f64{0.0,-1.0,2.0,0.0}
    y := v4f64{0.0,0.0,0.0,-1.0}
    z := x / y
    chosen := simd.select(z != z,x,z)
    for j in 0..4 {
        fmt.println((z==z)[j],(z>x)[j],(z<x)[j],(z!=z)[j],(z<=x)[j],(z>=x)[j],chosen[j])
    }
    // A v4bool can move between comparisons and selects of different widths.
    mixed := simd.select(z >= x,v4i32{1,2,3,4},v4i32{5,6,7,8})
    fmt.println(mixed[0],mixed[1],mixed[2],mixed[3])
    f := v8f32{16777216,1,-16777216,1,16777216,1,-16777216,1}
    fmt.println(simd.hadd(f),simd.dot(f,simd.broadcast(v8f32,1)))
}
"""
EDGE_OUTPUT = """4 1 1 -4 -4
-12 3 -12 3
false false false true false false 0
true false true false true false -inf
true true false false false true inf
true false false false true true -0
5 6 3 4
1 1
"""


def program():
    source = ['package main', 'use "fmt"', EXTRA]
    calls = []
    expected = []
    for n, elem in TYPES:
        ty = f"v{n}{elem}"
        floating = elem.startswith("f")
        limit = 1 << (int(elem[1:]) - 1)
        lo, hi = (-8, 12) if floating else (-limit, limit - 1)
        xs = [hi, lo, 3, 5, -8, 9, 1, -7] + list(range(-13, 11))
        ys = [2, -1, 3, -1, -2, 1, 2, 1] + list(range(24, 0, -1))

        def literal(values):
            return ty + "{" + ",".join(map(str, values[:n])) + "}"

        def narrow(v):
            return v if floating else (v + limit) % (2 * limit) - limit

        calls.append(f"    test_{ty}({literal(xs)},{literal(ys)})")
        source.append(f"""
fun test_{ty}(x {ty}, y {ty}) {{
    a := x + y
    b := x - y
    c := x * y
    d := x / y
    eq := x == y
    ne := x != y
    lt := x < y
    gt := x > y
    le := x <= y
    ge := x >= y
    low := simd.select(x < y,x,y)
    selected := simd.select(ge,x + y,x - y)
    both := (x - y) * (x + y)
    for i in 0..{n} {{
        fmt.println(a[i],b[i],c[i],d[i])
        fmt.println(eq[i],ne[i],lt[i],gt[i],le[i],ge[i])
        fmt.println(low[i],selected[i],both[i])
    }}
}}""")
        for x, y in zip(xs[:n], ys[:n]):
            div = (f"{x/y:g}" if floating else narrow(int(x/y)))
            expected.append(f"{narrow(x+y)} {narrow(x-y)} {narrow(x*y)} {div}")
            expected.append(" ".join(str(v).lower() for v in (x==y, x!=y, x<y, x>y, x<=y, x>=y)))
            expected.append(f"{min(x,y)} {narrow(x+y if x>=y else x-y)} {narrow((x-y)*(x+y))}")
    source.extend(["pub fun main() {", *calls, "    edges()", "}"])
    return "\n".join(source) + "\n", "\n".join(expected) + "\n" + EDGE_OUTPUT


# Encodings for a > b, a + b, a * b and selection in transform below.
# SSE2 uses two multiplies to implement wrapping byte and dword products.
ARM = {
    "i8":  (0x4E213400, 0x4E228421, 0x4E239C42),
    "i16": (0x4E613400, 0x4E628421, 0x4E639C42),
    "i32": (0x4EA13400, 0x4EA28421, 0x4EA39C42),
    "f32": (0x6EA1E400, 0x4E22D421, 0x6E23DC42),
    "f64": (0x6EE1E400, 0x4E62D421, 0x6E63DC42),
}
X86 = {
    "i8":  ("660f64c1", "660ffcca", "660fd5d3"),
    "i16": ("660f65c1", "660ffdca", "660fd5d3"),
    "i32": ("660f66c1", "660ffeca", "660ff4d3"),
    "f32": ("0fc2c801", "0f58ca", "0f59d3"),
    "f64": ("660fc2c801", "660f58ca", "660f59d3"),
}


def verify_objects(build, work):
    for lanes, elem in TYPES:
        ty = f"v{lanes}{elem}"
        parts = lanes * int(elem[1:]) // 128
        (work / "probe.run").write_text(f"""package probe
pub fun transform(a {ty}, b {ty}) {ty} {{
    return simd.select(a > b, a + b, a * b)
}}
""")
        for arch in ("aarch64", "x86_64"):
            obj = work / "probe.o"
            build("-c", "--target", f"{arch}-linux-gnu", "-o", obj, "probe.run")
            code, calls = kernel(obj)
            if arch == "aarch64":
                ops = [word.to_bytes(4, "little") for word in (*ARM[elem], 0x6E621C20)]
            else:
                ops = [bytes.fromhex(op) for op in (*X86[elem], "660fdfc2")]
            counts = [code.count(op) for op in ops]
            if counts != [parts] * len(ops) or calls.count(b"run_native_object_new") > 1:
                raise AssertionError(f"{arch} {ty}: expected {parts} parts, got {counts}, calls {calls}")
    print("PASS packed compare, add, multiply and select in 20 ARM64/x86-64 objects")


def verify(compiler, prefix, work, comparison=None):
    app, expected = program()
    (work / "app.run").write_text(app)
    env = dict(os.environ, PATH="")

    def build(*args):
        subprocess.run([compiler, "build", "--runtime-prefix", prefix, *args],
                       cwd=work, env=env, timeout=120, check=True, stdout=subprocess.DEVNULL)

    modes = ["packed", "scalar"]
    if comparison:
        modes.append("export")
    for mode in modes:
        exe = work / mode
        if mode == "export":
            compile_export(comparison, work / "packed.c", exe)
        else:
            flags = ["--scalar-simd"] if mode == "scalar" else ["--emit-c", work / "packed.c"]
            build(*flags, "-o", exe, "app.run")
        proc = subprocess.run([exe], cwd=work, env=env, text=True, capture_output=True, timeout=30)
        if proc.returncode or proc.stderr or proc.stdout != expected:
            diff = difflib.unified_diff(expected.splitlines(), proc.stdout.splitlines(), lineterm="")
            raise AssertionError(f"{mode} exit {proc.returncode} {proc.stderr}\n" + "\n".join(diff))
        print(f"PASS {mode} numeric SIMD, all 10 shapes, masks, evaluation order and IEEE comparisons")
    verify_objects(build, work)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT / "zig-out/bin/run")
    parser.add_argument("--runtime-prefix", type=Path)
    parser.add_argument("--comparison-prefix", type=Path, help="also run exported C against this C SDK")
    args = parser.parse_args()
    compiler = args.compiler.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        verify(compiler, (args.runtime_prefix or compiler.parent.parent).resolve(), Path(tmp),
               args.comparison_prefix.resolve() if args.comparison_prefix else None)
