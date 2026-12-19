#!/usr/bin/env python3
"""Build one shared runtime SDK slice. Use Zig 0.16.0 and the target platform SDK.

Examples:
  python3 tools/build_mobile_runtime.py --target ios-arm64 --output sdk/ios-arm64
  python3 tools/build_mobile_runtime.py --target android-arm64-v8a --ndk /path/to/ndk --output sdk/arm64-v8a

Each slice contains lib/librunrt-link.{so,dylib}, include/run and share/run/stdlib.
Android also installs NDK platform link stubs in lib/android-sdk. Ship only librunrt-link.so with the app.
Instrumented library objects can use -fsanitize=undefined -fsanitize-trap=all.
Use distinct output prefixes for each architecture and platform.
"""
import argparse
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "src/runtime"
SOURCES = """alloc string slice os exec signal fmt native_string native_slice native_value native_maps native_simd native_channels native_globals native_os scheduler chan vmem map simd numa
             runtime_api policy_bridge debug_api main xev mobile_stacktrace""".split()
IOS = {"ios-arm64": "arm64", "ios-simulator-arm64": "arm64", "ios-simulator-x86_64": "x86_64"}
# NDK target prefix, Zig target, native scheduler assembly suffix.
ANDROID = {
    "android-arm64-v8a": ("aarch64-linux-android", "aarch64-linux-android", "arm64"),
    "android-x86_64": ("x86_64-linux-android", "x86_64-linux-android", "amd64"),
    "android-armeabi-v7a": ("armv7a-linux-androideabi", "arm-linux-androideabi", "armv7"),
    "android-x86": ("i686-linux-android", "x86-linux-android", "i386"),
}


def ios_flags(target, minimum):
    sdk = "iphonesimulator" if "simulator" in target else "iphoneos"
    arch = IOS[target]
    env = os.environ.copy()
    xcode = Path("/Applications/Xcode.app/Contents/Developer")
    if xcode.is_dir():
        env.setdefault("DEVELOPER_DIR", str(xcode))
    xcrun = ["xcrun", "--sdk", sdk]
    sysroot = subprocess.check_output(xcrun + ["--show-sdk-path"], text=True, env=env).strip()
    clang = subprocess.check_output(xcrun + ["--find", "clang"], text=True, env=env).strip()
    suffix = "-simulator" if sdk == "iphonesimulator" else ""
    cc = [clang, "-target", f"{arch}-apple-ios{minimum}{suffix}", "-isysroot", sysroot]
    zig_arch = "aarch64" if arch == "arm64" else arch
    return cc, f"{zig_arch}-ios.{minimum}{suffix}", "dylib", [
        "-dynamiclib", "-Wl,-dead_strip", "-install_name", "@rpath/librunrt-link.dylib"
    ]


def android_flags(target, ndk, api):
    if not ndk:
        raise SystemExit("Android requires an installed NDK. Supply --ndk or ANDROID_NDK_HOME.")
    if api < 29:
        raise SystemExit("Android runtime requires API 29 or later (ELF TLS).")
    host = {"Darwin": "darwin-x86_64", "Linux": "linux-x86_64"}.get(platform.system())
    if host is None:
        raise SystemExit("The Android SDK builder requires a macOS or Linux host.")
    prebuilt = Path(ndk) / "toolchains/llvm/prebuilt"
    if platform.system() == "Linux" and platform.machine() == "aarch64":
        host = "linux-aarch64" if (prebuilt / "linux-aarch64").is_dir() else "linux-arm64"
    clang_target, zig_target, _ = ANDROID[target]
    clang = prebuilt / host / "bin/clang"
    if not clang.is_file():
        raise SystemExit(f"Missing NDK clang at {clang}")
    return [str(clang), f"--target={clang_target}{api}"], zig_target, "so", [
        "-shared", "-Wl,-soname,librunrt-link.so,-z,defs,-z,max-page-size=16384,--gc-sections",
        "-ldl", "-lm"
    ]


