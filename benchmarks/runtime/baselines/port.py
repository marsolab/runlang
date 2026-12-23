"""Recreate the intermediate Run installation for a four-way comparison."""

import argparse
import gzip
import hashlib
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile

from restore import BASE, HERE, ROOT, archive

PATCH = "4588ad4de3b134fad41f1e63cc0ad6de11fd0db6268fa1be195704556db2d770"
SEED = "8a5ac0bd16d898fc25fe5b10eebb17ec58a00c2ff404dd47a69f6e12d8e736f6"
RUNTIME = "e186127ec9c75bb4eeba44600cb645c465ba559600b9ef8924d148c01d5e3054"


def sources(work):
    # Omit the previous implementation and all translations. This patch
    # contains only the inputs that changed for building this installation.
    paths = [
        "build.zig", "build.zig.zon", "build_tools.zig", "bootstrap/SHA256SUMS",
        "src", "stage1", "stdlib", "benchmarks/runtime", "tests/runtime_policy/verify.py",
        "tools", ":(exclude,glob)src/runtime/*.[ch]", ":(exclude,glob)src/runtime/*.inc",
        ":(exclude,glob)src/runtime/*.zig",
    ]
    patch = gzip.decompress((HERE / "port.patch.gz").read_bytes())
    if hashlib.sha256(patch).hexdigest() != PATCH:
        raise SystemExit("corrupt intermediate source patch")
    work.mkdir(parents=True, exist_ok=True)
    tree = archive(work, "Port", BASE, paths)
    sp.run(["git", "apply", "-"], input=patch, cwd=tree, check=True,
           env=dict(os.environ, GIT_CEILING_DIRECTORIES=str(work)))
    return tree


def regenerate(tree, prefix):
    # The intermediate compiler understands the original version of the
    # runtime ABI DSL. Use it to reproduce both the seed and SDK headers.
    with tempfile.TemporaryDirectory(dir=tree) as directory:
        sdk = Path(directory)
        for child in ("include", "lib"):
            (sdk / child).symlink_to(prefix / child, target_is_directory=True)
        (sdk / "share/run").mkdir(parents=True)
        (sdk / "share/run/stdlib").symlink_to(tree / "stdlib", target_is_directory=True)
        (sdk / "bin").mkdir()
        (sdk / "bin/run-tools").symlink_to(prefix / "bin/run-tools")
        compiler = sdk / "bin/run"
        sp.run([prefix / "bin/run", "build", "-o", compiler, tree / "stage1"], check=True)
        seed = tree / "bootstrap/run.c"
        sp.run([compiler, "build", "--emit-c-only", seed, tree / "stage1"], check=True)
        if hashlib.sha256(seed.read_bytes()).hexdigest() != SEED:
            raise SystemExit("intermediate compiler did not reproduce its original seed")
        (tree / "bootstrap/SHA256SUMS").write_text(f"{SEED}  run.c\n")
        sp.run([sys.executable, "tests/runtime_policy/verify.py", "--compiler", compiler, "--update"],
               cwd=tree, check=True)
        files = sorted((tree / "src/runtime").glob("run_*"))
        data = b"".join(p.name.encode() + b"\0" + p.read_bytes() for p in files
                        if p.suffix in (".h", ".inc"))
        if hashlib.sha256(data).hexdigest() != RUNTIME:
            raise SystemExit("intermediate runtime translations changed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("references", type=Path, help="directory for the new Port subdirectory")
    parser.add_argument("--prefix", type=Path, default=ROOT / "zig-out/comparison",
                        help="comparison-sdk installation containing the C backend and Run tools")
    parser.add_argument("-j", type=int, default=6)
    args = parser.parse_args()
    if sp.check_output(["zig", "version"], text=True).strip() != "0.16.0":
        parser.error("use Zig 0.16.0")
    tree = sources(args.references.resolve())
    regenerate(tree, args.prefix.resolve())
    build = ["zig", "build", "-Doptimize=ReleaseFast", f"-j{args.j}"]
    sp.run(build, cwd=tree, check=True)
    sp.run([*build, "test-runtime"], cwd=tree, check=True)
    print("Verified", tree)


if __name__ == "__main__":
    main()
