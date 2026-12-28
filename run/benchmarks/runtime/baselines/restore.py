"""Rebuild the Git and working-tree references in a new directory."""

import argparse
import gzip
import hashlib
import os
from pathlib import Path
import subprocess as sp

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
REPO = ROOT.parent
BASE = "8d7c50030efaa457b624ed44f7d9f68b42bd0b6f"
PRE_POLICY = "01f3d9cd30b251acec03875350a8f1be296be36a"
PATCH = "e160445fe18ddb007cbcd3dec69fbf9de7cc294e36df1569431b2309840867ad"
PARTS = ["build.zig", "build.zig.zon", "build_tools.zig", "bootstrap", "src", "stage1",
         "stdlib", "benchmarks", "examples", "tests", "tools", "zig-pkg"]


def archive(work, label, rev, paths):
    tree = work / label
    tree.mkdir()
    tar = work / (label + ".tar")
    sp.run(["git", "archive", "--format=tar", "-o", tar, rev, *paths], cwd=REPO, check=True)
    sp.run(["tar", "-xf", tar], cwd=tree, check=True)
    tar.unlink()
    return tree


def restore(work, jobs):
    if sp.check_output(["zig", "version"], text=True).strip() != "0.16.0":
        raise SystemExit("Use Zig 0.16.0 for these revisions")
    patch = gzip.decompress((HERE / "initial.patch.gz").read_bytes())
    if hashlib.sha256(patch).hexdigest() != PATCH:
        raise SystemExit("corrupt initial source patch")
    work.mkdir(parents=True)
    c = archive(work, "C", BASE, PARTS)
    initial = archive(work, "First", BASE, PARTS)
    archive(work, "PrePolicy", PRE_POLICY, ["src/runtime"])
    sp.run(["git", "apply", "-"], input=patch, cwd=initial, check=True,
           env=dict(os.environ, GIT_CEILING_DIRECTORIES=str(work)))
    build = ["zig", "build", "-Doptimize=ReleaseFast", f"-j{jobs}"]
    sp.run(build, cwd=c, check=True)

    # The initial working tree was never committed. Its source delta excludes
    # all generated C, binaries and third-party sources. Rebuild its compiler
    # using the Git compiler and keep the old SDK intact.
    sdk = work / "sdk"
    (sdk / "share/run").mkdir(parents=True)
    for child in ("bin", "lib", "include"):
        (sdk / child).symlink_to(c / "zig-out" / child, target_is_directory=True)
    (sdk / "share/run/stdlib").symlink_to(initial / "stdlib", target_is_directory=True)
    compiler = work / "intermediate"
    sp.run([c / "zig-out/bin/run", "build", "-o", compiler, initial / "stage1"], check=True)
    command = [compiler, "build", "--runtime-prefix", sdk]
    seed = initial / "bootstrap/run.c"
    sp.run([*command, "--emit-c-only", seed, initial / "stage1"], check=True)
    checksum = (initial / "bootstrap/SHA256SUMS").read_text().split()[0]
    if hashlib.sha256(seed.read_bytes()).hexdigest() != checksum:
        raise SystemExit("initial compiler did not reproduce its recorded seed")
    rt = initial / "src/runtime"
    for name in ("core", "policy.run", "scalar.run"):
        out = rt / f"run_{Path(name).stem}_snapshot.inc"
        sp.run([*command, "-c", "--emit-c-only", out, rt / name], check=True)
    sp.run(build, cwd=initial, check=True)
    for tree in (c, initial):
        sp.run([*build, "test-runtime"], cwd=tree, check=True)
    print("Verified", c, initial, work / "PrePolicy")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="new directory for both builds")
    parser.add_argument("-j", type=int, default=6)
    args = parser.parse_args()
    restore(args.directory.resolve(), args.j)
