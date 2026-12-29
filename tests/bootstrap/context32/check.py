"""Run Android i386/ARMv7 context objects under QEMU or a native Linux CPU.

mise exec zig@0.16.0 -- python3 tests/bootstrap/context32/check.py --docker

Docker uses one Alpine image per CPU for the musl test driver. The DSO under
test consists of the actual Android-target assembly and has no libc dependency.
To run without Docker, pass a suitable QEMU_LD_PREFIX and install qemu-user.
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
RUNTIME = ROOT / "stage0/runtime"
CACHE = ROOT / ".zig-cache"


def check(name, linux, android, flags, platform, qemu, args):
    with tempfile.TemporaryDirectory(dir=CACHE, prefix=f"context-{name}-") as tmp:
        env = dict(os.environ, ZIG_GLOBAL_CACHE_DIR=str(CACHE / "context32-global"),
                   ZIG_LOCAL_CACHE_DIR=str(CACHE / "context32-local"))
        zig = shutil.which("zig")
        subprocess.run([zig, "cc", "-target", android, *flags, "-shared", "-nostdlib",
                        "-fPIC", "-Wl,-soname,libctx.so", RUNTIME / f"run_context_{name}.S",
                        "-o", "libctx.so"], cwd=tmp, env=env, check=True)
        # The i386 register probe sets EBX to a sentinel across the call. The
        # non-PIE executable uses absolute PLT slots for that call. The DSO's
        # trampoline separately exercises its own PIC GOT/PLT for run_g_exit.
        subprocess.run([zig, "cc", "-target", linux, *flags, "-dynamic", "-rdynamic", "-O2",
                        "-fno-pie", "-no-pie", "-D_GNU_SOURCE", "-I", RUNTIME, HERE / "switch.c",
                        HERE / "registers.S", "-L.", "-lctx", "-o", "client"], cwd=tmp,
                       env=env, check=True)
        if args.docker:
            cmd = ["docker", "run", "--rm", "--network=none", "--platform", platform,
                   "-v", f"{tmp}:/fixture:ro", "-e", "LD_LIBRARY_PATH=/fixture",
                   args.image, "/fixture/client"]
        else:
            cmd = [qemu, "-E", f"LD_LIBRARY_PATH={tmp}", "./client"]
        result = subprocess.run(cmd, cwd=tmp, env=env, capture_output=True, text=True, timeout=60)
        if result.returncode or result.stdout != "256 checked yields, 2 trampoline exits\n":
            raise RuntimeError(f"{name}: {result.returncode}\n{result.stdout}{result.stderr}")
        print(f"{name}: {result.stdout.strip()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docker", action="store_true")
    parser.add_argument("--image", default="alpine:latest")
    args = parser.parse_args()
    CACHE.mkdir(exist_ok=True)
    check("i386", "x86-linux-musl", "x86-linux-android", ["-msse2"], "linux/386", "qemu-i386", args)
    check("armv7", "arm-linux-musleabihf", "arm-linux-androideabi", ["-mcpu=cortex_a9"],
          "linux/arm/v7", "qemu-arm", args)
