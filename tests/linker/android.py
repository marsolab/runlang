#!/usr/bin/env python3
"""Exercise the public Android linker directly. Optionally execute with Bionic.

--runner PROGRAM invokes PROGRAM ABI DIRECTORY. The directory contains a PIE
named probe and its app DSOs. Run probe with Bionic and this directory
on LD_LIBRARY_PATH; forward its stdout and propagate its exit status (42).

--compiler RUN additionally builds a genuine Run shared library using
SDK_ROOT/android-ABI and an NDK sysroot. Its C consumer uses NDK CRT objects
and API stubs. The execution environment must provide real Bionic libc, libdl,
and libm. Pass --artifacts DIR to retain inputs, binaries, and test logs.
"""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[2]
ABI = {
    "arm64-v8a": ("aarch64", "aarch64", "AArch64"),
    "x86_64": ("x86_64", "x86_64", "X86-64"),
    "armeabi-v7a": ("arm", "armv7a", "ARM"),
    "x86": ("x86", "i686", "80386"),
}
# Zig names select the Stage1 target. Clang and the NDK sysroot use LLVM triples.
APP_TARGET = {
    "arm64-v8a": ("aarch64-linux-android", "aarch64-linux-android", "aarch64-linux-android"),
    "x86_64": ("x86_64-linux-android", "x86_64-linux-android", "x86_64-linux-android"),
    "armeabi-v7a": ("arm-linux-androideabi", "armv7a-linux-androideabi", "arm-linux-androideabi"),
    "x86": ("x86-linux-android", "i686-linux-android", "i686-linux-android"),
}
RUN_LIBRARY = """package calculator

pub fun mix(left int, right int) int {
    return left * 3 + right
}
"""
C_CONSUMER = r"""
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>

typedef int64_t (*mix_fn)(int64_t, int64_t);

int main(void) {
    void *app = dlopen("libcalc.so", RTLD_NOW | RTLD_LOCAL);
    if (!app) {
        fprintf(stderr, "dlopen: %s\n", dlerror());
        return 70;
    }
    mix_fn mix = (mix_fn)dlsym(app, "run_main__mix");
    if (!mix) {
        fprintf(stderr, "dlsym: %s\n", dlerror());
        return 71;
    }
    int64_t narrow = mix(-5, 57);
    int64_t wide = mix(INT64_C(0x100000000), -1);
    if (narrow != 42 || wide != INT64_C(0x2ffffffff)) {
        fprintf(stderr, "run_main__mix returned %lld and %lld\n",
                (long long)narrow, (long long)wide);
        return 72;
    }
    if (dlclose(app)) return 73;
    puts("Bionic loaded libcalc.so and verified run_main__mix");
    return 42;
}
"""

START = {
    "aarch64": "bl run_main__answer\nmov x8,#93\nsvc #0",
    "arm": ".arm\nbl run_main__answer\nmov r7,#1\nsvc #0",
    "x86_64": "call run_main__answer@PLT\nmov %eax,%edi\nmov $60,%eax\nsyscall",
    # The i386 PIE's traditional PLT expects its GOT pointer in ebx.
    "x86": "call 1f\n1:pop %ebx\naddl $_GLOBAL_OFFSET_TABLE_+(.-1b),%ebx\n"
           "call run_main__answer@PLT\nmov %eax,%ebx\nmov $1,%eax\nint $0x80",
}
DRIVER = """
const std = @import("std");
pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const args = try init.minimal.args.toSlice(a);
    const arch = std.meta.stringToEnum(std.Target.Cpu.Arch, args[1]).?;
    try @import("android").linkArch(init.io, a, args[2], args[3], args[4..], arch);
}
"""
SOURCES = {
    "runtime.c": "int android_bias = 20; int android_double(int x) { return x * 2; }",
    "input.c": """
        extern int android_double(int), android_bias, archive_value(void);
        static volatile int initialized;
        static volatile int *volatile pointer = &initialized;
        __attribute__((constructor)) static void initialize(void) { initialized = 2; }
        int run_main__answer(void) {
            return android_double(archive_value()) + android_bias + *pointer;
        }
    """,
    "archive.c": '__attribute__((visibility("hidden"))) int archive_value(void) {return 10;}',
    "unused.c": "extern int unavailable(void); int unused(void) { return unavailable(); }",
}


