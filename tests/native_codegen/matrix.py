#!/usr/bin/env python3
r"""Rebuild and test every native target on macOS with Xcode, LLVM and Node.

python3 tests/native_codegen/matrix.py --output .zig-cache/matrix-1 \
    --llvm-bin /opt/homebrew/opt/llvm/bin --ndk "$ANDROID_NDK_HOME" --interfaces \
    --program tests/e2e/cases/module_globals.run --program tests/e2e/cases/maps_and_slices.run

--ndk-prebuilt DIR can instead point to an NDK toolchains/llvm/prebuilt/<host>
with sysroot and lib/clang. This uses the local Clang driver with the matching
host intrinsic headers and Zig's LLD. No NDK host executable is run.
--bionic-sdk DIR opts into the 32-bit QEMU guests documented in matrix_bionic.py.
--bionic64-sdk DIR opts into streamed Docker guests using matrix_bionic64.py.
Both options need a local SDK and may point to the same directory.
--program FILE adds a mandatory, deterministic main program to all hosted rows.
If present, // expect: lines must also match the default host C executable.
--interfaces requires the four dispatch fixtures and two empty-receiver aborts.
The freestanding row has no runtime and uses the standalone Wasm fixtures.
The output must be new. It retains the exact commands, SDKs, binaries and hashes.
"""
import argparse
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys

from matrix_bionic import GUESTS, run as bionic_run
from matrix_bionic64 import PLATFORMS, run as bionic64_run
from runner import EXPORTS, HERE, OUTPUT, TARGETS, build, command, observe, success, tool
from slices.run import VALUES

