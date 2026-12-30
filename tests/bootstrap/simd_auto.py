"""Check ordinary slice loops against scalar semantics and inspect packed machine code."""

import argparse
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile

from simd_codegen import READ_ONLY, ROOT, STALE, kernel, verify_object
from simd_wasm import HOST


APP = """package main
use "fmt"
use "os"

fun add(dst []i32, a []i32, b []i32) {
    for i in 0..len(dst) { dst[i] = a[i] + b[i] }
}
fun limited(dst []i32, a []i32, b []i32, count int) {
    for i in 0..count { dst[i] = a[i] + b[i] }
}
fun transform(dst []i32, a []i32, b []i32) {
    for i in 0..len(dst) { dst[i] = (a[i] + b[i]) * b[i] }
}
fun weighted(dst []f32, a []f32, b []f32) {
    for i in 0..len(dst) { dst[i] = (a[i] + b[i]) * b[i] }
}
fun rounded(dst []f32, a []f32, b []f32) {
    for i in 0..len(dst) { dst[i] = (a[i] + b[i]) - a[i] }
}

fun promoted(dst []f32, a []f32, b []f32) {
    for i in 0..len(dst) { dst[i] = ((a[i] + b[i]) + b[i]) - a[i] }
}

fun reductions(x []i32, n int) {
    var total i32 = 2147483640
    var low i32 = 30
    var high i32 = -30
    for i in 0..n { total = total + x[i] }
    for i in 0..n { if x[i] < low { low = x[i] } }
    for i in 0..n { if high < x[i] { high = x[i] } }
    var sumRef = 2147483640
    var minRef = 30
    var maxRef = -30
    for i in 0..n {
        sumRef = sumRef + x[i]
        if x[i] < minRef { minRef = x[i] }
        if x[i] > maxRef { maxRef = x[i] }
    }
    if total != i32(sumRef) or low != minRef or high != maxRef { os.exit(41) }
}

fun scale(x []i32, factor i32) {
    for i in 0..len(x) { x[i] = x[i] * factor + 13 }
}

fun splats() {
    var a = alloc([]i8, 65)
    var b = alloc([]i16, 65)
    var c = alloc([]f32, 65)
    var d = alloc([]f64, 65)
    for i in 0..65 {
        a = append(a, i8(i))
        b = append(b, i16(i))
        c = append(c, f32(i))
        d = append(d, f64(i))
    }
    let factor f32 = 0.25
    for i in 0..65 { a[i] = -5 * a[i] }
    for i in 0..65 { b[i] = b[i] * 1025 }
    for i in 0..65 { c[i] = c[i] * factor }
    for i in 0..65 { d[i] = d[i] / 2.0 }
    for i in 0..65 {
        if a[i] != i8(-5*i) or b[i] != i16(i*1025) { os.exit(42) }
        if c[i] != f32(i)*factor or d[i] != f64(i)/2.0 { os.exit(43) }
    }
}

fun lengths() {
    var x = alloc([]i32, 2051)
    var y = alloc([]i32, 2051)
    var out = alloc([]i32, 2053)
    for i in 0..2051 {
        x = append(x, i32(i-1000))
        y = append(y, i32(i%13-6))
    }
    for i in 0..2053 { out = append(out, 99999) }
    for n in []int{0,1,3,4,5,7,8,9,31,32,33,1023,1024,1025,2051} {
        reductions(x, n)
        transform(out[1..n+1], x, y)
        if out[0] != 99999 or out[n+1] != 99999 { os.exit(10) }
        for i in 0..n {
            a := i-1000
            b := i%13-6
            if out[i+1] != (a+b)*b { os.exit(11) }
        }
    }
    scale(x, -11)
    for i in 0..len(x) { if x[i] != (i-1000)*-11+13 { os.exit(44) } }
    x[32] = -2147483648
    x[1027] = 2147483647
    reductions(x, len(x))
    left := []i32{2147483647,2147483647,2147483647,2147483647,2147483647,2147483647,2147483647,2147483647,2147483647}
    right := []i32{1,1,1,1,1,1,1,1,1}
    add(left, left, right)
    for i in 0..9 { if left[i] != -2147483648 { os.exit(12) } }
    f := []f32{16777216,16777216,16777216,16777216,16777216,16777216,16777216,16777216,16777216}
    // With odd weights a single rounding after the multiply gives different answers.
    weights := []f32{1,3,5,7,1,3,5,7,3}
    products := []f32{16777216,50331660,83886096,117440568,16777216,50331660,83886096,117440568,50331660}
    weighted(weights, f, weights)
    for i in 0..9 { if weights[i] != products[i] { os.exit(14) } }
    // The scalar expression promotes the second addition. Rounding it
    // to f32 as an explicit simd.map2 kernel would produce zero instead.
    promoted(weights, f, []f32{1,1,1,1,1,1,1,1,1})
    for i in 0..9 { if weights[i] != 1 { os.exit(15) } }
    expected := []f32{0,2,4,4,0,2,4,4,0}
    rounded(f, f, []f32{1,2,3,4,1,2,3,4,1})
    for i in 0..9 { if f[i] != expected[i] { os.exit(13) } }
}

fun aliases() {
    var v = alloc([]i32, 1026)
    var ones = alloc([]i32, 1025)
    for i in 0..1026 { v = append(v, 1) }
    for i in 0..1025 { ones = append(ones, 1) }
    for side in 0..2 {
        for i in 0..1026 { v[i] = 1 }
        if side == 0 { add(v[1..], v, ones) }
        else { add(v[1..], ones, v) }
        for i in 0..1026 { if v[i] != i+1 { os.exit(20) } }
    }
    add(v[..1025], v[1..], ones)
    for i in 0..1025 { if v[i] != i+3 { os.exit(21) } }
    add(ones, v, ones)
    for i in 0..1025 { if ones[i] != i+4 { os.exit(22) } }
    // A dependency nine lanes apart crosses a group even at 256 bits.
    for i in 0..1026 { v[i] = 1 }
    for i in 0..1025 { ones[i] = 1 }
    add(v[9..], v, ones)
    for i in 0..1026 { if v[i] != i/9+1 { os.exit(23) } }
}

fun next(n &int) i32 {
    n.* = n.* + 1
    return i32(n.*)
}

fun dependencies(dst []i32, a []i32) {
    var calls = 0
    for i in 0..len(dst) { dst[i] = a[i] + next(&calls) }
    if calls != len(dst) { os.exit(30) }
    for i in 0..len(dst) { if dst[i] != i+2 { os.exit(31) } }
    for i in 1..len(dst) { dst[i] = dst[i-1] + a[i] + a[i] }
    for i in 0..len(dst) { if dst[i] != 2*i+2 { os.exit(32) } }
}

type Buffer struct { data []i32 }
fun (b @Buffer) view() []i32 { return b.data[..] }

pub fun main() {
    var b = Buffer{data: alloc([]i32, 33)}
    var x = alloc([]i32, 33)
    for i in 0..33 {
        b.data = append(b.data, 1)
        x = append(x, 1)
    }
    old := b.data[..]
    b.data = append(b.data, 1)
    var empty []i32
    args := os.args()
    if len(args) > 1 {
        mode := args[1]
        if mode == "short-sum" { reductions(x, 34) }
        if mode == "short-left" { add(x, b.data[..17], b.data) }
        if mode == "short-right" { add(x, b.data, b.data[..32]) }
        if mode == "short-dst" { limited(x[..16], b.data, x, 32) }
        if mode == "stale-read" { add(x, old, b.data) }
        if mode == "stale-write" { add(old, x, b.data) }
        // At index zero, both reads precede the store. A later short
        // input must not hide a failure to write the very first element.
        if mode == "first-read" { add(b.view(), empty, x) }
        if mode == "first-write" { add(b.view(), x, x[..1]) }
        os.exit(40)
    }
    add(empty, old, old)
    limited(old, old, old, -1)
    limited(x, b.data, x, 17)
    for i in 0..33 {
        wanted := if i < 17 :: 2 else 1
        if x[i] != wanted { os.exit(16) }
    }
    lengths()
    splats()
    aliases()
    dependencies(x, b.data)
    fmt.println("ok")
}
"""