def command(*args, cwd=None, status=0, env=None, log=None):
    result = subprocess.run(args, cwd=cwd, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, env=env)
    if log:
        log.write_text(result.stdout)
    if result.returncode != status:
        raise AssertionError(f"{args} exited {result.returncode}, expected {status}\n{result.stdout}")
    return result.stdout


def verify(abi, root, driver, args):
    arch, target, machine = ABI[abi]
    work = root / abi
    work.mkdir()
    for name, contents in SOURCES.items():
        (work / name).write_text(contents)
        flags = ["-mthumb"] if arch == "arm" and name != "archive.c" else []
        command(args.clang, "-target", f"{target}-linux-android24", "-O2", "-fPIC",
                *flags, "-c", name, "-o", name[:-2] + ".o", cwd=work)
    command(args.zig, "ar", "rcs", "extras.a", "archive.o", "unused.o", cwd=work)

    # Remove external tool resolution from the linker process.
    isolated = {**os.environ, "PATH": str(work / "no-tools")}
    def link(output, runtime, *inputs):
        return command(driver, arch, output, runtime, *inputs, cwd=work, env=isolated)

    link("libruntime.so", "", "runtime.o")
    link("libapp.so", "libruntime.so", "extras.a", "input.o")
    output = work / "libapp.so"
    first = output.read_bytes()
    link("libapp.so", "libruntime.so", "input.o", "extras.a")
    report = command(args.readelf, "-Whldr", "--dyn-syms", output)
    assert machine.lower() in report.lower(), report
    assert re.search(r"Type:\s+DYN", report), report
    assert "[libruntime.so]" in report and "[libapp.so]" in report, report
    assert re.search(r"INIT_ARRAYSZ[^\n]*\b[48]\b", report), report
    assert "run_main__answer" in report and "RELATIVE" in report, report
    assert "android_double" in report and "android_bias" in report, report
    assert all(word not in report for word in ("TEXTREL", "INTERP", "archive_value", "unused")), report
    loads = [line for line in report.splitlines() if line.strip().startswith("LOAD ")]
    assert len(loads) == 2 and all(line.endswith("0x4000") for line in loads), report
    assert "R E" in loads[0] and "RW" in loads[1] and "GNU_RELRO" in report, report
    link("libapp.so", "libruntime.so", "extras.a", "input.o")
    assert first == output.read_bytes()

    (work / "bad.o").write_bytes((work / "input.o").read_bytes()[:24])
    foreign = bytearray((work / "input.o").read_bytes())
    foreign[18:20] = (243).to_bytes(2, "little")  # EM_RISCV
    (work / "foreign.o").write_bytes(foreign)
    invalid_inputs = [["foreign.o"], ["bad.o"], ["input.o", "extras.a"], ["input.o", "input.o"]]
    (work / "tls.c").write_text("_Thread_local int counter;")
    command(args.clang, "-target", f"{target}-linux-android24", "-fPIC",
            "-fno-emulated-tls", "-c", "tls.c", cwd=work)
    invalid_inputs.append(["tls.o"])
    if arch == "arm":
        command(args.clang, "-target", "armv7-linux-gnueabihf", "-c", "runtime.c",
                "-o", "hardfloat.o", cwd=work)
        invalid_inputs.append(["hardfloat.o"])
    for inputs in invalid_inputs:
        result = subprocess.run([driver, arch, "libapp.so", "", *inputs], cwd=work,
                                capture_output=True, env=isolated)
        assert result.returncode == 1 and output.read_bytes() == first, result

    if args.runner:
        (work / "start.S").write_text(".text\n.global _start\n_start:\n" + START[arch] + "\n")
        command(args.clang, "-target", f"{target}-linux-android24", "-c", "start.S", cwd=work)
        loader = "/system/bin/linker64" if arch in ("aarch64", "x86_64") else "/system/bin/linker"
        command(args.zig, "ld.lld", "-pie", "-dynamic-linker", loader, "-e", "_start",
                "--allow-shlib-undefined", "-o", "probe", "start.o", "libapp.so", cwd=work)
        command(args.runner, abi, work, status=42)
    print(f"{abi}: ET_DYN, PIC relocations, symbols, archive selection and failure atomicity passed"
          + ("; Bionic returned 42" if args.runner else ""), flush=True)


