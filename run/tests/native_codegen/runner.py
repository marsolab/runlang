#!/usr/bin/env python3
"""Test an installed Run compiler and its target SDKs through the public CLI.

Host smoke: runner.py --prefix zig-out --zig /path/to/zig
Cross matrix: add --matrix --llvm-bin /path/to/llvm/bin. Add --sdk
TRIPLE=PREFIX to link that target's application or mobile shared library.
--linux-image IMAGE executes Linux apps and C callers in a cached Docker image.
--runner 'TRIPLE=COMMAND ...' invokes COMMAND with the absolute path to an
executable (the C consumer on mobile). It must propagate stdout, stderr and
exit status. Pass --artifacts DIR to retain the outputs for inspection.
For WASI use Node with --no-warnings and tests/linker/wasi_command.cjs.
"""
import argparse
from contextlib import nullcontext
import os
import platform
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
OUTPUT = b"4294967455\n16\n-21474836501\n-9223372036854775807\n14\n50\n41\n"
TARGETS = (
    "aarch64-macos", "x86_64-macos", "aarch64-linux-gnu", "x86_64-linux-gnu",
    "aarch64-windows-gnu", "x86_64-windows-gnu", "wasm32-wasi", "wasm32-freestanding",
    "aarch64-ios", "aarch64-ios-simulator", "x86_64-ios-simulator",
    "aarch64-linux-android", "arm-linux-androideabi", "x86-linux-android", "x86_64-linux-android",
)
EXPORTS = {"run_main__" + name for name in ("weighted", "compute", "relation", "countdown", "ping")}


def command(args, cwd, env=None):
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, timeout=120)


def success(args, cwd, env=None):
    p = command(args, cwd, env)
    if p.returncode:
        raise ValueError(f"{shlex.join(map(str, args))}: status {p.returncode}\n"
                         + (p.stderr + p.stdout).decode(errors="replace"))
    return p


def observe(args, cwd, stdout, windows=False):
    p = success(args, cwd)
    expected = (stdout, stdout.replace(b"\n", b"\r\n")) if windows else (stdout,)
    if p.stdout not in expected or p.stderr:
        raise ValueError(f"{args}: stdout={p.stdout!r}, stderr={p.stderr!r}")
    return p.stdout


def tool(*names):
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    raise ValueError("missing inspection tool: " + " or ".join(names))


def inspect_object(obj, opts, target):
    symbols = success([opts.nm, "-g", obj], obj.parent).stdout.decode()
    public = {m.group(1).removeprefix("_") for m in
              re.finditer(r"^\s*[\da-fA-F]+\s+T\s+(\S+)\s*$", symbols, re.M)}
    if public != EXPORTS:
        raise ValueError(f"incorrect object exports for {target}:\n{symbols}")
    info = success([opts.readobj, "--file-headers", "--relocs", obj], obj.parent).stdout.decode()
    arch, os_name, *_ = target.split("-")
    fmt = {"ios": "Mach-O", "macos": "Mach-O", "windows": "COFF", "linux": "elf",
           "wasi": "WASM", "freestanding": "WASM"}[os_name]
    reported_arch = "i386" if arch == "x86" else arch
    if not re.search(r"^Arch: " + reported_arch + r"$", info, re.M) or not re.search("^Format: " + fmt, info, re.M):
        raise ValueError(f"wrong object header for {target}:\n{info}")
    # A relocation table alone could contain only debug records. Require a call
    # to a known public symbol and its ABI-specific instruction relocation.
    kinds = {"Mach-O": {"x86_64": "X86_64_RELOC_BRANCH", "aarch64": "ARM64_RELOC_BRANCH26"},
             "COFF": {"x86_64": "IMAGE_REL_AMD64_REL32", "aarch64": "IMAGE_REL_ARM64_BRANCH26"},
             "elf": {"x86_64": "R_X86_64_(?:PLT32|PC32)", "aarch64": "R_AARCH64_CALL26",
                     "arm": "R_ARM_CALL", "x86": "R_386_(?:PLT32|PC32)"},
             "WASM": {"wasm32": "R_WASM_FUNCTION_INDEX_LEB"}}
    call = re.search(kinds[fmt][arch] + r".*\b_?run_main__weighted\b", info)
    if not call:
        raise ValueError(f"missing eight-argument call relocation for {target}:\n{info}")
    print(f"  {target}: {fmt} {arch}, {len(EXPORTS)} exports, {call[0]}", flush=True)


def cli(opts, directory, flags, native):
    env = dict(os.environ)
    env.pop("RUN_RUNTIME_PREFIX", None)
    env["PATH"] = "" if native else str(opts.zig.parent) + os.pathsep + env.get("PATH", "")
    return command([opts.compiler, "build", *(["--backend=native"] if native else []), *flags], directory, env)


