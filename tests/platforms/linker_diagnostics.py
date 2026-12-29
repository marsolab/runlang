#!/usr/bin/env python3
"""Reproduce the two `zig build test-linker` failures seen on Windows Arm64.

Run 51298092197 reported, with no stderr from either program:

  * `run-seed.exe build -c ... --emit-c-only run_mobile_trace_snapshot.inc`
    (and the descriptors snapshot) exiting with code 5, and
  * `zig-out/bin/run.exe link --target aarch64-linux-gnu -o test access.o data.o main.o`
    (clang objects) exiting with 0xC0000005.

The Zig that builds those two programs on the Arm64 runner is the x86-64 build,
so they may be x86-64 images executed under emulation; the installed compiler
that passes every other step is an Arm64 image. This script prints which, then
runs each failing command again under tests/platforms/crashinfo.py (second
chance exception, module, offset, instruction bytes) with stdout and stderr
captured, next to a control that is known to work. It never fails the job: the
output is the product.

  linker_diagnostics.py --cache .zig-cache --out-bin zig-out/bin --installed run-out [--clang CLANG]
"""
import argparse
import importlib.util
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
MACHINES = {0x8664: "x86-64", 0xAA64: "Arm64", 0x14C: "x86"}


def machine(path):
    """The PE machine type, so an emulated image is visible in the log."""
    try:
        with Path(path).open("rb") as image:
            data = image.read(4096)
        offset = struct.unpack_from("<I", data, 0x3C)[0]
        return MACHINES.get(struct.unpack_from("<H", data, offset + 4)[0], "unknown")
    except (OSError, struct.error):
        return "unreadable"


def show(title, command, cwd=None, crash=True):
    print(f"\n=== {title}\n$ {' '.join(map(str, command))}", flush=True)
    try:
        plain = subprocess.run(command, cwd=cwd, capture_output=True, text=True, errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"command failed: {error}")
        return -1
    print(f"exit status {plain.returncode} (0x{plain.returncode & 0xFFFFFFFF:08X})")
    if plain.stdout.strip():
        print("--- stdout\n" + plain.stdout[-3000:])
    if plain.stderr.strip():
        print("--- stderr\n" + plain.stderr[-3000:])
    if crash and plain.returncode:
        report = subprocess.run([sys.executable, str(ROOT / "tests/platforms/crashinfo.py"), *map(str, command)],
                                cwd=cwd, capture_output=True, text=True, errors="replace")
        print("--- crashinfo.py\n" + (report.stdout + report.stderr)[-4000:])
    return plain.returncode


def newest(pattern, cache):
    found = sorted(Path(cache).glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    return found[0] if found else None


def snapshots(seed, prefix, tmp):
    print("\n##### emit-c-only snapshots (comparison SDK seed)")
    for name in ("policy", "mobile_trace", "descriptors"):
        out = tmp / f"run_{name}_snapshot.inc"
        show(f"{name}.run{' (control, passes in CI)' if name == 'policy' else ''}",
             [seed, "build", "-c", "--runtime-prefix", prefix, "--unsafe-c-abi", "--emit-c-only", out,
              ROOT / "src/runtime" / f"{name}.run"])
        print(f"output written: {out.exists() and out.stat().st_size}")


def comparison_prefix(cache):
    # build.zig runtimeObjects uses a minimal SDK containing only the package
    # manifest and unsafe/memory. Prefer that exact input to the installed SDK.
    for manifest in Path(cache).glob("o/*/share/run/stdlib/packages.txt"):
        if (manifest.parent / "unsafe/memory").is_dir() and not (manifest.parent / "fmt").exists():
            return manifest.parents[3].resolve()
    return None


def tls_link(compilers, clang, tmp, target):
    spec = importlib.util.spec_from_file_location("tls_run", ROOT / "tests/linker/tls/run.py")
    tls = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tls)
    # Every TLS model uses the same command and object names in the traceback.
    # Rebuild all clang variants so the failing one is identified by its flags.
    cases = [("zig", ["zig", "cc", "-target", target], "-fPIE", "local-exec")]
    if clang:
        cases.extend(("clang", [clang, f"--target={target}"], pic, model)
                     for model in tls.MODELS for pic in ("-fPIE", "-fPIC"))
    else:
        print("no clang on PATH; skipping the clang objects")
    for name, cc, pic, model in cases:
        folder = tmp / f"{target}-{name}-{pic}-{model}"
        folder.mkdir()
        try:
            tls.compile_objects(folder, cc, [pic, "-ftls-model=" + model])
        except (OSError, subprocess.CalledProcessError) as error:
            print(f"could not compile the {name} {pic} {model} objects: {error}")
            continue
        for label, compiler in compilers:
            (folder / "test").unlink(missing_ok=True)
            show(f"{label} links the {name} {pic} {model} {target} objects",
                 [compiler, "link", "--target", target, "-o", "test", "access.o", "data.o", "main.o"],
                 cwd=folder)


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--cache", default=".zig-cache")
    cli.add_argument("--out-bin", default="zig-out/bin")
    cli.add_argument("--installed", default="run-out")
    cli.add_argument("--clang", default=shutil.which("clang"))
    args = cli.parse_args()
    installed = Path(args.installed).resolve()
    built = Path(args.out_bin).resolve() / "run.exe"
    seed = newest("o/*/run-seed.exe", args.cache)
    print("##### images (a mismatch with the host architecture means emulation)")
    for label, path in (("zig-built run-seed.exe", seed), ("zig-built run.exe", built),
                        ("installed run.exe", installed / "bin/run.exe"),
                        ("installed run-seed.exe", installed / "bin/run-seed.exe"),
                        ("zig", shutil.which("zig"))):
        print(f"{label}: {machine(path) if path else 'not found'} {path or ''}")
    with tempfile.TemporaryDirectory() as temp:
        tmp = Path(temp)
        if seed:
            prefix = comparison_prefix(args.cache)
            if prefix is None:
                print("comparison SDK missing, using installed prefix")
            snapshots(seed.resolve(), prefix or installed, tmp)
        else:
            print("no zig-built run-seed.exe in the cache; the comparison SDK was not reached")
        compilers = [("installed run.exe", installed / "bin/run.exe")]
        if built.exists():
            compilers.insert(0, ("zig-built run.exe", built))
        # Runs 51298092197 and 52231113756 failed on different Linux targets.
        for target in ("aarch64-linux-gnu", "x86_64-linux-gnu"):
            tls_link(compilers, args.clang, tmp, target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
