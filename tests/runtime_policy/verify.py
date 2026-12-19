"""Verify the checked-in C translation of the isolated Run runtime policy."""

import argparse
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "src/runtime/policy.run"
SNAPSHOT = ROOT / "src/runtime/run_policy_snapshot.inc"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--compiler", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temporary:
        generated = Path(temporary) / "policy.inc"
        subprocess.run(
            [args.compiler.resolve(), "build", "-c", "--emit-c-only", generated, SOURCE],
            check=True,
            cwd=ROOT,
        )
        if generated.read_bytes() != SNAPSHOT.read_bytes():
            raise SystemExit("runtime policy snapshot differs from Run source")
    print("Run runtime policy snapshot matches compiler output")


if __name__ == "__main__":
    main()
