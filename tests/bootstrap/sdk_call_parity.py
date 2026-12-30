"""Compare run check with native object emission for each public SDK call."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ecosystem/tools"))
from stdlib_audit import call_key, catalog, probe_source, scan_package


def probes():
    for package, _ in catalog():
        if "/internal/" in package:
            continue
        declarations, local, uses = scan_package(package)
        for decl in declarations:
            if decl.kind in ("function", "method"):
                source, _ = probe_source(package, [decl], local, uses)
                yield call_key(package, decl.receiver_type, decl.name), decl, source


def compare(case, compiler, reference, prefix):
    key, decl, source = case
    label = f"{decl.file}:{decl.line} {decl.signature}"
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "main.run").write_text(source)
        obj = work / "probe.o"

        def invoke(exe, *args):
            try:
                result = subprocess.run(
                    [exe, *args, "--runtime-prefix", prefix, "main.run"],
                    cwd=work, env=dict(os.environ, PATH="", RUN_MAXPROCS="1"),
                    capture_output=True, text=True, timeout=240,
                )
            except subprocess.TimeoutExpired as exc:
                raise AssertionError(f"{key} ({label}): {args[0]} timed out after {exc.timeout}s") from exc
            if result.returncode not in (0, 1) or (result.returncode and not result.stderr.strip()):
                raise AssertionError(f"{label}: {args[0]} exited {result.returncode}: {result.stderr}")
            return result

        checked = invoke(compiler, "check", "--no-color")
        built = invoke(reference, "build", "-c", "-o", obj)
        if built.returncode == 0:
            if not obj.is_file() or not obj.stat().st_size:
                raise AssertionError(f"{label}: missing native object")
        elif obj.exists():
            raise AssertionError(f"{label}: failed build wrote an object")
        if checked.returncode != built.returncode:
            raise AssertionError(f"{label}\n{source}check: {checked.stderr}\nbuild: {built.stderr}")
        accepted = checked.returncode == 0
        if not accepted:
            print(f"{key}: {built.stderr.strip()}", file=sys.stderr)
        return key, {"signature": decl.signature, "accepted": accepted}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT / "zig-out/bin/run")
    parser.add_argument("--reference", type=Path, help="build objects with an earlier compiler")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--out", type=Path, help="save per-call signatures and results as JSON")
    parser.add_argument("--require-callable", action="store_true", help="also fail when both commands reject a call")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    compiler = args.compiler.resolve()
    reference = (args.reference or compiler).resolve()
    with ThreadPoolExecutor(max_workers=args.jobs) as workers:
        results = list(workers.map(
            lambda case: compare(case, compiler, reference, compiler.parent.parent), probes()
        ))
    calls = dict(results)
    if len(calls) != len(results):
        raise AssertionError("duplicate SDK calls")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(calls, indent=2, sort_keys=True) + "\n")
    accepted = sum(entry["accepted"] for entry in calls.values())
    rejected = len(calls) - accepted
    print(f"{len(calls)} SDK calls matched: {accepted} accepted, {rejected} rejected")
    if not accepted:
        raise AssertionError("no callable SDK functions found")
    if args.require_callable and rejected:
        raise SystemExit("required SDK calls rejected")


if __name__ == "__main__":
    main()