def build(opts, directory, target, source, out, native=True, object_only=False, shared=False):
    flags = []
    if object_only:
        flags.append("-c")
    if shared:
        flags.append("--shared")
    if target:
        flags += ["--target", target]
    prefix = opts.sdks.get(target, opts.prefix)
    if out:
        flags += ["-o", out]
    p = cli(opts, directory, [*flags, "--runtime-prefix", prefix, source], native)
    if p.returncode:
        raise ValueError(f"build failed ({p.returncode}) for {source} on {target or 'host'}: "
                         + p.stderr.decode(errors="replace"))


def rejections(opts, d):
    source = d / "rejected.run"
    source.write_text("package library\npub fun echo(v string) string { return v }\n")
    obj = d / "reject.o"
    bool_param = d / "bool_param.run"
    bool_param.write_text("package library\npub fun flag(x bool) int { return if x :: 1 else 0 }\n")
    cases = [(["-c", source], r"string|signature|type|scalar"),
             (["-c", bool_param], r"bool|signature|type|scalar"),
             (["-c", "--target", "riscv64-linux-gnu", HERE / "mathbox"], r"target|architecture"),
             (["-c", "--emit-c", d / "unexpected.c", HERE / "mathbox"], r"emit|incompatible|output")]
    for args, reason in cases:
        for existing in (False, True):
            if existing:
                obj.write_bytes(b"previous object")
            p = cli(opts, d, ["-o", obj, *args], True)
            if p.returncode <= 0 or not re.search(reason, p.stderr.decode(errors="replace"), re.I):
                raise ValueError(f"expected diagnostic for {args}: {p.returncode}, {p.stderr!r}")
            if (d / "unexpected.c").exists() or (obj.read_bytes() if obj.exists() else None) != (
                    b"previous object" if existing else None):
                raise ValueError(f"failed build modified output for {args}")
            obj.unlink(missing_ok=True)
    # Use a disposable SDK to test output aliases without risking the installation.
    sdk = d / "collision-sdk"
    catalog = sdk / "share/run/stdlib/packages.txt"
    catalog.parent.mkdir(parents=True)
    content = (opts.prefix / "share/run/stdlib/packages.txt").read_bytes()
    catalog.write_bytes(content)
    source.write_text("package main\npub fun main() {}\n")
    alias = d / "catalog-alias.o"
    os.link(catalog, alias)
    for destination in (catalog, alias):
        p = cli(opts, d, ["-c", "--runtime-prefix", sdk, "-o", destination, source], True)
        if p.returncode != 1 or b"collides" not in p.stderr or destination.read_bytes() != content:
            raise ValueError(f"SDK catalog collision at {destination}: {p.stderr!r}")
    print("  unsupported signatures, target and C output rejected; destinations preserved", flush=True)


def host_target():
    arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(platform.machine().lower(), platform.machine().lower())
    return arch + "-" + {"Darwin": "macos", "Linux": "linux", "Windows": "windows"}[platform.system()]


def mobile(opts, d, target):
    ios = "-ios" in target
    library = d / ("libmathbox.dylib" if ios else "libmathbox.so")
    build(opts, d, target, HERE / "mathbox", library, shared=True)
    rt_name = "librunrt-link." + ("dylib" if ios else "so")
    shutil.copy2(opts.sdks[target] / "lib" / rt_name, d / rt_name)
    probe = d / "probe"
    if ios and shutil.which("xcrun"):
        arch = target.split("-")[0].replace("aarch64", "arm64")
        simulator = "simulator" in target
        apple_target = arch + "-apple-ios15" + ("-simulator" if simulator else "")
        sdk = "iphonesimulator" if simulator else "iphoneos"
        success(["xcrun", "--sdk", sdk, "clang", "-target", apple_target, HERE / "caller.c",
                 library, "-Wl,-rpath,@executable_path", "-o", probe], d)
        print(f"  {target}: Apple SDK linked independent ABI consumer")
    elif not ios and opts.android_sysroot:
        arch = target.split("-")[0]
        multi = {"arm": "arm-linux-androideabi", "x86": "i686-linux-android"}.get(arch, target)
        triple = "armv7a-linux-androideabi" if arch == "arm" else multi
        sdk = opts.android_sysroot.resolve()
        lib = sdk / "usr/lib" / multi / str(opts.android_api)
        success([tool("clang"), "--target=" + triple + str(opts.android_api), "--sysroot=" + str(sdk),
                 "-isystem", sdk / "usr/include" / multi, "-fPIE", "-c", HERE / "caller.c",
                 "-o", "caller.o"], d)
        loader = "linker64" if arch in ("x86_64", "aarch64") else "linker"
        success([opts.zig, "ld.lld", "-pie", "--dynamic-linker", "/system/bin/" + loader,
                 "--allow-shlib-undefined", "-o", probe, lib / "crtbegin_dynamic.o", "caller.o",
                 library, "-L" + str(lib), "-lc", lib / "crtend_android.o"], d)
        print(f"  {target}: NDK linked independent ABI consumer")
    else:
        print(f"  {target}: shared library linked; consumer SDK unavailable")
        if target in opts.runners:
            raise ValueError("runner supplied without consumer SDK")
        return
    if target in opts.runners:
        observe([*opts.runners[target], probe], d, b"ABI OK\n")
        print(f"  {target}: executed shared-library consumer")
    else:
        print(f"  {target}: runtime execution not selected")


