"""Compare both output streams and status of the public tokens/ast commands."""

import argparse
import os
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def observe(compiler, command, path):
    p = subprocess.run([compiler, command, path], capture_output=True, timeout=30)
    if p.returncode:
        raise AssertionError(f"{path}: exit {p.returncode}: {p.stderr[:500]!r}")
    # Include the stream boundary. An empty stderr and a diagnostic appended
    # to stdout must compare differently from the same bytes on stderr.
    return hashlib.sha256(len(p.stdout).to_bytes(8, "big") + p.stdout + p.stderr).hexdigest()


def main(command, samples):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage1", type=Path, default=Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run")))
    parser.add_argument("--source-dir", type=Path, default=Path(os.environ.get("RUN_COMPILER_SOURCES", ROOT / "src/compiler")))
    parser.add_argument("--reference", type=Path, help="also compare a separate compiler live")
    parser.add_argument("--record", action="store_true", help="write reviewed corpus digests using --reference")
    args = parser.parse_args()
    if args.record and not args.reference:
        parser.error("--record requires an explicit reference compiler")
    compiler = (args.reference if args.record else args.stage1).resolve()
    manifest = Path(__file__).with_name(f"{command}.sha256")
    golden = {} if args.record else json.loads(manifest.read_text())
    dirs = {"e2e": ROOT / "tests/e2e/cases", "compiler": args.source_dir}
    if command == "ast":
        dirs.update(stdlib=ROOT / "src/library", packages=ROOT / "tests/e2e/packages")
    files = {}
    for label, directory in dirs.items():
        paths = sorted(directory.rglob("*.run"))
        if not paths:
            raise AssertionError(f"no {label} inputs under {directory}")
        files.update({f"{label}/{p.relative_to(directory).as_posix()}": p for p in paths})
    with tempfile.TemporaryDirectory() as tmp:
        for name, data in samples.items():
            p = Path(tmp) / f"{name}.run"
            p.write_bytes(data if isinstance(data, bytes) else data.encode())
            files[f"grammar/{name}"] = p
        actual = {}
        for key, p in files.items():
            actual[key] = observe(compiler, command, p)
            if args.reference and not args.record and observe(args.reference.resolve(), command, p) != actual[key]:
                raise AssertionError(f"{command} differs from reference for {key}")
    if args.record:
        manifest.write_text(json.dumps(actual, indent=2, sort_keys=True) + "\n")
    elif golden != actual:
        changed = [k for k in sorted(golden.keys() | actual.keys()) if golden.get(k) != actual.get(k)]
        raise AssertionError(f"{command} output or corpus membership changed: {', '.join(changed)}")
    print(f"{command}: {len(actual)} exact corpus observations")


if __name__ == "__main__":
    raise SystemExit("invoke lexer.py or parser.py")
