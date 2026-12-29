"""Check simd.map2 specialization, width selection and slice safety."""

import argparse
import os
from pathlib import Path
import platform
import shutil
import signal
import subprocess
import tempfile

from ir import verify_graph
from simd_partial import READ_ONLY, ROOT, STALE, compile_export
from simd_wasm import HOST


HEADER = """package main
use "fmt"
use "os"
use "simd"

type Buffer struct { data []i32 }
fun (b @Buffer) view() []i32 { return b.data[..] }
fun plus(x i32, y i32) i32 { return x + y }
fun rounded(x f32, y f32) f32 { return (x + y) - x }

fun ordered(xs []i32, calls &int, expected int) []i32 {
    if calls.* != expected { os.exit(20) }
    calls.* = expected + 1
    return xs
}

fun grow(b &Buffer) []i32 {
    b.data = append(b.data, 2)
    return b.data
}

fun traps(mode string) {
    // Force a full packed group and invalidate the next append's old storage.
    var b = Buffer{data: alloc([]i32, 33)}
    for i in 0..33 { b.data = append(b.data, 1) }
    if mode == "readonly" { simd.map2(b.view(), b.data, b.data, plus) }
    if mode == "stale-during-call" { simd.map2(b.data, b.data, grow(&b), plus) }
    old := b.data[..]
    b.data = append(b.data, 2)
    if mode == "stale-read" { simd.map2(b.data, b.data, old, plus) }
    if mode == "stale-write" { simd.map2(old, b.data, b.data, plus) }
}

fun aliases() {
    var v = alloc([]i32, 8194)
    var ones = alloc([]i32, 8193)
    for i in 0..8194 { v = append(v, i32(1)) }
    for i in 0..8193 { ones = append(ones, i32(1)) }
    // Reading the previous store must work even inside the first vector.
    for side in 0..2 {
        if side == 0 { simd.map2(v[1..], v, ones, plus) }
        else { simd.map2(v[1..], ones, v, plus) }
        for i in 0..8194 {
            if v[i] != i+1 { os.exit(30) }
        }
        if side == 0 { for i in 0..8194 { v[i] = 1 } }
    }
    simd.map2(v, v[1..], ones, plus)
    for i in 0..8193 {
        if v[i] != i+3 { os.exit(31) }
    }
    if v[8193] != 8194 { os.exit(32) }
    // The right source aliases the destination exactly. The left is read-only.
    b := Buffer{data: ones}
    var calls = 0
    n := simd.map2(ordered(v,&calls,0), ordered(b.view(),&calls,1), ordered(v,&calls,2), plus)
    if calls != 3 or n != 8193 { os.exit(33) }
    for i in 0..8193 {
        if v[i] != i+4 { os.exit(34) }
    }
    // Exercise several poll boundaries without any overlap.
    var dst = alloc([]i32, 8193)
    for i in 0..8193 { dst = append(dst, i32(0)) }
    if simd.map2(dst, v, ones, plus) != 8193 { os.exit(36) }
    for i in 0..8193 { if dst[i] != i+5 { os.exit(37) } }
    var empty []i32
    calls = 0
    zero := simd.map2(ordered(empty,&calls,0), ordered(v,&calls,1), ordered(v,&calls,2), plus)
    if zero != 0 or calls != 3 { os.exit(35) }
}

fun precision() {
    x := []f32{16777216,16777216,16777216,16777216,16777216,16777216,16777216,16777216,16777216}
    y := []f32{1,2,3,4,1,2,3,4,1}
    expected := []f32{0,2,4,4,0,2,4,4,0}
    simd.map2(x, x, y, rounded)
    for i in 0..9 { if x[i] != expected[i] { os.exit(40) } }
}
"""


