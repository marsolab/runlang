#!/usr/bin/env python3
"""Run the same fixtures through both production backends and compare to goldens."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
# Each observation includes both streams and an exit status of zero.
CASES = {
    "range_switch.run": (b"-1\n4\n60 2\n9223372036854775806\n5\n2\n20\n21\n22\n23\n1\n2\n10 11 12\n1\n2\n", b""),
    "defer.run": (b"10\n21\n22\n30\n3\n11\n2\n30\ninner kept!\nouter kept\nkept!\n202 ok\n51\n40\n41\n60\n", b""),
    "string_switch.run": (b"1 2 1 3 4\n90\n", b"subject\n" * 5),
    "named_switch.run": (b"1 2 2 3 4 5\n", b""),
    "iteration.run": (b"0 65\nnext 0\nnext 1\n3 38634\nnext 3\n6 128512\nnext 6\n10 0\nnext 10\n"
                      b"input\n0 195\n2 0\n233\n195\n169\n0 65533\n1 65533\n2 65533\n5 65533\n", b""),
}

# Check both semantic errors and native lowering diagnostics before object emission.
REJECTIONS = [
    ("for i,j in 0..4 {}", "expected one binding and closed range bounds"),
    ("for i in (0..) {}", "expected one binding and closed range bounds"),
    ("defer 3+4", "native defer requires a call"),
    ("switch 2 { 1, 2 :: {}\n 2 :: {} }", "duplicate switch pattern"),
    ("var x = 1\n switch x { x :: {} }", "expected literal switch pattern"),
    ("switch 4 { code :: {}\n 4 :: {} }", "duplicate switch pattern"),
    ("var code = 1\n switch code { code :: {} }", "expected literal switch pattern"),
    ("switch 4 { dynamic :: {} }", "expected literal switch pattern"),
    ("switch 4 { writable :: {} }", "expected literal switch pattern"),
]


def invoke(args, work, env):
    return subprocess.run(args, cwd=work, env=env, capture_output=True, timeout=60)


def verify(compiler, prefix, zig, work):
    native_env = dict(os.environ, PATH="", RUN_RUNTIME_PREFIX=str(prefix))
    c_env = dict(native_env, PATH=str(zig.parent) + os.pathsep + os.environ.get("PATH", ""))
    for name, (stdout, stderr) in CASES.items():
        for backend, flags, env in [("C", [], c_env), ("native", ["--backend=native"], native_env)]:
            app = work / f"{name}-{backend}"
            built = invoke([compiler, "build", *flags, "--runtime-prefix", prefix, "-o", app, HERE / name], work, env)
            if built.returncode:
                raise RuntimeError(f"{name} {backend} build: {built.stderr!r}")
            result = invoke([app], work, env)
            if (result.returncode, result.stdout, result.stderr) != (0, stdout, stderr):
                raise AssertionError(f"{name} {backend}: {result.returncode}, {result.stdout!r}, {result.stderr!r}")
        print(f"PASS {name} (native and C)", flush=True)

    patterns = invoke([compiler, "ir", HERE / "named_switch.run"], work, c_env)
    classify = patterns.stdout.partition(b"fn run_main__classify ")[2].partition(b"fn ")[0]
    globals_ = [line.split()[1] for line in patterns.stdout.splitlines() if line.startswith(b"global ")]
    if (patterns.returncode or not classify or not globals_ or
            any(b"local_get " + slot + b" " in classify for slot in globals_)):
        raise AssertionError(f"switch must fold named literals: {patterns.stderr!r} {classify!r}")

    for body, reason in REJECTIONS:
        source = work / "unsupported.run"
        source.write_text("package main\nlet code = 4\nlet dynamic = code + 1\nvar writable = 4\n"
                          "pub fun main() {\n" + body + "\n}\n")
        obj = work / "unsupported.o"
        for existing in (False, True):
            if existing:
                obj.write_bytes(b"keep previous object")
            rejected = invoke([compiler, "build", "--backend=native", "-c", "--runtime-prefix",
                               prefix, "-o", obj, source], work, native_env)
            if rejected.returncode <= 0 or reason.encode() not in rejected.stderr:
                raise AssertionError(f"{body}: {rejected.returncode}, {rejected.stderr!r}")
            if (obj.read_bytes() if obj.exists() else None) != (b"keep previous object" if existing else None):
                raise AssertionError("failed compilation modified destination")
        obj.unlink()
    print(f"PASS {len(REJECTIONS)} unsupported inputs, with new and existing output paths")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--compiler", type=Path)
    parser.add_argument("--zig", type=Path, default=shutil.which("zig"))
    args = parser.parse_args()
    if not args.zig:
        parser.error("supply --zig for C reference builds")
    prefix = args.prefix.resolve()
    (ROOT / ".zig-cache").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / ".zig-cache") as directory:
        verify((args.compiler or prefix / "bin/run").resolve(), prefix, Path(args.zig).resolve(), Path(directory))


if __name__ == "__main__":
    main()