def verify_application(abi, root, args):
    work = root / abi / "application"
    work.mkdir()
    sdk = args.sdk_root / f"android-{abi}"
    runtime = sdk / "lib" / "librunrt-link.so"
    target, clang_target, multiarch = APP_TARGET[abi]
    libdir = args.sysroot / "usr" / "lib" / multiarch / str(args.api)
    (work / "calculator.run").write_text(RUN_LIBRARY)
    (work / "consumer.c").write_text(C_CONSUMER)
    # The CLI starts zig cc itself. Use the same Zig installation as the test.
    env = dict(os.environ)
    env["PATH"] = str(Path(shutil.which(args.zig)).parent) + os.pathsep + env["PATH"]
    build = [args.compiler, "build", "--shared", "--linker=run", "--target", target,
             "--sysroot", args.sysroot, "--runtime-prefix", sdk, "--emit-c", "generated.c",
             "-o", "libcalc.so", "calculator.run"]
    command(*build, cwd=work, env=env, log=work / "build.log")
    report = command(args.readelf, "-Whldr", "--dyn-syms", "libcalc.so", cwd=work,
                     log=work / "library.elf.txt")
    assert re.search(r"Type:\s+DYN", report) and ABI[abi][2].lower() in report.lower(), report
    assert re.search(r"FUNC\s+GLOBAL\s+DEFAULT\s+\d+\s+run_main__mix$", report, re.M), report
    assert "[librunrt-link.so]" in report and "TEXTREL" not in report, report

    command(args.clang, "--target=" + clang_target + str(args.api),
            "--sysroot=" + str(args.sysroot), "-isystem", args.sysroot / "usr/include" / multiarch,
            "-O2", "-fPIE", "-c", "consumer.c", "-o", "consumer.o", cwd=work)
    loader = "linker64" if abi in ("arm64-v8a", "x86_64") else "linker"
    command(args.zig, "ld.lld", "-pie", "--dynamic-linker", f"/system/bin/{loader}",
            "-o", "probe", libdir / "crtbegin_dynamic.o", "consumer.o", "-L" + str(libdir),
            "-ldl", "-lc", libdir / "crtend_android.o", cwd=work)
    shutil.copy2(runtime, work / runtime.name)
    trace = command(args.runner, abi, work, status=42, log=work / "bionic.log")
    assert "Bionic loaded libcalc.so and verified run_main__mix" in trace, trace
    print(f"{abi}: public CLI Run DSO passed Bionic dlopen, dlsym and both C ABI calls",
          flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zig", default="zig")
    parser.add_argument("--clang", default="clang")
    parser.add_argument("--readelf", default=shutil.which("llvm-readelf") or "readelf")
    parser.add_argument("--runner", type=Path)
    parser.add_argument("--compiler", type=Path, help="installed host Run CLI")
    parser.add_argument("--sdk-root", type=Path, help="directory containing android-ABI prefixes")
    parser.add_argument("--sysroot", type=Path, help="NDK toolchain sysroot")
    parser.add_argument("--api", type=int, default=29, help="API level of the C consumer")
    parser.add_argument("--artifacts", type=Path, help="retain a separate directory for this run")
    parser.add_argument("--abi", choices=ABI, action="append")
    args = parser.parse_args()
    if args.runner:
        args.runner = args.runner.resolve()
    if args.compiler:
        if not (args.sdk_root and args.sysroot and args.runner):
            parser.error("--compiler requires --sdk-root, --sysroot and --runner")
        args.compiler = args.compiler.resolve()
        args.sdk_root = args.sdk_root.resolve()
        args.sysroot = args.sysroot.resolve()
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        if args.artifacts:
            args.artifacts.mkdir(parents=True, exist_ok=True)
            root = Path(tempfile.mkdtemp(dir=args.artifacts.resolve(), prefix="android-"))
            print(f"Artifacts in {root}", flush=True)
        source = root / "driver.zig"
        source.write_text(DRIVER)
        driver = root / ("link.exe" if os.name == "nt" else "link")
        command(args.zig, "build-exe", "--dep", "android", f"-Mroot={source}",
                f"-Mandroid={ROOT}/stage0/reference/android_link.zig", f"-femit-bin={driver}", "-lc")
        for abi in args.abi or ABI:
            verify(abi, root, driver, args)
            if args.compiler:
                verify_application(abi, root, args)


if __name__ == "__main__":
    main()