def stage_android_link_stubs(cc, lib, scratch):
    # Let the NDK driver select its ABI directory and effective API level.
    # Some API levels share the preceding level's platform libraries.
    stubs = Path(scratch) / "android-sdk"
    stubs.mkdir()
    for name in ("libc.so", "libm.so", "libdl.so"):
        selected = subprocess.check_output([*cc, f"--print-file-name={name}"], text=True).strip()
        if selected == name or not Path(selected).is_file():
            raise SystemExit(f"NDK clang could not locate target platform stub {name}")
        shutil.copyfile(selected, stubs / name)
    installed = lib / "android-sdk"
    installed.mkdir(exist_ok=True)
    for stub in stubs.iterdir():
        stub.replace(installed / stub.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target", required=True, choices=[*IOS, *ANDROID])
    parser.add_argument("--output", required=True, type=Path, help="installation prefix for this slice")
    parser.add_argument("--zig", default="zig")
    parser.add_argument("--ndk", default=os.environ.get("ANDROID_NDK_HOME"))
    parser.add_argument("--android-api", type=int, default=29)
    parser.add_argument("--ios-min", default="15.0")
    parser.add_argument("--zig-pkg", type=Path, default=ROOT / "zig-pkg", help="Zig package cache")
    args = parser.parse_args()
    if args.target in IOS:
        cc, triple, ext, link = ios_flags(args.target, args.ios_min)
        asm = "amd64" if IOS[args.target] == "x86_64" else "arm64"
    else:
        asm = ANDROID[args.target][2]
        if not (RUNTIME / f"run_context_{asm}.S").exists():
            parser.exit(2, f"{args.target}: missing run_context_{asm}.S and matching scheduler layout\n")
        cc, triple, ext, link = android_flags(args.target, args.ndk, args.android_api)
    version = subprocess.check_output([args.zig, "version"], text=True).strip()
    if version != "0.16.0":
        parser.exit(2, f"Expected Zig 0.16.0 for the libxev bridge, found {version}\n")
    pkg = re.search(r'\.hash = "(libxev-[^"]+)"', (ROOT / "build.zig.zon").read_text())
    xev = args.zig_pkg / pkg[1] / "src/main.zig"
    if not xev.is_file():
        parser.exit(2, f"Missing pinned dependency {xev}; run zig build --fetch or set --zig-pkg\n")

    lib = args.output / "lib"
    lib.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=lib) as scratch:
        bridge = Path(scratch) / "bridge.o"
        cpu = []
        if asm == "armv7":
            cpu = ["-mcpu=generic+v7a+neon"]
            # On AAPCS32 the embedded task has weaker alignment than its containing
            # Completion. The epoll callback receives exactly &completion.task.
            # Apply the Zig 0.16 alignment assertion in a private copy of this pin.
            local = Path(scratch) / "libxev"
            shutil.copytree(xev.parent, local)
            epoll = local / "backend/epoll.zig"
            source = epoll.read_text()
            old = 'const c: *Completion = @fieldParentPtr("task", t);'
            if source.count(old) != 1:
                raise SystemExit("Review armv7 Completion alignment for this libxev revision")
            epoll.write_text(source.replace(old, 'const c: *Completion = @alignCast(@fieldParentPtr("task", t));'))
            xev = local / "main.zig"
        subprocess.run([args.zig, "build-obj", "-target", triple, *cpu, "-O", "ReleaseSmall", "-fPIC",
                        "-ffunction-sections", "-lc", "--dep", "xev",
                        f"-Mroot={RUNTIME}/run_xev_bridge.zig", f"-Mxev={xev}",
                        f"-femit-bin={bridge}"], check=True)
        artifact = Path(scratch) / f"librunrt-link.{ext}"
        subprocess.run([*cc, "-O2", "-fPIC", "-fno-stack-protector", "-D_GNU_SOURCE",
                        "-DRUN_SHARED_ENTRY=1", *(RUNTIME / f"run_{s}.c" for s in SOURCES),
                        RUNTIME / f"run_context_{asm}.S", bridge, *link, "-o", artifact], check=True)
        if args.target in ANDROID:
            stage_android_link_stubs(cc, lib, scratch)
        include = args.output / "include/run"
        include.mkdir(parents=True, exist_ok=True)
        for header in RUNTIME.glob("*.h"):
            shutil.copyfile(header, include / header.name)
        stdlib = ROOT / "stdlib"
        for source in [stdlib / "packages.txt", *stdlib.rglob("*.run")]:
            if source.name.endswith("_test.run"):
                continue
            dest = args.output / "share/run/stdlib" / source.relative_to(stdlib)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
        artifact.replace(lib / artifact.name)
        print(lib / artifact.name)


if __name__ == "__main__":
    main()
