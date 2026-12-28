#!/usr/bin/env python3
"""Run each `asm` operation in its own tiny program and report which ones crash.

  probe_asm.py --compiler run-out/bin/run --prefix run-out [--target T]

Used to localize an illegal-instruction crash of tests/native_codegen/runtime/
processor.run (Windows Arm64, run 51284393380) to one operation. Informational:
the exit status is 0 unless a program fails to build.
"""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

from common import EXE, host_target
from source_bootstrap import run

OPS = {
    "prefetch": "asm.prefetch(&b)",
    "storeFence": "asm.storeFence()",
    "loadFence": "asm.loadFence()",
    "fence": "asm.fence()",
    "flushCacheLine": "asm.flushCacheLine(&b)",
    "cacheLineSize": "fmt.println(asm.cacheLineSize())",
    "hasNeon": "fmt.println(asm.hasNeon())",
    "builtinHasNeon": "fmt.println(__builtin_has_neon())",
    "hasSve": "fmt.println(asm.hasSve())",
    "hasAvx": "fmt.println(asm.hasAvx())",
    "hasSse42": "fmt.println(asm.hasSse42())",
    "cpuHasFeature": 'fmt.println(__builtin_cpu_has_feature("unknown"))',
}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--compiler", required=True, type=Path)
    cli.add_argument("--prefix", required=True, type=Path)
    cli.add_argument("--target", default=host_target())
    args = cli.parse_args()
    bad = 0
    with tempfile.TemporaryDirectory(prefix="run-asm-") as tmp:
        root = Path(tmp).resolve()
        for name, op in OPS.items():
            source = root / f"{name}.run"
            source.write_text(f'package main\n\nuse "asm"\nuse "fmt"\n\npub fun main() {{\n    b := byte(9)\n    {op}\n    fmt.println("done", int(b))\n}}\n')
            exe = root / (name + EXE)
            try:
                run(root, args.compiler.resolve(), "build", "--runtime-prefix", args.prefix.resolve(),
                    "--target", args.target, "-o", exe, source)
            except AssertionError as err:
                print(f"{name:16} BUILD FAILED {str(err)[-200:]}")
                bad += 1
                continue
            proc = subprocess.run([exe], capture_output=True, timeout=60, cwd=root)
            out = proc.stdout.decode(errors="replace").replace("\r\n", "\n").replace("\n", " | ")
            print(f"{name:16} exit {proc.returncode & 0xffffffff:#010x}  {out}", flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
