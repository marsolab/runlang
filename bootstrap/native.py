#!/usr/bin/env python3
"""Install the Run compiler and its source runtime from one host C invocation."""
import argparse
import hashlib
import os
from pathlib import Path
import platform
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BOOT = ROOT / "bootstrap"
ARCH = {"arm64": "aarch64", "amd64": "x86_64"}.get(platform.machine().lower(), platform.machine().lower())
WINDOWS = platform.system() == "Windows"
SUFFIX = ".exe" if WINDOWS else ""


def build_seed(cc, binary):
    if ARCH not in ("x86_64", "aarch64") or platform.system() not in ("Darwin", "Linux", "Windows"):
        raise SystemExit("The source bootstrap requires an x86-64 or Arm64 desktop host")
    snapshot = BOOT / "run.c"
    if hashlib.sha256(snapshot.read_bytes()).hexdigest() != (BOOT / "SHA256SUMS").read_text().split()[0]:
        raise SystemExit("bootstrap/run.c differs from the reviewed checksum")
    zig = Path(cc).stem == "zig"
    flags = ["-O1", "-fno-inline-functions", "-fno-stack-protector"]
    libs = []
    if WINDOWS:
        flags.append("-mstack-arg-probe")
    else:
        libs.append("-pthread")
        if platform.system() == "Linux":
            flags.append("-fstack-clash-protection")
            if zig:
                libs.append("-lunwind")
            libs += ["-ldl", "-lm"]
    driver = [cc, "cc"] if zig else [cc]
    subprocess.run([*driver, *flags, snapshot, "-o", binary, *libs], cwd=binary.parent, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, default=ROOT / "run-out")
    parser.add_argument("--cc", default=os.environ.get("CC", "zig" if WINDOWS else "cc"),
                        help="host C compiler or path to Zig, used for the seed only")
    parser.add_argument("--seed-only", action="store_true", help="install generation 1 and sources only")
    args = parser.parse_args()
    prefix = args.prefix.resolve()
    bindir = prefix / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    seed = bindir / ("run-seed" + SUFFIX)
    compiler = bindir / ("run" + SUFFIX)
    with tempfile.TemporaryDirectory(prefix=".seed-", dir=prefix) as tmp:
        private = Path(tmp)
        build_seed(args.cc, private / seed.name)
        os.replace(private / seed.name, seed)
        print(f"Generation 1 installed at {seed}", flush=True)
        env = {"PATH": "", "HOME": tmp, "TMPDIR": tmp, "RUN_MAXPROCS": "1"}
        if WINDOWS:
            env.update(SystemRoot=os.environ["SystemRoot"], TMP=tmp, TEMP=tmp)
        flags = ["--sources-only"] if args.seed_only else []
        subprocess.run([seed, "install", "--prefix", prefix, *flags, ROOT], cwd=private, env=env, check=True)
        if not args.seed_only:
            subprocess.run([compiler, "--version"], cwd=private, env=env, check=True)


if __name__ == "__main__":
    main()
