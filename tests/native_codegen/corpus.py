#!/usr/bin/env python3
"""Run direct compilation on POSIX and verify fixture diagnostics, signals and output."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/bootstrap"))
from backend import expected_output, observation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--require-all", action="store_true", help="also gate newly added fixtures")
    parser.add_argument("--compiler", type=Path, help="installed Run or a directly built successor")
    parser.add_argument("--no-dce", action="store_true")
    args = parser.parse_args()
    prefix = args.prefix.resolve()
    compiler = args.compiler.resolve() if args.compiler else prefix / "bin/run"
    build = [compiler, "build", "--backend=native", "--no-color", "--runtime-prefix", prefix]
    if args.no_dce:
        build.append("--no-dce")
    fixtures = ROOT / "tests/e2e/cases"
    supported = set(Path(__file__).with_name("supported.txt").read_text().split())
    matched = set()
    rejected = 0
    uncovered = []
    with tempfile.TemporaryDirectory() as work:
        for source in sorted(fixtures.glob("*.run")):
            output = Path(work) / source.stem
            result = subprocess.run([*build, "-o", output, source],
                                    cwd=ROOT, env={**os.environ, "PATH": ""}, capture_output=True, timeout=60)
            lines = [line.strip() for line in source.read_bytes().splitlines()]
            invalid = [line.partition(b":")[2].strip() for line in lines
                       if line == b"// compile-error" or line.startswith(b"// compile-error:")]
            if result.returncode:
                if (result.returncode != 1 or result.stdout or output.exists()
                        or source.name.encode() + b":" not in result.stderr
                        or not all(reason in result.stderr for reason in invalid)):
                    raise AssertionError(f"{source.name}: unexpected build failure {observation(result)}")
                if invalid:
                    rejected += 1
                else:
                    uncovered.append(source.name)
                    print(f"{source.name}: {result.stderr.decode(errors='replace').splitlines()[0]}")
                continue
            if invalid:
                raise AssertionError(f"{source.name}: invalid input accepted")
            actual = observation(subprocess.run([output], cwd=ROOT, capture_output=True, timeout=30))
            expected = expected_output(source, lines)
            if actual != expected:
                raise AssertionError(f"{source.name}: expected {expected!r}, got {actual!r}")
            matched.add(source.name)
    print(f"{len(matched)} matched, {rejected} invalid rejected, {len(uncovered)} valid unbuilt", flush=True)
    missing = supported - matched
    if missing:
        sys.exit("Lost native coverage: " + ", ".join(sorted(missing)))
    if args.require_all and uncovered:
        sys.exit("Full native language coverage is pending")


if __name__ == "__main__":
    main()
