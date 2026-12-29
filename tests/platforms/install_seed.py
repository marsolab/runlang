#!/usr/bin/env python3
"""Install the compiler from a generation-1 seed that was compiled elsewhere.

  install_seed.py --seed run-seed.exe --prefix run-out

Does what bootstrap/native.py does after its host C compilation: check that
bootstrap/run.c still matches bootstrap/SHA256SUMS (the seed must have been built
from it), copy the seed to PREFIX/bin and run `run-seed install` with an empty
PATH. Use it when the C compiler cannot run on the machine that executes Run, for
example a seed cross-compiled for Windows Arm64.
"""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--seed", required=True, type=Path)
    cli.add_argument("--prefix", required=True, type=Path)
    args = cli.parse_args()
    snapshot = ROOT / "bootstrap/run.c"
    want = (ROOT / "bootstrap/SHA256SUMS").read_text().split()[0]
    if hashlib.sha256(snapshot.read_bytes()).hexdigest() != want:
        raise SystemExit("bootstrap/run.c differs from the reviewed checksum")
    suffix = ".exe" if os.name == "nt" else ""
    bindir = args.prefix.resolve() / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    seed = bindir / ("run-seed" + suffix)
    shutil.copyfile(args.seed, seed)
    seed.chmod(0o755)
    with tempfile.TemporaryDirectory(prefix=".seed-", dir=args.prefix.resolve()) as tmp:
        env = {"PATH": "", "HOME": tmp, "TMPDIR": tmp, "RUN_MAXPROCS": "1"}
        if os.name == "nt":
            env.update(SystemRoot=os.environ["SystemRoot"], TMP=tmp, TEMP=tmp)
        print(f"Generation 1 taken from {args.seed}", flush=True)
        subprocess.run([seed, "install", "--prefix", args.prefix.resolve(), ROOT], cwd=tmp, env=env, check=True)
        subprocess.run([bindir / ("run" + suffix), "--version"], cwd=tmp, env=env, check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
