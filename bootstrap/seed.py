"""Regenerate the compiler snapshot after verifying a native self-build."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = ROOT / "bootstrap"

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("verify-seed", "update-seed"))
    parser.add_argument("compiler", type=Path)
    args = parser.parse_args()
    compiler = args.compiler.resolve()
    prefix = compiler.parent.parent
    staging = BOOTSTRAP if args.action == "update-seed" else None
    with tempfile.TemporaryDirectory(dir=staging, prefix=".seed-") as tmp:
        work = Path(tmp)
        native = work / ("run.exe" if os.name == "nt" else "run")
        first, second = work / "first.c", work / "second.c"
        def build(exe, *options):
            subprocess.run([exe, "build", "--runtime-prefix", prefix, *options, ROOT / "stage1"],
                           cwd=work, check=True)
        build(compiler, "--emit-c", first, "-o", native)
        build(native, "--emit-c-only", second)
        generated = second.read_bytes()
        if first.read_bytes() != generated:
            raise SystemExit("self-build emitted different C across generations")
        digest = hashlib.sha256(generated).hexdigest()
        manifest = f"{digest}  run.c\n"
        snapshot, checksum = BOOTSTRAP / "run.c", BOOTSTRAP / "SHA256SUMS"
        if args.action == "update-seed":
            second.replace(snapshot)
            (work / "digest").write_text(manifest)
            (work / "digest").replace(checksum)
        elif snapshot.read_bytes() != generated or checksum.read_text() != manifest:
            raise SystemExit("bootstrap snapshot is out of date; reproduce it with zig build update-seed")
        print(f"{len(generated)} bytes, SHA-256 {digest}")

if __name__ == "__main__":
    main()
