"""Check bounded SIMD slice transfers with an installed Run compiler."""

import argparse
import os
from pathlib import Path
import signal
import subprocess
import tempfile

from ir import verify_graph


ROOT = Path(__file__).resolve().parents[2]
TYPES = ((4, "f32"), (8, "f32"), (2, "f64"), (4, "f64"), (4, "i32"),
         (8, "i32"), (8, "i16"), (16, "i16"), (16, "i8"), (32, "i8"))
STALE = "run: use-after-free detected (memory has been freed)\n"
READ_ONLY = "run: cannot mutate a read-only slice range\n"
CASES = (("", ""), ("stale-read", STALE), ("stale-write", STALE),
         ("stale-during-store", STALE), ("readonly", READ_ONLY))
HEADER = """package main
use "os"

type Buffer struct { values []i32 }
fun (b @Buffer) view() []i32 { return b.values[..] }

fun dest(xs []i32, calls &int) []i32 {
    if calls.* != 0 { os.exit(20) }
    calls.* = 1
    return xs
}

fun value(calls &int) v4i32 {
    if calls.* != 1 { os.exit(21) }
    calls.* = 2
    return v4i32{5,6,7,8}
}

fun probe() {
    xs := []i32{1,2,3}
    var calls = 0
    n := simd.storePartial(dest(xs,&calls),value(&calls))
    if calls != 2 or n != 3 or xs[0] != 5 or xs[2] != 7 { os.exit(22) }
    calls = 0
    x := simd.loadPartial(v4i32,dest(xs,&calls))
    if calls != 1 or x[0] != 5 or x[3] != 0 { os.exit(23) }
    calls = 0
    empty := alloc([]i32,0)
    if simd.storePartial(dest(empty,&calls),value(&calls)) != 0 or calls != 2 { os.exit(24) }
    b := Buffer{values: xs}
    y := simd.loadPartial(v4i32,b.view())
    if y[2] != 7 { os.exit(25) }
}

fun grow(b &Buffer) v4i32 {
    b.values = append(b.values,2)
    return v4i32{1,2,3,4}
}

fun trap(mode string) {
    if mode == "stale-during-store" {
        var b = Buffer{values: alloc([]i32,1)}
        b.values = append(b.values,1)
        simd.storePartial(b.values,grow(&b))
        return
    }
    var xs = alloc([]i32,1)
    xs = append(xs,1)
    old := xs[..]
    if mode == "readonly" {
        b := Buffer{values: xs}
        simd.storePartial(b.view(),v4i32{1,2,3,4})
        return
    }
    xs = append(xs,2)
    if mode == "stale-read" {
        v := simd.loadPartial(v4i32,old)
        if v[0] == 1 { os.exit(30) }
    } else { simd.storePartial(old,v4i32{1,2,3,4}) }
}
"""


def program():
    source = [HEADER]
    calls = []
    for lanes, elem in TYPES:
        vector = f"v{lanes}{elem}"
        length = 2 * lanes + 3
        data = ",".join(str(-i - 1) for i in range(length))
        sentinel = ",".join(["99"] * length)
        calls.append(f"    test_{vector}()")
        source.append(f"""
fun test_{vector}() {{
    src := []{elem}{{{data}}}
    dst := []{elem}{{{sentinel}}}
    for size in 0..{length - 1} {{
        end := size + 1
        var start = 1
        for {{
            remaining := end - start
            count := if remaining < {lanes} :: remaining else {lanes}
            x := simd.loadPartial({vector},src[start..end])
            for i in 0..{lanes} {{
                if i < count {{
                    if x[i] != src[start+i] {{ os.exit(10) }}
                }} else if x[i] != 0 {{ os.exit(11) }}
            }}
            n := simd.storePartial(dst[start..end],x)
            if n != count {{ os.exit(12) }}
            start = start + n
            if dst[0] != 99 or dst[start] != 99 {{ os.exit(13) }}
            if start == end {{ break }}
        }}
        for i in 1..end {{
            if dst[i] != src[i] {{ os.exit(14) }}
            dst[i] = 99
        }}
    }}
}}
""")
    source.append("""
pub fun main() {
    args := os.args()
    if len(args) > 1 {
        trap(args[1])
        return
    }
    probe()
""")
    return "".join(source) + "\n".join(calls) + "\n}\n"


def run_cases(exe):
    for mode, diagnostic in CASES:
        result = subprocess.run([exe] + ([mode] if mode else []), cwd=exe.parent,
                                capture_output=True, text=True, timeout=30)
        observed = result.returncode, result.stdout, result.stderr
        expected = (-signal.SIGABRT if diagnostic else 0), "", diagnostic
        if observed != expected:
            raise AssertionError(f"{exe.name} {mode}: expected {expected!r}, got {observed!r}")


def compile_export(comparison, source, exe):
    subprocess.run(["zig", "cc", "-I", comparison / "include/run", source,
                    comparison / "lib/librunrt.a", comparison / "lib/librunxev.a",
                    "-lpthread", "-o", exe], check=True, cwd=exe.parent, timeout=90)


def verify(compiler, prefix, work, comparison=None):
    def invoke(command, *args, error=None):
        cmd = [compiler, command, "--runtime-prefix", prefix, *args]
        result = subprocess.run(cmd, cwd=work, env=dict(os.environ, PATH=""),
                                capture_output=True, text=True, timeout=90)
        if result.returncode != int(error is not None) or (error and error not in result.stderr):
            raise AssertionError(f"{cmd}: status {result.returncode}, {result.stderr}")
        return result.stdout

    source = work / "partial.run"
    source.write_text(program())
    invoke("check", source)
    ir = invoke("ir", source)
    verify_graph(ir)
    for op in ("run_slice_get_mut", "run_simd_v4i32_set_lane", "run_simd_v4i32_get_lane"):
        if op not in ir:
            raise AssertionError(f"partial transfer IR is missing {op}")
    for mode, flags in (("packed", []), ("scalar", ["--scalar-simd"])):
        exe = work / mode
        invoke("build", *flags, "--emit-c", work / f"{mode}.c", "-o", exe, source)
        run_cases(exe)
        print(f"PASS {mode} SIMD partial transfers, all lengths, evaluation order and slice traps")

    if comparison:
        exe = work / "export"
        compile_export(comparison, work / "packed.c", exe)
        run_cases(exe)
        print("PASS exported C SIMD partial transfers")

    invalid = (
        ("simd.loadPartial(v4i32)", "wrong argument count"),
        ("simd.storePartial([]i32{1})", "wrong argument count"),
        ("simd.loadPartial(v4bool,[]bool{true})", "expects a numeric vector type"),
        ("simd.loadPartial(v4i32{1,2,3,4},[]i32{1})", "expects a numeric vector type"),
        ("simd.loadPartial(v4i32,[]f32{1})", "expects []i32"),
        ("simd.loadPartial(v4i32,[]int{1})", "expects []i32"),
        ("simd.storePartial([]i16{1},v4i32{1,2,3,4})", "expects []i32"),
        ("simd.storePartial([]bool{true},v4bool{true,true,true,true})", "expects a numeric vector"),
        ("simd.storePartial(b.values,v4i32{1,2,3,4})", "cannot store into a read-only slice"),
    )
    for body, reason in invalid:
        source.write_text("package main\ntype Buffer struct { values []i32 }\n"
                          "fun bad(b @Buffer) { " + body + " }\npub fun main() {}\n")
        invoke("check", "--no-color", source, error=reason)
    print(f"PASS {len(invalid)} invalid SIMD partial transfers")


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
