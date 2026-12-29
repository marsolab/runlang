"""Exercise the installed compiler's packed and forced scalar SIMD paths."""

import argparse
import os
from pathlib import Path
import shutil
import signal
import struct
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[2]
KERNEL = """package probe

pub fun transform(a v4f32, b v4f32) v4f32 {
    return (a + b) * b
}
"""
APP = """package main
use "fmt"
use "os"

type Buffer struct { values []v4f32 }
fun (b @Buffer) view() []v4f32 { return b.values[..] }

fun show(v v4f32) { fmt.println(v[0], v[1], v[2], v[3]) }
fun pair(v v2f64) { fmt.println(v[0], v[1]) }

fun apply(dst []v4f32, a []v4f32, b []v4f32, i int) {
    dst[i] = (a[i] + b[i]) * b[i]
}

fun replace(a []v4f32) v4f32 {
    a[0] = a[1]
    return a[0]
}

fun next(calls &int) int {
    i := calls.*
    calls.* = i + 1
    return i
}

pub fun main() {
    x := v4f32{16,-12,3.5,-0.5}
    y := v4f32{4,-2,0.5,2}
    a := []v4f32{x,y}
    b := []v4f32{y,x}
    dst := []v4f32{y}
    args := os.args()
    if len(args) > 1 {
        if args[1] == "divide" {
            values := simd.broadcast(v8i32, 12)
            divisors := v8i32{1,2,3,4,5,6,7,0}
            fmt.println((values / divisors)[0])
        }
        if args[1] == "read" { apply(a, a, dst, 1) }
        if args[1] == "write" { apply(dst, a, b, 1) }
        if args[1] == "stale-read" or args[1] == "stale-write" {
            var owners = alloc([]v4f32, 1)
            owners = append(owners, x)
            old := owners[..]
            owners = append(owners, y)
            if args[1] == "stale-read" { apply(dst, old, b, 0) }
            else { apply(old, a, b, 0) }
        }
        if args[1] == "readonly" {
            buf := Buffer{values: dst}
            apply(buf.view(), a, b, 0)
        }
        return
    }

    show(x + y)
    show(x - y)
    show(x * y)
    show(x / y)
    show((x + y) * y)
    show((x - y) / (y + y))
    // The right-hand subtree exceeds the four vector registers.
    show(x + (y - (x + (x - y))))
    // Each addition rounds at f32 precision before subtracting.
    large := v4f32{16777216,16777216,16777216,16777216}
    show((large + v4f32{1,2,3,4}) - large)
    u := v2f64{-5.5,12}
    v := v2f64{0.5,-4}
    pair(u + v)
    pair(u - v)
    pair(u * v)
    pair(u / v)
    pair((u + v) * v)
    pair((u - v) / (v + v))
    pair(u + (v - (u + (u - v))))

    var calls = 0
    dst[0] = (a[next(&calls)] - a[next(&calls)]) * b[0]
    fmt.println(calls)
    show(dst[0])
    saved := a[0]
    apply(dst, a, b, 0)
    apply(a, a, b, 0)
    apply(b, a, b, 0)
    show(dst[0])
    show(a[0])
    show(b[0])
    show(saved)
    // The left operand must retain its value when replace mutates a[0].
    dst[0] = (a[0] - replace(a)) * a[0]
    show(dst[0])
}
"""
EXPECTED = """20 -14 4 1.5
12 -10 3 -2.5
64 24 1.75 -1
4 6 7 -0.25
80 28 2 3
1.5 2.5 3 -0.625
-8 8 -2.5 4.5
0 2 4 4
-5 8
-6 16
-2.75 -48
-11 -3
-2.5 -32
-6 -2
6.5 -20
2
48 20 1.5 -5
80 28 2 3
80 28 2 3
336 -52 1.25 10
16 -12 3.5 -0.5
304 -60 0.75 2
"""
BOUNDS = "run: slice index out of bounds (1 >= 1)\n"
STALE = "run: use-after-free detected (memory has been freed)\n"
READ_ONLY = "run: cannot mutate a read-only slice range\n"


def kernel(obj):
    """Read the sole Run function and its relocations, excluding generated ABI adapters."""
    data = obj.read_bytes()
    if data[:6] != b"\x7fELF\x02\x01":
        raise AssertionError(f"{obj}: expected little-endian ELF64")
    offset, = struct.unpack_from("<Q", data, 40)
    stride, count, names = struct.unpack_from("<HHH", data, 58)

    def section(index):
        start, size = struct.unpack_from("<QQ", data, offset + stride * index + 24)
        return data[start:start + size]

    strings = section(names)
    sections = {}
    for i in range(count):
        name, = struct.unpack_from("<I", data, offset + stride * i)
        sections[strings[name:strings.index(b"\0", name)]] = section(i)

    # ELF symbols in Run objects have no length. Use the following function's address.
    strings = sections[b".strtab"]
    symbols = []
    functions = {}
    for name, info, _, index, address, _ in struct.iter_unpack("<IBBHQQ", sections[b".symtab"]):
        symbols.append(strings[name:strings.index(b"\0", name)])
        if index and (info & 15) == 2:
            functions[symbols[-1]] = address
    start, = [pc for name, pc in functions.items() if name.startswith(b"run_local_")]
    text = sections[b".text"]
    end = min((pc for pc in functions.values() if pc > start), default=len(text))
    calls = [symbols[info >> 32] for pc, info, _ in struct.iter_unpack("<QQq", sections[b".rela.text"])
             if start <= pc < end]
    return text[start:end], calls