def numeric_case(elem):
    """Generate exact expected lanes independently of Run scalar arithmetic."""
    bits = int(elem[1:])
    length = 2 * (256 // bits) + 1
    if elem.startswith("f"):
        # Powers of two keep every intermediate exactly representable.
        expr = "a / b - (b - a) * b"
        xs = [i - 7.5 for i in range(length)]
        ys = [(2, -4, 1, -2)[i % 4] for i in range(length)]
        want = [x/y - (y-x)*y for x, y in zip(xs, ys)]
    else:
        expr = "(a - b) * (a + b) + a"
        limit = 1 << (bits - 1)
        xs = [limit - 1 - i if i % 2 else i - limit for i in range(length)]
        ys = [17 - i for i in range(length)]
        want = [((x-y)*(x+y)+x+limit) % (2*limit) - limit for x, y in zip(xs, ys)]

    def literal(values):
        return f"[]{elem}" + "{" + ",".join(map(str, values)) + "}"

    return f"""
fun kernel_{elem}(a {elem}, b {elem}) {elem} {{ return {expr} }}
fun test_{elem}() {{
    x := {literal(xs)}
    y := {literal(ys)}
    expected := {literal(want)}
    dst := {literal([99] * (length+2))}
    for n in 0..{length+1} {{
        for side in 0..3 {{
            d := if side == 0 :: n else {length}
            a := if side == 1 :: n else {length}
            b := if side == 2 :: n else {length}
            count := simd.map2(dst[1..d+1], x[..a], y[..b], kernel_{elem})
            if count != n or dst[0] != 99 {{ os.exit(10) }}
            for i in 0..{length+1} {{
                if i < n {{
                    if dst[i+1] != expected[i] {{
                        fmt.println("{elem}", n, side, i, dst[i+1], expected[i])
                        os.exit(11)
                    }}
                }} else if dst[i+1] != 99 {{ os.exit(12) }}
                dst[i+1] = 99
            }}
        }}
    }}
}}
"""


def program():
    types = ("i8", "i16", "i32", "f32", "f64")
    cases = "".join(numeric_case(elem) for elem in types)
    calls = "".join(f"    test_{elem}()\n" for elem in types)
    return HEADER + cases + """
pub fun main() {
    args := os.args()
    if len(args) > 1 {
        traps(args[1])
        return
    }
    aliases()
    precision()
""" + calls + "    fmt.println(simd.preferredWidth())\n}\n"


def invalid_cases():
    signature = "simd.map2 kernel signature must be fun(i32, i32) i32"
    unsupported = "unsupported simd.map2 kernel expression"
    for expr, reason in (
        ("simd.preferredWidth(128)", "wrong argument count for simd.preferredWidth"),
        ("simd.map2(xs,xs,xs)", "wrong argument count for simd.map2"),
        ("simd.map2(1,xs,xs,plus)", "simd.map2 expects numeric slices"),
        ("simd.map2([]int{1},xs,xs,plus)", "simd.map2 expects numeric slices"),
        ("simd.map2([]bool{true},xs,xs,plus)", "simd.map2 expects numeric slices"),
        ("simd.map2(xs,[]i16{1},xs,plus)", "simd.map2 expects []i32"),
        ("simd.map2(xs,xs,[]f32{1},plus)", "simd.map2 expects []i32"),
        ("simd.map2(b.data,xs,xs,plus)", "cannot store into a read-only slice"),
        ("simd.map2(xs,xs,xs,fun(a i32,b i32) i32 { return a+b })", "simd.map2 requires a named function"),
        ("f := plus\n    simd.map2(xs,xs,xs,f)", "simd.map2 requires a named function"),
    ):
        yield "", expr, reason
    for kernel, reason in (
        ("(a i32) i32 { return a }", signature),
        ("(a i32,b i16) i32 { return a }", signature),
        ("(a i32,b i32) int { return 1 }", signature),
        ("(a i32,b i32) i32 { c := a+b\n return c }", "must have a single return expression"),
        ("(a i32,b i32) i32 { return a / b }", unsupported),
        ("(a i32,b i32) i32 { return a + 1 }", unsupported),
        ("(a i32,b i32) i32 { return a + offset }", unsupported),
        ("(a i32,b i32) i32 { return plus(a,b) }", unsupported),
        ("(a i32,b i32) i32 { return a+(a+(a+(a+b))) }", "needs more than four registers"),
    ):
        yield "fun kernel" + kernel, "simd.map2(xs,xs,xs,kernel)", reason


def execute(name, app, work, widths, node=None):
    cmd = [node, "--no-warnings", "--stack-size=4096", HOST, app] if node else [app]
    abort = 134 if node else -signal.SIGABRT
    for mode, diagnostic in (("", ""), ("readonly", READ_ONLY), ("stale-read", STALE),
                             ("stale-write", STALE), ("stale-during-call", STALE)):
        proc = subprocess.run(cmd + ([mode] if mode else []), cwd=work, text=True, capture_output=True, timeout=60)
        expected = [""] if mode else [f"{n}\n" for n in widths]
        if (proc.returncode != (abort if mode else 0) or proc.stdout not in expected or proc.stderr != diagnostic):
            raise AssertionError(f"{name} {mode}: expected output {expected}, stderr {diagnostic!r}, "
                                 f"got {proc.returncode}, {proc.stdout!r}, {proc.stderr!r}")
        if not mode:
            selected = int(proc.stdout)
    print(f"PASS {name} width {selected}, five element types, tails, aliases, rounding and slice traps", flush=True)
    return selected


def verify(compiler, prefix, work, comparison=None, wasm=False):
    def invoke(command, *args, error=None, sdk=prefix):
        cmd = [compiler, command, "--runtime-prefix", sdk, *args]
        result = subprocess.run(cmd, cwd=work, env=dict(os.environ, PATH=""),
                                capture_output=True, text=True, timeout=120)
        if result.returncode != int(error is not None) or (error and error not in result.stderr):
            raise AssertionError(f"{cmd}: expected {error}, got {result.returncode}, {result.stderr}")
        if not error and "unused function" in result.stderr:
            raise AssertionError(f"kernel reference was lost: {result.stderr}")
        return result.stdout

    source = work / "dispatch.run"
    source.write_text(program())
    invoke("check", source)
    verify_graph(invoke("ir", source))
    invalid_flags = (
        (["--simd-width=512"], "--simd-width must be 128 or 256"),
        (["--simd-width=128", "--simd-width=256"], "duplicate option --simd-width"),
        (["--scalar-simd", "--simd-width=128"], "--simd-width and --scalar-simd are mutually exclusive"),
    )
    for flags, error in invalid_flags:
        invoke("build", *flags, "-c", source, error=error)
    bad = work / "bad.run"
    obj = work / "bad.o"
    obj.write_bytes(b"unchanged")
    for declaration, expr, reason in invalid_cases():
        bad.write_text("package main\ntype Buffer struct { data []i32 }\nlet offset i32 = 2\n"
                       "fun plus(x i32, y i32) i32 { return x+y }\n" + declaration +
                       "\nfun bad(b @Buffer, xs []i32) {\n    " + expr + "\n}\npub fun main() {}\n")
        invoke("check", "--no-color", bad, error=reason)
        invoke("build", "-c", "-o", obj, bad, error=reason)
        if obj.read_bytes() != b"unchanged":
            raise AssertionError(f"invalid build changed existing object: {expr}")
    print("PASS simd.map2 IR, flag diagnostics and rejected inputs", flush=True)

    # The previous SDK supports fixed vectors, but has no word-slice borrows.
    old = work / "old-sdk"
    share = shutil.copytree(prefix / "share/run", old / "share/run")
    marker = share / "native-abi"
    marker.write_text(marker.read_text().replace("simd-map-v1\n", ""))
    scalar, fallback = work / "scalar.o", work / "fallback.o"
    invoke("build", "-c", "--scalar-simd", "-o", scalar, source)
    invoke("build", "-c", "-o", fallback, source, sdk=old)
    if scalar.read_bytes() != fallback.read_bytes():
        raise AssertionError("SDK without simd-map-v1 did not use the scalar path")
    print("PASS simd.map2 fallback with previous SDK capabilities", flush=True)

    widths = (128, 256) if platform.machine().lower() in ("x86_64", "amd64") else (128,)
    exported = work / "auto.c"
    app = work / "auto"
    invoke("build", "--emit-c", exported, "-o", app, source)
    auto = execute("auto", app, work, widths)
    for flag, width in (("--scalar-simd", 0), ("--simd-width=128", 128), ("--simd-width=256", auto)):
        app = work / f"width-{width}"
        invoke("build", flag, "-o", app, source)
        execute(flag, app, work, (width,))
    if comparison:
        app = work / "export"
        compile_export(comparison, exported, app)
        execute("C export", app, work, (0,))
    if wasm:
        node = shutil.which("node")
        if not node:
            raise RuntimeError("Node.js required for --wasm")
        for flags, width in (([], 0), (["--wasm-simd"], 128)):
            app = work / f"width-{width}.wasm"
            invoke("build", "--target", "wasm32-wasi", *flags, "-o", app, source)
            execute("WASI", app, work, (width,), node)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT / "zig-out/bin/run")
    parser.add_argument("--runtime-prefix", type=Path)
    parser.add_argument("--comparison-prefix", type=Path, help="also run exported C with this C SDK")
    parser.add_argument("--wasm", action="store_true", help="execute scalar and SIMD128 WASI modules with Node")
    args = parser.parse_args()
    compiler = args.compiler.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        verify(compiler, (args.runtime_prefix or compiler.parent.parent).resolve(), Path(tmp),
               args.comparison_prefix.resolve() if args.comparison_prefix else None, args.wasm)
