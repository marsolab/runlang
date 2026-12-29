"""Inspect portable kernel variants and exercise one Linux binary on several CPUs."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from simd_codegen import ROOT, kernel
from simd_dispatch import program


PROBE = """package probe
fun transform(x f32, y f32) f32 { return (x + y) * y }
pub fun apply(dst []f32, a []f32, b []f32) int {
    return simd.map2(dst, a, b, transform)
}
"""


def verify(compiler, prefix, work, qemu):
    def build(source, output, arch, *flags):
        subprocess.run([compiler, "build", "--runtime-prefix", prefix, "--target", f"{arch}-linux-gnu",
                        *flags, "-o", output, source], cwd=work, env=dict(os.environ, PATH=""),
                       check=True, timeout=120, stdout=subprocess.DEVNULL)

    probe = work / "probe.run"
    probe.write_text(PROBE)
    for arch in ("aarch64", "x86_64"):
        for flags in ([], ["--scalar-simd"], ["--simd-width=128"], ["--simd-width=256"]):
            obj = work / "probe.o"
            build(probe, obj, arch, "-c", *flags)
            text, calls = kernel(obj)
            packed = "--scalar-simd" not in flags
            wide = packed and arch == "x86_64" and "--simd-width=128" not in flags
            # Packed f32 add and multiply in each variant, plus vzeroupper
            # before leaving the wide loop. Scalar instructions use other encodings.
            if arch == "aarch64":
                ops = ("00d4214e", "00dc216e")
            else:
                ops = ("0f58c1", "0f59c1")
            counts = [text.count(bytes.fromhex(op)) for op in ops]
            if arch == "x86_64":
                # ADDSS/MULSS have the same opcode after a mandatory F3 prefix.
                counts = [n - text.count(bytes.fromhex("f3" + op)) for n, op in zip(counts, ops)]
            if counts != [int(packed)] * 2:
                raise AssertionError((arch, flags, "128-bit operations", counts))
            if arch == "x86_64":
                avx = [text.count(bytes.fromhex(op)) for op in ("c5fc58c1", "c5fc59c1", "c5f877")]
                if avx != [int(wide)] * 3:
                    raise AssertionError((arch, flags, "AVX2 operations", avx))
            query = b"run_native_simd_avx2"
            borrow = b"run_native_simd_words"
            if calls.count(query) != int(wide) or calls.count(borrow) != 3 * (packed + wide):
                raise AssertionError((arch, flags, calls))
            if wide and calls.index(query) > calls.index(b"run_loop_poll"):
                raise AssertionError("CPU detection must precede both loops")
        print(f"PASS {arch} variant selection and packed code")

    if qemu:
        app = work / "dispatch"
        src = work / "dispatch.run"
        src.write_text(program())
        build(src, app, "x86_64")
        for cpu, width in (("Nehalem", 128), ("max,-avx2", 128), ("max,-xsave", 128), ("max", 256)):
            result = subprocess.run([qemu, "-cpu", cpu, app], cwd=work, capture_output=True,
                                    text=True, timeout=90)
            if result.returncode or result.stdout != f"{width}\n":
                raise AssertionError((cpu, result.returncode, result.stdout, result.stderr))
            print(f"PASS same executable on {cpu}, selected {width} bits")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT / "zig-out/bin/run")
    parser.add_argument("--runtime-prefix", type=Path)
    parser.add_argument("--qemu", help="qemu-x86_64 on Linux with an x86-64 glibc runtime")
    args = parser.parse_args()
    compiler = args.compiler.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        verify(compiler, (args.runtime_prefix or compiler.parent.parent).resolve(), Path(tmp), args.qemu)