ROOT = HERE.parents[1]
CHECK_FAILURES = (ValueError, RuntimeError, OSError, subprocess.SubprocessError)
IOS = {
    "aarch64-ios": ("ios-arm64", "iphoneos", "arm64-apple-ios15"),
    "aarch64-ios-simulator": ("ios-simulator-arm64", "iphonesimulator", "arm64-apple-ios15-simulator"),
    "x86_64-ios-simulator": ("ios-simulator-x86_64", "iphonesimulator", "x86_64-apple-ios15-simulator"),
}
ANDROID = {
    "aarch64-linux-android": ("android-arm64-v8a", "aarch64-linux-android"),
    "arm-linux-androideabi": ("android-armeabi-v7a", "armv7a-linux-androideabi"),
    "x86-linux-android": ("android-x86", "i686-linux-android"),
    "x86_64-linux-android": ("android-x86_64", "x86_64-linux-android"),
}
FREE = "wasm32-freestanding"
WASI = "wasm32-wasi"
INTERFACES = {
    "interface_dispatch.run": b"1\n42\n42\n42\n42\n",
    "interface_dynamic.run": b"42\nitem\n42\n",
    "interface_sdk.run": b"42\n",
    "interface_signatures.run": b"42 45 4\n",
}
EMPTY = b"run: method call on empty interface\n"
EMPTY_INPUTS = {
    "empty_local.run": "type Local interface { count() int }\npub fun main() { var x Local\n x.count() }\n",
    "empty_sdk.run": 'use "io"\ntype Packet struct { reader io.Reader }\n'
                     'pub fun main() { var p Packet\n p.reader.read([]byte{1,2}) }\n',
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def logged(opts, name, command):
    log = opts.output / (name + ".log")
    print(f"{name} -> {log}", flush=True)
    with log.open("wb") as f:
        f.write((shlex.join(map(str, command)) + "\n").encode())
        f.flush()
        p = subprocess.run(command, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT)
    if p.returncode:
        raise RuntimeError(log.read_text(errors="replace")[-6000:])


def android_toolchain(opts):
    if opts.ndk:
        prebuilt = opts.ndk / "toolchains/llvm/prebuilt/darwin-x86_64"
        return prebuilt / "bin/clang", prebuilt / "sysroot"
    prebuilt = opts.ndk_prebuilt
    opts.ndk = opts.output / "ndk"
    bindir = opts.ndk / "toolchains/llvm/prebuilt/darwin-x86_64/bin"
    resource = bindir / "resource"
    resource.mkdir(parents=True)
    clang = opts.llvm_bin / "clang"
    include = Path(success([clang, "--print-resource-dir"], ROOT).stdout.decode().strip()) / "include"
    # NDK builtin and unwind libraries are target data. NEON and SSE headers
    # must match the host compiler's builtin definitions, even for cross builds.
    versions = list((prebuilt / "lib/clang").glob("*/lib/linux"))
    if len(versions) != 1:
        raise ValueError(f"expected one NDK Clang runtime directory, got {versions}")
    (resource / "include").symlink_to(include, target_is_directory=True)
    (resource / "lib").symlink_to(versions[0].parent, target_is_directory=True)
    for name, command in (
        ("ld.lld", [opts.zig, "ld.lld"]),
        ("clang", [clang, "--no-default-config", f"--sysroot={prebuilt / 'sysroot'}",
                   f"-resource-dir={resource}", f"--ld-path={bindir / 'ld.lld'}"]),
    ):
        wrapper = bindir / name
        wrapper.write_text('#!/bin/sh\nexec ' + shlex.join(map(str, command)) + ' "$@"\n')
        wrapper.chmod(0o755)
    return bindir / "clang", prebuilt / "sysroot"


def build_sdks(opts):
    if not opts.prefix:
        host = opts.output / "host"
        logged(opts, "host", [opts.zig, "build", "comparison-sdk", "-j3", "-p", host])
        opts.prefix = host / "comparison"
    opts.compiler = opts.prefix / "bin/run"
    opts.clang, opts.sysroot = android_toolchain(opts)
    opts.sdks = {}
    for target in TARGETS:
        if target == FREE:
            continue
        sdk = opts.output / "sdk" / target
        opts.sdks[target] = sdk
        if target in IOS or target in ANDROID:
            name = (IOS if target in IOS else ANDROID)[target][0]
            cmd = [sys.executable, HERE / "mobile_reference.py", "--zig", opts.zig,
                   "--target", name, "--output", sdk]
            if target in ANDROID:
                cmd.extend(["--ndk", opts.ndk, "--android-api", "29"])
        else:
            cmd = [opts.zig, "build", "-j3", "comparison-runtime", f"-Dtarget={target}", "-p", sdk]
        logged(opts, target, cmd)


def run_matrix(opts):
    opts.runners = {WASI: [tool("node"), "--no-warnings", ROOT / "tests/linker/wasi_command.cjs"]}
    for arch, triple in (("arm64", "aarch64-macos"), ("x86_64", "x86_64-macos")):
        runner = ["/usr/bin/arch", "-" + arch]
        if subprocess.run([*runner, "/usr/bin/true"], capture_output=True).returncode == 0:
            opts.runners[triple] = runner
    if opts.bionic_sdk:
        for target in GUESTS:
            opts.runners[target] = [sys.executable, HERE / "matrix_bionic.py", opts.bionic_sdk, target]
    if opts.bionic64_sdk:
        for target in PLATFORMS:
            opts.runners[target] = [sys.executable, HERE / "matrix_bionic64.py", opts.bionic64_sdk, target]
    command = [sys.executable, "-u", HERE / "runner.py", "--matrix", "--prefix", opts.prefix,
               "--artifacts", opts.output / "artifacts", "--zig", opts.zig, "--llvm-bin", opts.llvm_bin,
               "--android-sysroot", opts.sysroot]
    for target, sdk in opts.sdks.items():
        command.extend(["--sdk", f"{target}={sdk}"])
    for target, runner in opts.runners.items():
        command.extend(["--runner", f"{target}={shlex.join(map(str, runner))}"])
    logged(opts, "matrix", command)


def run_symbols(llvm, system, path, exports):
    """Inspect the final load-time dependencies independently of the Run linker."""
    if system == "windows":
        cmd = [llvm / "llvm-readobj", "--coff-exports" if exports else "--coff-imports"]
    elif system == "linux":
        cmd = [llvm / "llvm-nm", "-D", "--defined-only" if exports else "--undefined-only"]
    elif exports:
        cmd = [llvm / "llvm-nm", "-g", "--defined-only"]
    else:
        cmd = [llvm / "llvm-objdump", "--macho", "--bind"]
    text = success([*cmd, path], path.parent).stdout.decode()
    return set(re.findall(r"\s_?(run_\w+)\b", text))


@lru_cache(maxsize=None)
def runtime_exports(llvm, system, sdk):
    relative = {"windows": "bin/runrt-link.dll", "linux": "lib/librunrt-link.so"}
    return run_symbols(llvm, system, sdk / relative.get(system, "lib/librunrt-link.dylib"), True)


def check_imports(opts, target, path):
    system = target.split("-")[1]
    imports = run_symbols(opts.llvm_bin, system, path, False)
    missing = imports - runtime_exports(opts.llvm_bin, system, opts.sdks[target])
    if not imports or missing:
        raise ValueError(f"{path}: {len(imports)} Run imports, missing SDK exports {sorted(missing)}")
    (path.parent / (path.name + ".imports")).write_text("\n".join(sorted(imports)) + "\n")


def inspect(opts, target, path, shared=False, dependency=None):
    arch, system = target.split("-")[:2]
    arg = {"windows": "--coff-imports", "wasi": "--sections", "freestanding": "--sections"}.get(
        system, "--needed-libs")
    info = success([opts.llvm_bin / "llvm-readobj", "--file-headers", arg, path], path.parent).stdout.decode()
    checks = [f"Arch: {'i386' if arch == 'x86' else arch}\n"]
    if system in ("macos", "ios"):
        checks.append("FileType: " + ("DynamicLibrary" if shared else "Executable"))
        info += success(["xcrun", "vtool", "-show-build", path], path.parent).stdout.decode()
        checks.append("platform " + ("IOSSIMULATOR" if "simulator" in target else system.upper()) + "\n")
    elif system == "linux":
        checks.append("Type: " + ("SharedObject" if target in ANDROID else "Executable"))
        entry = re.search(r"Entry: (0x[0-9A-Fa-f]+)", info)
        if not entry or (int(entry[1], 16) == 0) != shared:
            raise ValueError(f"unexpected ELF entry point in {path}")
    elif system == "windows":
        checks.extend(["IMAGE_FILE_EXECUTABLE_IMAGE", "ImageOptionalHeader {"])
    else:
        checks.extend(["Format: WASM", "Type: CODE ", "Type: EXPORT "])
    if dependency:
        checks.append(dependency)
    (path.parent / (path.name + ".headers")).write_text(info)
    for check in checks:
        if check not in info:
            raise ValueError(f"missing {check!r} in {path}.headers")
    return digest(path)


def mobile_cc(opts, target):
    if target in IOS:
        _, sdk, triple = IOS[target]
        return ["xcrun", "--sdk", sdk, "clang", "-target", triple, "-Wl,-rpath,@executable_path"]
    return [opts.clang, "--target=" + ANDROID[target][1] + "29"]


def inspect_row(opts, target, d):
    mobile = target in IOS or target in ANDROID
    if mobile:
        ext = ".dylib" if target in IOS else ".so"
        app, caller = "libmathbox" + ext, "probe"
        runtime = "librunrt-link" + ext
    elif target == FREE:
        app, caller, runtime = "entry.wasm", "independent.wasm", None
    else:
        suffix = ".exe" if "windows" in target else ""
        app, caller = "app" + suffix, "caller" + suffix
        runtime = {"windows": "runrt-link.dll", "macos": "librunrt-link.dylib",
                   "linux": "librunrt-link.so"}.get(target.split("-")[1])
    files = {"library.o": digest(d / "library.o"), app: inspect(opts, target, d / app, mobile, runtime),
             caller: inspect(opts, target, d / caller, dependency=app if mobile else None)}
    # The normal mobile consumer loads the Run-linked shared library. Also
    # link the actual -c object with the platform linker, independently.
    if mobile:
        probe = d / "object-caller"
        success([*mobile_cc(opts, target), HERE / "caller.c", d / "library.o", d / runtime, "-o", probe], d)
        files[probe.name] = inspect(opts, target, probe, dependency=runtime)
        if target in opts.runners:
            observe([*opts.runners[target], probe], d, b"ABI OK\n")
    if target == FREE:
        probe = d / "object.wasm"
        success([opts.zig, "wasm-ld", "--no-entry", *("--export=" + name for name in sorted(EXPORTS)),
                 d / "library.o", "-o", probe], d)
        files[probe.name] = inspect(opts, target, probe)
        observe([tool("node"), HERE / "wasm.cjs", probe, "library"], d, b"ABI OK\n")
        files["mathbox.wasm"] = inspect(opts, target, d / "mathbox.wasm")
        files["entry.o"] = digest(d / "entry.o")
    else:
        sdk = opts.sdks[target]
        if target != WASI:
            check_imports(opts, target, d / app)
        lib = sdk / ("bin" if "windows" in target else "lib") / (runtime or "librunrt.a")
        files["runtime/" + lib.name] = digest(lib)
        if mobile or "windows" in target:
            if digest(d / runtime) != digest(lib):
                raise ValueError(f"stale runtime for {target}")
    execution = "not run"
    if target in (FREE, WASI):
        execution = "Node"
    elif target in PLATFORMS and target in opts.runners:
        execution = f"Docker {PLATFORMS[target][1]} + Bionic"
    elif target in opts.runners:
        execution = "QEMU Linux + Bionic" if target in GUESTS else "macOS"
    return {"sha256": files, "object": "LLVM exports and call relocation passed",
            "link": "LLVM headers passed", "consumer": "wasm-ld" if target == FREE else "C",
            "execution": execution}


def empty_receiver(opts, target, probe):
    if target in GUESTS or target in PLATFORMS:
        run, sdk = (bionic_run, opts.bionic_sdk) if target in GUESTS else (bionic64_run, opts.bionic64_sdk)
        actual = run(sdk, target, probe, expect_abort=True)
        if actual != EMPTY:
            raise ValueError(f"{probe}: wrong empty receiver diagnostic {actual!r}")
        return actual
    if target == WASI:
        # wasi.cjs maps only the libc abort trap to 134.
        cmd = [tool("node"), "--no-warnings", HERE / "slices/wasi.cjs", probe]
    else:
        cmd = [*opts.runners[target], probe]
    result = command(cmd, probe.parent)
    status = 134 if target == WASI else -signal.SIGABRT
    if (result.returncode, result.stdout, result.stderr) != (status, b"", EMPTY):
        raise ValueError(f"{probe}: wrong empty receiver result {result!r}")
    return result.stderr


def target_output(target, source, expected):
    # simd.width() describes the SDK's compiled fast path. These two SDKs
    # intentionally build scalar paths, independent of the compiler host.
    if source == ROOT / "tests/unit/simd_intrinsics.run":
        fast = b"false" if target in (WASI, "arm-linux-androideabi") else b"true"
        return b"20 4 2 4 2\n12 2 1 12 3\n16 3 2\n20\n2.25 " + fast + b" true\n"
    return expected


def program(opts, target, source, expected, report):
    expected = target_output(target, source, expected)
    """Exercise a real Run main, including through a mobile library entry point."""
    d = opts.output / "artifacts" / target / "programs" / source.stem
    d.mkdir(parents=True)
    sdk = opts.sdks[target]
    ext = ".exe" if "windows" in target else ""
    mobile = target in IOS or target in ANDROID
    sysroot = opts.sysroot
    runtime = None
    if mobile:
        ext = ".dylib" if target in IOS else ".so"
        runtime = "librunrt-link" + ext
        entry = d / "entry.c"
        entry.write_text("extern void run_main__main(void);\nint main(void) { run_main__main(); return 0; }\n")
        if target in IOS:
            sysroot = success(["xcrun", "--sdk", IOS[target][1], "--show-sdk-path"], d).stdout.decode().strip()
    elif ext == ".exe":
        runtime = "runrt-link.dll"
    files = report["sha256"] = {}
    if runtime:
        lib = sdk / ("lib" if mobile else "bin") / runtime
        shutil.copy2(lib, d / runtime)
        files[runtime] = digest(d / runtime)
        if files[runtime] != digest(lib):
            raise ValueError(f"stale runtime for {target}/{source.name}")
    report["C comparison"] = "not run"
    if expected is None:
        report["expected"] = "WASI abort trap" if target == WASI else "SIGABRT"
        (d / "expected.stderr").write_bytes(EMPTY)
    else:
        report["expected"] = "success"
        (d / "expected.stdout").write_bytes(expected)

    def check(label):
        app = d / (("lib" if mobile else "") + label + ext)
        if label == "native":
            build(opts, d, target, source, app, shared=mobile)
        else:
            flags = ["--shared", "--sysroot", sysroot] if mobile else []
            success([opts.compiler, "build", "--linker=run", "--target", target, "--runtime-prefix", sdk,
                     *flags, "-o", app, source], d)
        if target != WASI:
            check_imports(opts, target, app)
        files[app.name] = inspect(opts, target, app, mobile, runtime)
        if mobile:
            probe = d / (label + "-caller")
            success([*mobile_cc(opts, target), entry, app, "-o", probe], d)
            files[probe.name] = inspect(opts, target, probe, dependency=app.name)
        else:
            probe = app
        if target in opts.runners:
            if expected is None:
                (d / (label + ".stderr")).write_bytes(empty_receiver(opts, target, probe))
            else:
                stdout = observe([*opts.runners[target], probe], d, expected)
                (d / (label + ".stdout")).write_bytes(stdout)
        report[label] = "executed" if target in opts.runners else "linked"

    # Check both builds even when one fails. A cross-link is mandatory even
    # for platforms with no local execution runner.
    failures = []
    for label in ("native", "reference"):
        try:
            check(label)
        except CHECK_FAILURES as exc:
            report[label] = "failed"
            failures.append(f"{label}: {exc}")
    if failures:
        raise ValueError("\n".join(failures))
    if target in opts.runners:
        report["C comparison"] = "passed"


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--output", required=True, type=Path, help="new directory for SDKs, artifacts and receipts")
    p.add_argument("--prefix", type=Path, help="use a prebuilt compiler and run-tools instead of zig build")
    p.add_argument("--llvm-bin", type=Path, required=True)
    p.add_argument("--zig", default="zig")
    ndk = p.add_mutually_exclusive_group(required=True)
    ndk.add_argument("--ndk", type=Path)
    ndk.add_argument("--ndk-prebuilt", type=Path)
    p.add_argument("--bionic-sdk", type=Path)
    p.add_argument("--bionic64-sdk", type=Path)
    p.add_argument("--interfaces", action="store_true")
    p.add_argument("--program", type=Path, action="append", default=[])
    opts = p.parse_args()
    oracles = {HERE / "app.run": OUTPUT, HERE / "slices/values.run": VALUES}
    if opts.interfaces:
        oracles.update({ROOT / "tests/bootstrap/cases" / name: expected for name, expected in INTERFACES.items()})
    cases = [*oracles, *(f.resolve() for f in opts.program)]
    stems = [f.stem for f in cases]
    if opts.interfaces:
        stems.extend(Path(f).stem for f in EMPTY_INPUTS)
    if len(set(stems)) != len(stems):
        p.error("use distinct program names (app and values are included)")
    for source in cases:
        if not source.is_file():
            p.error(f"missing program: {source}")
    for key, val in vars(opts).items():
        if isinstance(val, Path):
            setattr(opts, key, val.resolve())
    opts.zig = Path(tool(opts.zig)).resolve()
    if success([opts.zig, "version"], ROOT).stdout.strip() != b"0.16.0":
        p.error("expected Zig 0.16.0")
    if opts.output.exists():
        p.error(f"output directory already exists: {opts.output}")
    opts.output.mkdir(parents=True)
    temp = opts.output / "tmp"
    temp.mkdir()
    os.environ.update(TMPDIR=str(temp), CLANG_MODULE_CACHE_PATH=str(opts.output / "modules"),
                      PYTHONDONTWRITEBYTECODE="1", PATH=str(opts.zig.parent) + os.pathsep + os.environ["PATH"])
    os.environ.setdefault("DEVELOPER_DIR", "/Applications/Xcode.app/Contents/Developer")
    os.environ.pop("RUN_RUNTIME_PREFIX", None)
    tool("node")
    build_sdks(opts)
    tools = [opts.compiler, opts.prefix / "bin/run-tools"]
    hashes = {f.name: digest(f) for f in tools}
    run_matrix(opts)
    references = {}
    for source in cases:
        exe = opts.output / ("reference-" + source.stem)
        build(opts, opts.output, None, source, exe, native=False)
        result = success([exe], opts.output)
        oracle = oracles.get(source)
        if oracle is None:
            lines = re.findall(rb"^// expect: (.*)$", source.read_bytes(), re.M)
            if lines:
                oracle = b"".join(line + b"\n" for line in lines)
        if result.stderr or (oracle is not None and result.stdout != oracle):
            raise ValueError(f"unexpected reference observation: {result!r}")
        references[source] = result.stdout
    if opts.interfaces:
        for name, body in EMPTY_INPUTS.items():
            source = opts.output / name
            source.write_text("package main\n" + body)
            references[source] = None
    rows = {}
    errors = []
    for target in TARGETS:
        row = rows[target] = {}
        try:
            row.update(inspect_row(opts, target, opts.output / "artifacts" / target))
            print(f"{target}: object, link and {row['consumer']} consumer passed. Execution: {row['execution']}",
                  flush=True)
        except CHECK_FAILURES as exc:
            row["error"] = str(exc)
            errors.append(target)
            print(f"FAIL {target}: {exc}", file=sys.stderr, flush=True)
        if target == FREE:
            continue
        # A C oracle link failure on one architecture must still fail the
        # matrix, without hiding independent output from other programs.
        programs = row["programs"] = {}
        for source, expected in references.items():
            report = programs[source.name] = {}
            try:
                program(opts, target, source, expected, report)
            except CHECK_FAILURES as exc:
                report["error"] = str(exc)
                errors.append(f"{target}/{source.name}")
                print(f"FAIL {errors[-1]}: {exc}", file=sys.stderr, flush=True)
    if hashes != {f.name: digest(f) for f in tools}:
        raise ValueError("compiler or helper changed during matrix")
    receipt = {"passed": not errors, "failures": errors, "tools": hashes, "command": shlex.join([sys.executable, *sys.argv]),
               "guest_output": "32-bit QEMU uses a combined serial console. Docker records both streams and status.",
               "sources": {str(f): digest(f) for f in references}, "targets": rows}
    (opts.output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    if errors:
        sys.exit("Failed checks: " + ", ".join(errors))


if __name__ == "__main__":
    main()
