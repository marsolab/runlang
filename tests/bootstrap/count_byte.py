"""Exercise bytes.countByte as an ordinary installed SDK client."""
import argparse
import os
from pathlib import Path
import signal
import shutil
import subprocess
import tempfile

from simd_partial import ROOT, STALE, compile_export
from simd_wasm import HOST

SOURCE = """package main
use "bytes"
use "fmt"
use "os"

type Buffer struct { data []byte }
fun (b @Buffer) window() []byte { return b.data[..] }
fun grow(b &Buffer) byte {
    b.data = append(b.data, 1)
    return 1
}
fun countByte(data []byte, value byte) int { return 9000 + int(value) }
fun traps(mode string) {
    b := Buffer{data: alloc([]byte, 65)}
    for i in 0..65 { b.data = append(b.data, 1) }
    if mode == "during" { fmt.println(bytes.countByte(b.data, grow(&b))) }
    old := b.data[..]
    b.data = append(b.data, 2)
    if mode == "stale" { fmt.println(bytes.countByte(old, 1)) }
    if mode == "range" { fmt.println(bytes.countByte(b.data[1..90], 1)) }
}
pub fun main() {
    var empty []byte
    if bytes.countByte(empty, 0) != 0 { os.exit(10) }
    if bytes.countByte("aaaabaaa", 'a') != 7 { os.exit(13) }
    args := os.args()
    if len(args) > 1 {
        traps(args[1])
        return
    }
    b := Buffer{data: alloc([]byte, 100100)}
    for i in 0..100100 { b.data = append(b.data, byte(255)) }
    fmt.println(countByte(b.data, 34), bytes.countByte(b.window(), 255))
    data := b.window()
    for i in 0..31 {
        for n in []int{0, 1, 7, 8, 15, 16, 31, 32, 63, 64, 65, 127, 128, 129, 255, 256, 257, 4095, 4096, 4097, 16319, 16320, 16321, 32639, 32640, 32641, 32767, 32768, 32769, 99999} {
            start := i % 31
            if bytes.countByte(data[start..start+n], 255) != n { os.exit(11) }
            if bytes.countByte(data[start..start+n], 254) != 0 { os.exit(12) }
        }
    }
    for i in 0..100100 { b.data[i] = byte((i * 47 + 3) % 256) }
    for i in 0..256 { fmt.println(bytes.countByte(b.data[i..100000+i%19], byte(i))) }
    fmt.println(bytes.countByte([]byte{0,1,0,1,0,0,0,1,1}, 0))
}
"""


def expected():
    data = bytes((i * 47 + 3) % 256 for i in range(100100))
    counts = [str(data[i:100000 + i % 19].count(i)) for i in range(256)]
    return "9034 100100\n" + "\n".join(counts) + "\n5\n"


def execute(cmd, work, name):
    for mode in ("", "stale", "during", "range"):
        p = subprocess.run([*cmd, *([mode] if mode else [])], cwd=work, text=True,
                           capture_output=True, timeout=120)
        if mode:
            assert p.returncode in (-signal.SIGABRT, 134, 3), (name, mode, p)
            diagnostic = "slice range out of bounds" if mode == "range" else STALE.strip()
            assert diagnostic in p.stderr, (name, mode, p.stderr)
        elif p.returncode or p.stderr or p.stdout != expected():
            raise AssertionError((name, p.returncode, p.stderr, p.stdout[:150]))
    print("PASS", name, flush=True)


def verify(args, work):
    source = work / "scan.run"
    source.write_text(SOURCE)
    prefix = args.runtime_prefix or args.compiler.parent.parent
    env = dict(os.environ, PATH="", RUN_CACHE_DIR=str(work / "cache"))

    def compile_run(*params, sdk=prefix):
        p = subprocess.run([args.compiler, "build", "--runtime-prefix", sdk, *params, source],
                           cwd=work, env=env, capture_output=True, text=True, timeout=240)
        if p.returncode:
            raise AssertionError((p.args, p.stderr))

    for flags, mode in [([], "native"), (["--scalar-simd"], "scalar")]:
        app = work / (mode + ".exe")
        compile_run(*flags, "-o", app)
        execute([app], work, mode)
    for arch, vector in [("aarch64", bytes.fromhex("848c306e")), ("x86_64", bytes.fromhex("660f74e8"))]:
        for packed in (False, True):
            obj = work / f"{arch}.o"
            flags = [] if packed else ["--scalar-simd"]
            compile_run("-c", "--target", arch + "-linux-gnu", *flags, "-o", obj)
            data = obj.read_bytes()
            assert (vector in data) == packed, (arch, packed)
            assert b"run_native_slice_byte_window" in data
            assert b"run_rtcore__countByte" in data
        print("PASS", arch, "object", flush=True)
    old = work / "old"
    shutil.copytree(prefix / "share/run", old / "share/run")
    marker = old / "share/run/native-abi"
    marker.write_text(marker.read_text().replace("byte-count-v1\n", ""))
    obj = work / "old.o"
    compile_run("-c", "-o", obj, sdk=old)
    assert b"run_native_slice_byte_window" not in obj.read_bytes()
    fallback = work / "fallback.exe"
    compile_run("-o", fallback, sdk=old)
    execute([fallback], work, "SDK fallback")
    if args.wasm:
        for flags, mode in [([], "wasi"), (["--wasm-simd"], "simd128")]:
            app = work / (mode + ".wasm")
            compile_run("--target", "wasm32-wasi", *flags, "-o", app)
            assert (bytes.fromhex("fd0ffd23fd64") in app.read_bytes()) == bool(flags)
            execute(["node", "--no-warnings", "--stack-size=4096", HOST, app], work, mode)
    if args.comparison_prefix:
        c = work / "export.c"
        exe = work / "export.exe"
        compile_run("--emit-c-only", c)
        compile_export(args.comparison_prefix, c, exe)
        execute([exe], work, "C export")
        # The independent Zig reader lowers count_bytes to the scalar call.
        # Exercise the module reader as well as the portable source export.
        driver = args.comparison_prefix / "bin" / ("run.exe" if os.name == "nt" else "run")
        reference = work / "reference.exe"
        subprocess.run([driver, "build", "--backend=native", "--runtime-prefix",
                        args.comparison_prefix, "-o", reference, source],
                       cwd=work, env=env, check=True, timeout=300)
        execute([reference], work, "reference")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT / "zig-out/bin/run")
    parser.add_argument("--runtime-prefix", type=Path)
    parser.add_argument("--comparison-prefix", type=Path)
    parser.add_argument("--wasm", action="store_true")
    options = parser.parse_args()
    options.compiler = options.compiler.resolve()
    if options.runtime_prefix:
        options.runtime_prefix = options.runtime_prefix.resolve()
    if options.comparison_prefix:
        options.comparison_prefix = options.comparison_prefix.resolve()
    with tempfile.TemporaryDirectory() as directory:
        verify(options, Path(directory))