def link_consumer(opts, d, objects, exe, prefix, windows, target=None):
    system = ["-lws2_32", "-lmswsock"] if windows else ["-lpthread"]
    if target == "wasm32-wasi":
        system = []
    names = ("runrt.lib", "runxev.lib") if windows else ("librunrt.a", "librunxev.a")
    libs = [prefix / "lib" / name for name in names]
    flags = ["-target", target] if target else []
    success([opts.zig, "cc", *flags, "-fsanitize=undefined", *objects, *libs, *system, "-o", exe], d)


def linux_execute(opts, target, d, app, caller):
    arch = "arm64" if target.startswith("aarch64-") else "amd64"
    rt = opts.sdks[target] / "lib"
    container = [tool("docker"), "run", "--rm", "--pull=never", "--network", "none",
                 "--platform", "linux/" + arch, "-e", "LD_LIBRARY_PATH=/sdk",
                 "-v", f"{rt}:/sdk:ro", "-v", f"{d}:/qa:ro", opts.linux_image]
    observe([*container, "/qa/" + app.name], d, OUTPUT)
    observe([*container, "/qa/" + caller.name], d, b"ABI OK\n")
    print(f"  {target}: locally cached {opts.linux_image} ran app and C ABI consumer", flush=True)


def matrix_row(opts, work, target):
    label = target or host_target()
    d = work / (target or "host")
    d.mkdir()
    obj = d / ("library.o" if target else "mathbox.o")
    build(opts, d, target, HERE / "mathbox", obj if target else None, object_only=True)
    if opts.readobj:
        inspect_object(obj, opts, label)
    if target == "wasm32-freestanding":
        module = d / "entry.wasm"
        entry = HERE / "freestanding.run"
        # Exercise -c independently even if production linking fails on the
        # module entry point. Zig's linker consumes the installed Run output.
        entry_obj = d / "entry.o"
        build(opts, d, target, entry, entry_obj, object_only=True)
        independent = d / "independent.wasm"
        success([opts.zig, "wasm-ld", "--no-entry", "--export=run_main__result",
                 entry_obj, "-o", independent], d)
        if shutil.which("node"):
            observe([tool("node"), HERE / "wasm.cjs", independent], d, b"ABI OK\n")
            print("  wasm32-freestanding: independent LLD/Node object consumer passed", flush=True)
        build(opts, d, target, entry, module)
        library_module = d / "mathbox.wasm"
        build(opts, d, target, HERE / "mathbox", library_module)
        if shutil.which("node"):
            observe([tool("node"), HERE / "wasm.cjs", module], d, b"ABI OK\n")
            observe([tool("node"), HERE / "wasm.cjs", library_module, "library"], d, b"ABI OK\n")
            print("  wasm32-freestanding: Node executed the production module and entry-free library")
        else:
            print("  wasm32-freestanding: linked; Node unavailable")
        return
    if target and target not in opts.sdks:
        print(f"  {label}: object inspected; no executable SDK selected")
        return

    if target and ("-ios" in target or "android" in target):
        mobile(opts, d, target)
        return
    windows = "windows" in label
    suffix = ".exe" if windows else ""
    app = d / ("app" + suffix)
    build(opts, d, target, HERE / "app.run", app if target else None)
    if windows:
        prefix = opts.sdks.get(target, opts.prefix)
        shutil.copy2(prefix / "bin/runrt-link.dll", d / "runrt-link.dll")
    if target:
        prefix = opts.sdks[target]
        caller = d / ("caller" + suffix)
        if target.endswith("-linux-gnu"):
            success([opts.zig, "cc", "-target", target, HERE / "caller.c", obj,
                     "-L" + str(prefix / "lib"), "-lrunrt-link", "-o", caller], d)
        else:
            link_consumer(opts, d, [HERE / "caller.c", obj], caller, prefix, windows, target)
        print(f"  {target}: app and independent C ABI consumer linked", flush=True)
        if opts.linux_image and target.endswith("-linux-gnu"):
            linux_execute(opts, target, d, app, caller)
        elif target in opts.runners:
            observe([*opts.runners[target], app], d, OUTPUT, windows)
            observe([*opts.runners[target], caller], d, b"ABI OK\n", windows)
            print(f"  {label}: executed app and C ABI consumer", flush=True)
        else:
            print(f"  {label}: app linked; no execution runner selected")
        return

    native_stdout = observe([app], d, OUTPUT, windows)
    reference = d / ("reference" + suffix)
    build(opts, d, None, HERE / "app.run", reference, native=False)
    if native_stdout != observe([reference], d, OUTPUT, windows):
        raise ValueError("native and default C executable stdout differ")
    c_obj = d / "reference.o"
    build(opts, d, None, HERE / "mathbox", c_obj, native=False, object_only=True)
    rejections(opts, d)
    main = d / "caller.o"
    success([opts.zig, "cc", "-c", HERE / "caller.c", "-o", main], d)
    for library in [obj, c_obj]:
        caller = d / (library.stem + "-caller" + suffix)
        link_consumer(opts, d, [main, library], caller, opts.prefix, windows)
        observe([caller], d, b"ABI OK\n", windows)
    print("  host native and default C: both apps and both C consumers passed", flush=True)


