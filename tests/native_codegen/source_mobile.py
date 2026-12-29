#!/usr/bin/env python3
"""Link Run mobile objects and libraries against independent platform clients.

With --bionic-sdk, 64-bit Android programs run twice: normally and with
Bionic's GWP-ASan sampling every allocation. On x86-64 an NDK control first
shows that freeing sampled memory from an mmap'd stack on the main thread
faults in android_unsafe_frame_pointer_chase. Run must not fault there.
"""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from matrix import IOS, ANDROID
from source_cases import programs
from matrix_bionic import GUESTS, run as run32
from matrix_bionic64 import run as run64
from source_bootstrap import HERE, ROOT, run

from mobile_reference import android_flags, ios_flags


def check(compiler, prefix, folder, target, sdk, source):
    folder.mkdir()
    flags = ["--runtime-prefix", prefix, "--target", target]
    if target in IOS:
        compiler_flags, ext, _ = ios_flags(IOS[target][0], "15.0")
        flags_client = ["-Wl,-rpath,@executable_path"]
    else:
        compiler_flags, ext, _ = android_flags(ANDROID[target][0], os.environ.get("ANDROID_NDK_HOME"), 29)
        flags_client = ["-Wl,-z,defs,--no-allow-shlib-undefined", "-lc", "-lm", "-ldl"]

    def client(out, caller, *inputs):
        binary = folder / out
        subprocess.run([*compiler_flags, caller, *inputs, *flags_client, "-o", binary], check=True)
        return binary

    def execute(binary, expected):
        if target in IOS or not sdk:
            return
        if target in GUESTS:
            runs = [run32(sdk, target, binary)]
        else:
            runs = [run64(sdk, target, binary, source_runtime=True, gwp_asan=gwp) for gwp in (False, True)]
        for actual in runs:
            if actual != expected:
                raise AssertionError(f"{target} {binary.name}: {actual!r}, expected {expected!r}")

    if target == "x86_64-linux-android" and sdk:
        control = client("gwp-control", HERE / "bionic_gwp_control.c", "-lc", "-O1")
        for mode in ("main", "thread-mmap"):
            actual = run64(sdk, target, control, source_runtime=True, gwp_asan=True, arguments=[mode])
            if actual != f"{mode} ok\n".encode():
                raise AssertionError(f"{target} GWP-ASan control {mode}: {actual!r}")
        run64(sdk, target, control, source_runtime=True, gwp_asan=True, arguments=["main-mmap"], expect_fault=True)
        print(f"{target} GWP-ASan control faults only on an mmap'd main-thread stack", flush=True)

    def library(name, package):
        dest = folder / f"lib{name}.{ext}"
        run(folder, compiler, "build", *flags, "--runtime-source", source, "--shared", "-o", dest, package)
        if target in IOS:
            subprocess.run(["codesign", "--verify", dest], check=True)
            deps = subprocess.check_output(["otool", "-L", dest], text=True)
            if f"@rpath/{dest.name}" not in deps or "librunrt" in deps:
                raise AssertionError(deps)
        return dest

    runtime, obj = folder / "runtime.o", folder / "mathbox.o"
    run(folder, compiler, "build-runtime", *flags, "-o", runtime, source)
    run(folder, compiler, "build", *flags, "--backend=native", "-c", "-o", obj, HERE / "mathbox")
    execute(client("object-caller", HERE / "caller.c", obj, runtime), b"ABI OK\n")
    execute(client("probe", HERE / "caller.c", library("mathbox", HERE / "mathbox")), b"ABI OK\n")
    entry = folder / "entry.c"
    entry.write_text(
        "extern void run_main__main(void);\n"
        "extern int run_native_boot(int, char **, void (*)(void));\n"
        "int main(int argc, char **argv) { return run_native_boot(argc, argv, run_main__main); }\n")
    for case, expected in programs(target):
        app = library("native", case)
        execute(client("native-caller", entry, app), expected)
        print(f"{target} {case.name} linked" + (", ran under Bionic" if target in ANDROID and sdk else ""), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", required=True, type=Path)
    parser.add_argument("--prefix", required=True, type=Path)
    parser.add_argument("--target", choices=[*IOS, *ANDROID], action="append", required=True)
    parser.add_argument("--bionic-sdk", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="run-mobile-") as tmp:
        for target in args.target:
            check(args.compiler.resolve(), args.prefix.resolve(), Path(tmp).resolve() / target,
                  target, args.bionic_sdk, ROOT / "src/runtime")


if __name__ == "__main__":
    main()
