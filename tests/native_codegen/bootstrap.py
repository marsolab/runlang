#!/usr/bin/env python3
"""Exercise the machine backend without a C compiler, including Run compiling Run."""

import argparse
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[2]
CASES = {
    "interface_dispatch": b"1\n42\n42\n42\n42\n",
    "interface_dynamic": b"42\nitem\n42\n",
    "interface_signatures": b"42 45 4\n",
    "interface_sdk": b"42\n",
}


def run(argv, env, *, timeout=90, expected=None, expected_stderr=b"", observe=False):
    result = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, timeout=timeout)
    if result.returncode or (expected is not None and
                             (result.stdout != expected or result.stderr != expected_stderr)):
        raise RuntimeError(f"{argv!r}: exit {result.returncode}, "
                           f"stdout {result.stdout[:1024]!r}, stderr {result.stderr[:2048]!r}")
    if observe:
        return result.stdout, result.stderr
    return result.stdout


def verify(prefix, sources, work, *, corpus=False):
    installed = compiler = prefix / "bin/run"
    # Inside each build only the explicitly located Run binaries are available.
    # This also catches unintentional shell helpers or a fallback to zig cc.
    env = dict(os.environ, PATH="", RUN_RUNTIME_PREFIX=str(prefix))
    for key in ("CC", "CXX", "LD", "ZIG", "RUN_COMPILER"):
        env.pop(key, None)
    version = run([compiler, "--version"], env)
    runtime = ["--runtime-prefix", prefix]
    build = ["build", "--backend=native", *runtime]
    previous = None
    for generation in (1, 2):
        dest = work / f"run-{generation}"
        start = time.monotonic()
        run([compiler, *build, "-o", dest, sources], env, timeout=900)
        elapsed = time.monotonic() - start
        image = dest.read_bytes()
        digest = sha256(image).hexdigest()
        print(f"Native generation {generation}: {len(image)} bytes, SHA-256 {digest}, "
              f"{elapsed:.2f}s", flush=True)
        run([dest, "--version"], env, expected=version)
        if previous is not None and image != previous:
            raise AssertionError("Self-compilation changed the executable")
        compiler, previous = dest, image
    # A stable binary can still reproduce a frontend error. Compare the
    # direct compiler's public results with the distribution built via C.
    sample = ROOT / "tests/bootstrap/cases/interface_dynamic.run"
    for args in (["tokens"], ["ast"], ["check", *runtime], ["ir", *runtime],
                 ["ir", *runtime, "--no-dce"]):
        expected, diagnostics = run([installed, *args, sample], env, observe=True)
        run([compiler, *args, sample], env,
            expected=expected, expected_stderr=diagnostics)
    for case, expected in CASES.items():
        src = ROOT / "tests/bootstrap/cases" / (case + ".run")
        for flags in ([], ["--no-dce"]):
            dest = work / (case + ("-all" if flags else ""))
            run([compiler, *build, *flags, "-o", dest, src], env)
            run([dest], env, expected=expected)
    print(f"Direct compiler passed {len(CASES)} interface programs in both DCE modes", flush=True)
    if corpus:
        subprocess.run([sys.executable, Path(__file__).with_name("corpus.py"),
                        "--prefix", prefix, "--compiler", compiler, "--require-all"], cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--sources", type=Path, default=ROOT / "src/compiler")
    parser.add_argument("--corpus", action="store_true", help="run all fixtures with the last generation")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="run direct ") as tmp:
        verify(args.prefix.resolve(), args.sources.resolve(), Path(tmp), corpus=args.corpus)


if __name__ == "__main__":
    main()