def execute(cmd, work, wasm):
    cases = {
        "": "",
        "short-sum": "run: slice index out of bounds (33 >= 33)\n",
        "short-left": "run: slice index out of bounds (17 >= 17)\n",
        "short-right": "run: slice index out of bounds (32 >= 32)\n",
        "short-dst": "run: slice index out of bounds (16 >= 16)\n",
        "stale-read": STALE,
        "stale-write": STALE,
        "first-read": "run: slice index out of bounds (0 >= 0)\n",
        "first-write": READ_ONLY,
    }
    abort = 134 if wasm else -signal.SIGABRT
    for mode, error in cases.items():
        result = subprocess.run([*cmd, *([mode] if mode else [])], cwd=work,
                                text=True, capture_output=True, timeout=60)
        expected = (abort, "", error) if error else (0, "ok\n", "")
        actual = (result.returncode, result.stdout, result.stderr)
        if actual != expected:
            raise AssertionError((cmd, mode, expected, actual))


def verify_objects(build, work):
    for elem, expr in (("i32", "a[i] + b[i]"), ("f32", "(a[i] + b[i]) * b[i]")):
        (work / "probe.run").write_text(f"""package probe
pub fun apply(dst []{elem}, a []{elem}, b []{elem}) {{
    for i in 0..len(dst) {{ dst[i] = {expr} }}
}}
""")
        for arch in ("aarch64", "x86_64"):
            for flags in ([], ["--scalar-simd"], ["--simd-width=128"]):
                obj = work / "probe.o"
                build("probe.run", obj, "-c", "--target", f"{arch}-linux-gnu", *flags)
                code, calls = kernel(obj)
                packed = "--scalar-simd" not in flags
                wide = arch == "x86_64" and not flags
                if elem == "f32":
                    # Distinguish packed add/multiply from scalar tail instructions.
                    verify_object(obj, arch, packed)
                    avx = ("c5fc58c1", "c5fc59c1")
                else:
                    add = "0084a14e" if arch == "aarch64" else "660ffec1"
                    if code.count(bytes.fromhex(add)) != int(packed):
                        raise AssertionError((arch, flags, "unexpected packed integer add", calls))
                    avx = ("c5fdfec1",)
                if arch == "x86_64" and any(code.count(bytes.fromhex(op)) != int(wide) for op in avx):
                    raise AssertionError((elem, flags, "unexpected AVX2 operations", calls))
                if (b"run_native_simd_words" in calls) != packed or calls.count(b"run_native_simd_avx2") != int(wide):
                    raise AssertionError((arch, elem, flags, "unexpected SIMD helpers", calls))
        print(f"PASS {elem} ordinary loop code generation on ARM64 and x86-64")


