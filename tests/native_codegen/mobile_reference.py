#!/usr/bin/env python3
"""Build a comparison SDK with the platform C toolchain for differential tests.

Examples:
  python3 tests/native_codegen/mobile_reference.py --target ios-arm64 --output sdk/ios-arm64
  python3 tests/native_codegen/mobile_reference.py --target android-arm64-v8a --ndk /path/to/ndk --output sdk/arm64-v8a

Each slice contains lib/librunrt-link.{so,dylib}, include/run and share/run/stdlib.
Android also installs NDK platform link stubs in lib/android-sdk. Ship only librunrt-link.so with the app.
Instrumented library objects can use -fsanitize=undefined -fsanitize-trap=all.
Use distinct output prefixes for each architecture and platform.
"""
import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "stage0/runtime"
SOURCES = ("system", "events", "current", "trace", "posix", "scalar", "core")
IOS = {"ios-arm64": "arm64", "ios-simulator-arm64": "arm64", "ios-simulator-x86_64": "x86_64"}
# NDK target prefix and native scheduler assembly suffix.
ANDROID = {
    "android-arm64-v8a": ("aarch64-linux-android", "arm64"),
    "android-x86_64": ("x86_64-linux-android", "amd64"),
    "android-armeabi-v7a": ("armv7a-linux-androideabi", "armv7"),
    "android-x86": ("i686-linux-android", "i386"),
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
    return cc, "dylib", [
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
    clang_target, _ = ANDROID[target]
    clang = prebuilt / host / "bin/clang"
    if not clang.is_file():
        raise SystemExit(f"Missing NDK clang at {clang}")
    return [str(clang), f"--target={clang_target}{api}"], "so", [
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
    # Accept flags passed by older matrix runners. The SDK only needs clang.
    parser.add_argument("--zig", help=argparse.SUPPRESS)
    parser.add_argument("--ndk", default=os.environ.get("ANDROID_NDK_HOME"))
    parser.add_argument("--android-api", type=int, default=29)
    parser.add_argument("--ios-min", default="15.0")
    parser.add_argument("--zig-pkg", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.target in IOS:
        cc, ext, link = ios_flags(args.target, args.ios_min)
        asm = "amd64" if IOS[args.target] == "x86_64" else "arm64"
    else:
        asm = ANDROID[args.target][1]
        if not (RUNTIME / f"run_context_{asm}.S").exists():
            parser.exit(2, f"{args.target}: missing run_context_{asm}.S and matching scheduler layout\n")
        cc, ext, link = android_flags(args.target, args.ndk, args.android_api)
    lib = args.output / "lib"
    lib.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=lib) as scratch:
        artifact = Path(scratch) / f"librunrt-link.{ext}"
        units = (*SOURCES, "spawn") if args.target in ANDROID else SOURCES
        subprocess.run([*cc, "-O2", "-fPIC", "-fno-stack-protector", "-D_GNU_SOURCE",
                        "-x", "c", *(RUNTIME / f"run_{s}_snapshot.inc" for s in units),
                        "-x", "none", RUNTIME / f"run_context_{asm}.S", *link, "-o", artifact], check=True)
        if args.target in ANDROID:
            stage_android_link_stubs(cc, lib, scratch)
        include = args.output / "include/run"
        include.mkdir(parents=True, exist_ok=True)
        for header in RUNTIME.glob("*.h"):
            shutil.copyfile(header, include / header.name)
        stdlib = ROOT / "src/library"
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
