#!/usr/bin/env python3
"""Link the existing C ABI and stress oracles to one Run-built runtime object."""
import argparse
from pathlib import Path
import os
import platform
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]
RUNTIME = ROOT / "src/runtime"
C_RUNTIME = ROOT / "stage0/runtime"


def verify(compiler, prefix, cc, tmp, zig=None):
    obj = tmp / "runtime.o"
    app = tmp / ("runtime-tests.exe" if os.name == "nt" else "runtime-tests")
    env = {"PATH": "", "HOME": str(tmp), "TMPDIR": str(tmp), "RUN_MAXPROCS": "1"}
    if os.name == "nt":
        env.update(SystemRoot=os.environ["SystemRoot"], TEMP=str(tmp), TMP=str(tmp))
    subprocess.run([compiler, "build-runtime", "--runtime-prefix", prefix, "-o", obj, RUNTIME],
                   env=env, check=True, timeout=300, cwd=tmp)
    # The host compiler compiles test clients only. No other runtime
    # object, context assembly, generated source or archive is linked.
    flags = ["-O1", "-g", "-fno-omit-frame-pointer", "-pthread", "-I", C_RUNTIME, "-I", ROOT / "tests/runtime"]
    libs = []
    if os.name == "nt":
        flags.remove("-pthread")
    if platform.system() == "Linux":
        flags.append("-D_GNU_SOURCE")
        libs.extend(["-rdynamic", "-ldl", "-lm"])
    if os.name == "nt":
        # The runtime's TCP support imports Winsock directly.
        libs.append("-lws2_32")
    sources = sorted((ROOT / "tests/runtime").glob("test_*.c"))
    # Match the Run runtime's baseline when the C client derives its SIMD
    # expectations from compiler macros. Some Linux toolchains default to AVX.
    driver = [zig, "cc", "-fno-sanitize=undefined", "-mcpu=baseline"] if zig else [cc]
    if not zig and platform.system() == "Linux" and platform.machine().lower() in ("x86_64", "amd64"):
        driver.append("-march=x86-64")
    if zig and os.name == "nt":
        # An x86-64 Zig emulated on Windows Arm64 would otherwise default to x86-64.
        arch = "aarch64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64"
        driver += ["-target", arch + "-windows-gnu"]
    # Freestanding kernels use no runtime, including for inline calls and
    # register spills. Link the same independent oracles as the C path.
    words = ROOT / "tests/runtime_policy"
    objects = []
    for source in (RUNTIME / "scalar.run", RUNTIME / "core",
                   ROOT / "tests/native_codegen/freestanding.run", words / "words.run"):
        library = tmp / (source.stem + ".o")
        subprocess.run([compiler, "build", "--runtime-prefix", prefix, "--freestanding", "-c",
                        "-o", library, source], cwd=tmp, env=env, check=True, timeout=300)
        objects.append(library)
    subprocess.run([*driver, *flags, words / "caller.c", *objects, "-o", app], check=True)
    subprocess.run([app], cwd=tmp, env=env, check=True, timeout=30)
    print("Freestanding word and memory operations passed", flush=True)

    libraries = [obj]
    if platform.system() in ("Darwin", "Linux"):
        archive = tmp / "librunrt.a"
        events = tmp / "librunxev.a"
        shared = tmp / ("librunrt-link.dylib" if platform.system() == "Darwin" else "librunrt-link.so")
        for name, options in ((archive, ["--archive"]), (events, ["--events", "--archive"]), (shared, ["--shared"])):
            subprocess.run([compiler, "build-runtime", "--runtime-prefix", prefix, *options, "-o", name, RUNTIME],
                           cwd=tmp, env=env, check=True, timeout=300)
        for case, name, expected in (("entry", archive, b"initialized\n"), ("standalone", events, b"")):
            source = Path(__file__).with_name(case + ".c")
            subprocess.run([*driver, *flags, source, name, *libs, "-o", app], check=True)
            assert subprocess.check_output([app], cwd=tmp, env=env, timeout=30) == expected
        libraries.extend([archive, shared])
    for runtime in libraries:
        rpath = [f"-Wl,-rpath,{tmp}"] if runtime.suffix in (".so", ".dylib") else []
        subprocess.run([*driver, *flags, *sources, runtime, *libs, *rpath, "-o", app], check=True)
        subprocess.run([app], cwd=tmp, env={**os.environ, "RUN_MAXPROCS": "1"}, check=True, timeout=300)
        print(f"Runtime passed with {runtime.name}", flush=True)

    # Keep all functions reachable. iter contains successive loops with
    # breaks and errors calls methods through a nullable interface.
    for name in ("iter", "errors", "asm", "numa", "simd"):
        destination = tmp / (name + ".o")
        # Windows rejects even a stat of the synthetic adapter label. On POSIX
        # force a false collision if the compiler treats that label as a file.
        if name == "iter" and os.name == "posix":
            destination = tmp / "<native exports>"
            destination.write_bytes(b"existing output")
        subprocess.run([compiler, "build", "--runtime-prefix", prefix, "--no-dce", "-c",
                        "-o", destination, ROOT / "src/library" / name],
                       cwd=tmp, env=env, check=True, timeout=300)

    # Unmapping invalidates every alias. A wrong size or a non-NUMA reference
    # must be rejected before the runtime calls the platform deallocator.
    stale = Path(__file__).with_name("numa_stale.run").read_text()
    for source, reason in (
        (stale, b"NUMA allocation already freed"),
        (stale.replace("free(ptr, 32)", "free(ptr, 16)"), b"NUMA allocation size mismatch"),
        (stale.replace("ptr := __builtin_unwrap(numa.localAlloc(32))", "b := byte(2)\n    ptr := &b"),
         b"invalid NUMA allocation"),
    ):
        case = tmp / "numa_error.run"
        case.write_text(source)
        subprocess.run([compiler, "build", "--runtime-prefix", prefix, "-o", app, case],
                       cwd=tmp, env=env, check=True, timeout=300)
        process = subprocess.run([app], cwd=tmp, env=env, capture_output=True, timeout=30)
        if not process.returncode or reason not in process.stderr:
            raise AssertionError((reason, process.returncode, process.stderr[:512]))

    # Exercise aggregate calling conventions in both directions. Assertions
    # must stay enabled even on toolchains that define NDEBUG at -O1.
    for client in sorted((ROOT / "tests/native_codegen/exports").glob("*.c")):
        package = client.with_suffix(".run")
        if not package.is_file():
            package = ROOT / "src/library" / client.stem
        library = tmp / (client.stem + ".o")
        caller = tmp / (client.stem + "-caller.o")
        subprocess.run([compiler, "build", "--runtime-prefix", prefix, "-c", "-o", library, package],
                       cwd=tmp, env=env, check=True, timeout=300)
        subprocess.run([*driver, "-O1", "-UNDEBUG", "-I", C_RUNTIME, "-c", client, "-o", caller], check=True)
        subprocess.run([*driver, caller, library, obj, *libs, "-o", app], check=True)
        subprocess.run([app], cwd=tmp, check=True, timeout=30)
        subprocess.run([compiler, "link", "--runtime-prefix", prefix, "-o", app, caller, library, obj],
                       cwd=tmp, env=env, check=True, timeout=300)
        subprocess.run([app], cwd=tmp, check=True, timeout=30)
        print(f"{client.stem} exports passed with the host linker and Run", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", required=True, type=Path)
    parser.add_argument("--prefix", required=True, type=Path)
    parser.add_argument("--cc", default="cc")
    parser.add_argument("--zig", help="compile independent C clients with Zig cc")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        verify(args.compiler.resolve(), args.prefix.resolve(), args.cc, Path(tmp).resolve(), args.zig)


if __name__ == "__main__":
    main()