def verify_object(obj, arch, packed):
    text, calls = kernel(obj)
    if packed:
        # Only the returned value may need an object, never the temporary sum.
        if calls.count(b"run_native_object_new") > 1 or any(
            fn in calls for fn in (b"run_native_object_get", b"run_native_object_set")
        ):
            raise AssertionError(f"{obj}: unexpected per-lane calls or temporary allocations: {calls}")
    if arch == "aarch64":
        # fadd/fmul v0.4s, v0.4s, v1.4s
        words = [word for word, in struct.iter_unpack("<I", text)]
        counts = [words.count(op) for op in (0x4E21D400, 0x6E21DC00)]
    else:
        # addps/mulps xmm0, xmm1. Exclude SSE scalar and double prefixes.
        counts = [sum(text.startswith(op, i) and (i == 0 or text[i-1] not in (0x66, 0xF2, 0xF3))
                      for i in range(len(text))) for op in (b"\x0f\x58\xc1", b"\x0f\x59\xc1")]
    if not text or counts != ([1, 1] if packed else [0, 0]):
        raise AssertionError(f"{obj}: unexpected packed add/mul counts {counts}")


def verify(compiler, prefix, work):
    env = dict(os.environ, PATH="")
    (work / "app.run").write_text(APP)
    (work / "probe.run").write_text(KERNEL)
    for mode, flags in (("packed", []), ("scalar", ["--scalar-simd"])):
        def build(output, source, *args):
            command = [compiler, "build", "--runtime-prefix", prefix, *flags, *args, "-o", output, source]
            proc = subprocess.run(command, cwd=work, env=env, capture_output=True, text=True, timeout=90)
            if proc.returncode:
                raise AssertionError(f"{command}: {proc.stderr}")

        exe = work / mode
        build(exe, "app.run")
        for args, expected in (
            ([], (0, EXPECTED, "")),
            (["divide"], (-signal.SIGABRT, "", "run: division by zero\n")),
            (["read"], (-signal.SIGABRT, "", BOUNDS)),
            (["write"], (-signal.SIGABRT, "", BOUNDS)),
            (["stale-read"], (-signal.SIGABRT, "", STALE)),
            (["stale-write"], (-signal.SIGABRT, "", STALE)),
            (["readonly"], (-signal.SIGABRT, "", READ_ONLY)),
        ):
            proc = subprocess.run([exe, *args], cwd=work, env=env, capture_output=True, text=True, timeout=30)
            actual = (proc.returncode, proc.stdout, proc.stderr)
            if actual != expected:
                raise AssertionError(f"{mode} {args}: expected {expected!r}, got {actual!r}")
        for arch in ("aarch64", "x86_64"):
            obj = work / f"{mode}-{arch}.o"
            build(obj, "probe.run", "-c", "--target", f"{arch}-linux-gnu")
            verify_object(obj, arch, mode == "packed")
        print(f"PASS {mode} SIMD execution, slice traps and ARM64/x86-64 code generation")

    # The old SDK has no checked cell-address entry points. Its object
    # must match explicit scalar lowering even on a SIMD-capable host.
    old = work / "old-sdk"
    share = shutil.copytree(prefix / "share/run", old / "share/run")
    marker = share / "native-abi"
    marker.write_text(marker.read_text().replace("simd-cells-v1\n", ""))
    obj = work / "old-sdk.o"
    subprocess.run([compiler, "build", "--runtime-prefix", old, "--target", "x86_64-linux-gnu",
                    "-c", "-o", obj, "probe.run"], check=True, cwd=work, env=env,
                   capture_output=True, timeout=90)
    if obj.read_bytes() != (work / "scalar-x86_64.o").read_bytes():
        raise AssertionError("SDK without simd-cells-v1 did not use the scalar path")
    wasm = subprocess.run([compiler, "build", "--runtime-prefix", old, "--target", "wasm32-wasi",
                           "--wasm-simd", "-c", "-o", obj, "probe.run"], cwd=work, env=env,
                          capture_output=True, timeout=90)
    if wasm.returncode != 1 or b"requires an SDK with simd-cells-v1" not in wasm.stderr:
        raise AssertionError(f"explicit Wasm SIMD128 with old SDK: {wasm.stderr!r}")
    if obj.read_bytes() != (work / "scalar-x86_64.o").read_bytes():
        raise AssertionError("failed Wasm build replaced existing object")
    print("PASS scalar fallback and explicit Wasm SIMD diagnostic with previous SDK capabilities")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT / "zig-out/bin/run")
    parser.add_argument("--runtime-prefix", type=Path)
    args = parser.parse_args()
    compiler = args.compiler.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        verify(compiler, (args.runtime_prefix or compiler.parent.parent).resolve(), Path(tmp))
