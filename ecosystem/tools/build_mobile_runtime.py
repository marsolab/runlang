#!/usr/bin/env python3
"""Compatibility CLI for the Run source SDK installer. No platform toolchain is needed."""
import argparse
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2] / "run"
IOS = {
    "ios-arm64": "aarch64-ios",
    "ios-simulator-arm64": "aarch64-ios-simulator",
    "ios-simulator-x86_64": "x86_64-ios-simulator",
}
ANDROID = {
    "android-arm64-v8a": "aarch64-linux-android",
    "android-armeabi-v7a": "arm-linux-androideabi",
    "android-x86_64": "x86_64-linux-android",
    "android-x86": "x86-linux-android",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT / "zig-out/bin" /
                        ("run.exe" if os.name == "nt" else "run"))
    parser.add_argument("--target", required=True, choices=[*IOS, *ANDROID])
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--android-api", default="29")
    parser.add_argument("--ios-min", default="15.0")
    for option in ("--ndk", "--zig", "--zig-pkg"):
        parser.add_argument(option, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.target in IOS:
        triple, ext, minimum = IOS[args.target], "dylib", ["--ios-min", args.ios_min]
    else:
        triple, ext, minimum = ANDROID[args.target], "so", ["--android-api", args.android_api]
    result = subprocess.run([args.compiler.resolve(), "install", "--runtime-only", "--target", triple,
                             "--prefix", args.output.resolve(), *minimum, ROOT], env=dict(os.environ, PATH=""))
    if result.returncode:
        raise SystemExit(result.returncode)
    print(args.output / "lib" / f"librunrt-link.{ext}")


if __name__ == "__main__":
    main()