def target_setting(value):
    target, sep, setting = value.partition("=")
    if target not in TARGETS or not sep or not setting.strip():
        raise argparse.ArgumentTypeError("expected TRIPLE=VALUE for a supported target")
    return target, setting


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--zig", type=Path, default=shutil.which("zig"))
    parser.add_argument("--target", choices=TARGETS, action="append", default=[])
    parser.add_argument("--sdk", type=target_setting, action="append", default=[], metavar="TRIPLE=PREFIX")
    parser.add_argument("--runner", type=target_setting, action="append", default=[], metavar="TRIPLE=COMMAND")
    parser.add_argument("--artifacts", type=Path, help="retain outputs in a new directory")
    parser.add_argument("--matrix", action="store_true", help="inspect all 15 public cross targets")
    parser.add_argument("--llvm-bin", type=Path, help="directory containing llvm-nm and llvm-readobj")
    parser.add_argument("--android-sysroot", type=Path, help="optional NDK sysroot for the Bionic C consumer")
    parser.add_argument("--linux-image", help="run Linux apps and C ABI probes in this locally cached Docker image")
    parser.add_argument("--android-api", type=int, default=29)
    opts = parser.parse_args()
    opts.prefix = opts.prefix.resolve()
    if not opts.zig or not opts.zig.is_file():
        parser.error("supply --zig for reference builds and independent C consumers")
    opts.zig = opts.zig.resolve()
    opts.compiler = opts.prefix / ("bin/run.exe" if os.name == "nt" else "bin/run")
    if not opts.compiler.is_file():
        parser.error("installed compiler missing: " + str(opts.compiler))
    opts.sdks = {k: Path(v).resolve() for k, v in opts.sdk}
    opts.runners = {k: shlex.split(v) for k, v in opts.runner}
    opts.readobj = None
    if opts.llvm_bin or opts.target or opts.matrix or opts.sdks or opts.runners:
        opts.nm = str(opts.llvm_bin / "llvm-nm") if opts.llvm_bin else tool("llvm-nm", "nm")
        opts.readobj = str(opts.llvm_bin / "llvm-readobj") if opts.llvm_bin else tool("llvm-readobj")
    if set(opts.runners) - set(opts.sdks):
        parser.error("supply a supported target for --sdk and a matching SDK for each --runner")
    if opts.matrix:
        opts.target.extend(TARGETS)
    failed = []
    if opts.artifacts:
        opts.artifacts = opts.artifacts.resolve()
        opts.artifacts.mkdir(parents=True)
    work = nullcontext(opts.artifacts) if opts.artifacts else tempfile.TemporaryDirectory(dir=HERE, prefix=".qa-")
    with work as scratch:
        for target in [None, *dict.fromkeys([*opts.target, *opts.sdks, *opts.runners])]:
            label = target or "host"
            print(f"Testing {label}", flush=True)
            try:
                matrix_row(opts, Path(scratch), target)
            except (ValueError, OSError, subprocess.TimeoutExpired) as e:
                failed.append(label)
                print(f"FAIL {label}: {e}", file=sys.stderr, flush=True)
    if failed:
        sys.exit("Failed targets: " + ", ".join(failed))


if __name__ == "__main__":
    main()