def verify(compiler, prefix, work, wasm, qemu):
    def build(src, output, *flags):
        result = subprocess.run([compiler, "build", "--runtime-prefix", prefix, *flags, "-o", output, src],
                                cwd=work, env=dict(os.environ, PATH=""), timeout=120, text=True,
                                capture_output=True)
        if result.returncode:
            raise AssertionError(result.stderr)
        if "--report-simd" not in flags and "SIMD:" in result.stderr:
            raise AssertionError("unexpected SIMD diagnostic")
        return result.stderr

    (work / "app.run").write_text(APP)
    for mode, flags in (("scalar", ["--scalar-simd"]), ("auto", [])):
        app = work / "app"
        report = build("app.run", app, "--report-simd", *flags)
        if mode == "auto":
            for expected in ("i32 sum", "i32 min", "i32 max", "i8 map", "i16 map", "i32 map", "f32 map", "f64 map"):
                if "SIMD: vectorized " + expected not in report:
                    raise AssertionError((expected, report))
            for expected in ("preserve promoted f32", "range must start at zero", "side effects"):
                if expected not in report:
                    raise AssertionError((expected, report))
        elif "SIMD: vectorized" in report or "SIMD: scalar" not in report:
            raise AssertionError(report)
        execute([app], work, False)
        print(f"PASS {mode} loops, tails, aliases, dependencies, rounding and traps")
    if wasm:
        node = shutil.which("node")
        if not node:
            raise RuntimeError("Node.js required for --wasm")
        app = work / "app.wasm"
        build("app.run", app, "--target", "wasm32-wasi", "--wasm-simd")
        execute([node, "--no-warnings", "--stack-size=4096", HOST, app], work, True)
        print("PASS WASI SIMD128 ordinary loops")
    if qemu:
        app = work / "linux"
        build("app.run", app, "--target", "x86_64-linux-gnu")
        for cpu in ("Nehalem", "max"):
            result = subprocess.run([qemu, "-cpu", cpu, app], cwd=work, capture_output=True,
                                    text=True, timeout=90)
            if result.returncode or result.stdout != "ok\n":
                raise AssertionError((cpu, result.returncode, result.stdout, result.stderr))
            print(f"PASS ordinary loops, broadcasts and reductions on {cpu}")
    verify_objects(build, work)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT / "zig-out/bin/run")
    parser.add_argument("--runtime-prefix", type=Path)
    parser.add_argument("--wasm", action="store_true")
    parser.add_argument("--qemu", help="qemu-x86_64 on Linux with x86-64 glibc")
    args = parser.parse_args()
    compiler = args.compiler.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        verify(compiler, (args.runtime_prefix or compiler.parent.parent).resolve(), Path(tmp), args.wasm, args.qemu)
