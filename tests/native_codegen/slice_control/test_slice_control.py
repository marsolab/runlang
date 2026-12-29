#!/usr/bin/env python3
"""Compare slice iteration with C and observe lexical cleanup on a native host."""
import argparse
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
EXPECTED = b"source\n21\n0 7\n1 13\n3\n0 first\n1 next\nreturn next!\nnext!\nfalse\ntrue\n0\n255\n0\n32767\n"
STALE = b"run: use-after-free detected (memory has been freed)\n"


def invoke(args, cwd, env=None, check=True):
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, timeout=60)
    if check and result.returncode:
        raise RuntimeError(f"{args} exited {result.returncode}: {result.stderr!r}")
    return result


def verify(compiler, prefix, zig, work):
    native_env = dict(os.environ, PATH="")
    c_env = dict(os.environ, PATH=str(zig.parent) + os.pathsep + os.environ.get("PATH", ""))
    build = [compiler, "build", "--runtime-prefix", prefix]
    for flags, env, label in [([], c_env, "C"), (["--backend=native"], native_env, "native")]:
        for name, expected in [
            ("iteration", (0, EXPECTED, b"")),
            ("stale", (-signal.SIGABRT, b"", STALE)),
        ]:
            app = work / f"{label}-{name}"
            invoke([*build, *flags, "-o", app, HERE / (name + ".run")], work, env)
            result = invoke([app], work, env, check=False)
            observed = (result.returncode, result.stdout, result.stderr)
            if observed != expected:
                raise AssertionError(f"{label} {name}: expected {expected!r}, got {observed!r}")
        print(f"PASS {label} iteration output and stale-generation signal", flush=True)

    ext = ".dylib" if sys.platform == "darwin" else ".so"
    runtime = prefix / "lib" / ("librunrt-link" + ext)
    obj = work / "lifetime.o"
    probe = work / "probe"
    invoke([*build, "--backend=native", "-c", "-o", obj, HERE / "lifetime.run"], work, native_env)
    invoke([zig, "cc", "-I", prefix / "include/run", HERE / "probe.c", obj, runtime,
            "-Wl,-rpath," + str(runtime.parent), "-ldl", "-o", probe], work)
    invoke([probe], work)
    print("PASS 25 calls, 600 lexical lifetime samples, one frame per slice call and zero for scalar code")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--compiler", type=Path)
    parser.add_argument("--zig", type=Path, default=shutil.which("zig"))
    args = parser.parse_args()
    if not args.zig or sys.platform not in ("darwin", "linux"):
        parser.error("this native probe requires Zig and a macOS or Linux host")
    prefix = args.prefix.resolve()
    cache = ROOT / ".zig-cache"
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as scratch:
        verify((args.compiler or prefix / "bin/run").resolve(), prefix, Path(args.zig).resolve(), Path(scratch))


if __name__ == "__main__":
    main()
