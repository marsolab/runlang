"""Compare run check with native object emission for each public SDK call."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ecosystem/tools"))
from stdlib_audit import catalog, probe_source, scan_package


def probes():
    for package, _ in catalog():
        if "/internal/" in package:
            continue
        declarations, local, uses = scan_package(package)
        for decl in declarations:
            if decl.kind in ("function", "method"):
                source, _ = probe_source(package, [decl], local, uses)
                yield f"{decl.file}:{decl.line} {decl.signature}", source


def compare(case, compiler, reference, prefix):
    label, source = case
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "main.run").write_text(source)
        obj = work / "probe.o"

        def invoke(exe, *args):
            result = subprocess.run(
                [exe, *args, "--runtime-prefix", prefix, "main.run"],
                cwd=work, env=dict(os.environ, PATH=""), capture_output=True, text=True, timeout=90,
            )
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
        return checked.returncode == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT / "zig-out/bin/run")
    parser.add_argument("--reference", type=Path, help="build objects with an earlier compiler")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    compiler = args.compiler.resolve()
    reference = (args.reference or compiler).resolve()
    with ThreadPoolExecutor(max_workers=args.jobs) as workers:
        results = list(workers.map(
            lambda case: compare(case, compiler, reference, compiler.parent.parent), probes()
        ))
    if not any(results):
        raise AssertionError("no callable SDK functions found")
    print(f"{len(results)} SDK calls matched: {sum(results)} accepted, {results.count(False)} rejected")


if __name__ == "__main__":
    main()
