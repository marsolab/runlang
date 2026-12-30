#!/usr/bin/env python3
"""Check that native SDK clients actually reach the calls they claim.

This builds a diagnostic compiler in a temporary directory. A trace is
additional reachability evidence. Always run stdlib_contracts.py separately
with the unmodified compiler to establish observable behavior.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest

import stdlib_contracts as contracts

ROOT = contracts.ROOT
TEMPLATE = Path(__file__).with_suffix(".run")
# These fixtures use the test command's discovery convention or create
# resources next to a temporary entry file. Each test has its own directory.
RENAMED = {"testing_flow": "flow_test.run", "embed": "main.run"}


def substitute(path: Path, anchor: str, replacement: str) -> None:
    text = path.read_text()
    if text.count(anchor) != 1:
        raise ValueError(f"check instrumentation site in {path.name}: {anchor!r}")
    path.write_text(text.replace(anchor, replacement))


def indirect_methods(cases: dict) -> str:
    methods = defaultdict(set)
    for key, checks in cases.items():
        if any(c["trace"] == "entry" for c in checks):
            package, symbol = key.split(".", 1)
            methods[package].add(symbol)
    lines = []
    for package, names in sorted(methods.items()):
        members = ", ".join(json.dumps(s) for s in sorted(names))
        pkg = json.dumps(package)
        lines.extend([f"if index == b.targets[{pkg}] {{",
                      "    switch member {",
                      f"        {members} :: {{ name = {pkg} }},",
                      "        _ :: {},", "    }", "}"])
    return "\n    ".join(lines)


def instrument(run: Path, destination: Path, cases: dict) -> Path:
    code = destination / "compiler"
    shutil.copytree(ROOT / "src/compiler", code)
    probe = code / "stdlib_trace.run"
    shutil.copyfile(TEMPLATE, probe)
    substitute(probe, "// INSERT_INDIRECT_METHODS", indirect_methods(cases))
    call = "fun nativeCall(b &Backend,m &NativeLower,id int) int {"
    substitute(code / "native_expr.run", call, call + "\n    traceCall(b,m,id)")
    entry = "    if b.debug.enabled { nativeLocation(b,id) }\n"
    substitute(code / "native_lower.run", entry + "    bounded :=",
               entry + "    traceEntry(b,m,id)\n    bounded :=")
    binary = destination / "sdk/bin/run"
    binary.parent.mkdir(parents=True)
    shutil.copytree(run.parent.parent / "share/run", destination / "sdk/share/run")
    subprocess.run([run, "build", "-o", binary, code], cwd=ROOT, timeout=600, check=True,
                   env=dict(os.environ, RUN_RUNTIME_PREFIX=str(run.parent.parent), PATH=""))
    contracts.audit.check_sdk(binary)
    return binary


def execute(args):
    compiler, markers, name = args
    visit = markers / name
    visit.mkdir()
    os.environ.update(RUN_COMPILER=str(compiler), RUN_RUNTIME_PREFIX=str(compiler.parent.parent),
                      RUN_STDLIB_TRACE_DIR=str(visit))
    sys.path.insert(0, str(contracts.TESTS))
    from test_stdlib_checks import StdlibChecks

    return contracts.run_test(StdlibChecks, name)


def coverage(cases: dict, results: dict, markers: Path) -> dict:
    rows = {}
    for key, checks in sorted(cases.items()):
        outcomes = []
        for check in checks:
            test, client, kind = check["test"], check["client"], check["trace"]
            source = RENAMED.get(client, client + ".run")
            item = markers / test / (source + "#" + kind + "#" + key.replace("/", "~"))
            observed = item.is_file() and item.read_bytes() == str(item).encode()
            outcomes.append({"client": client, "test": test, "trace": kind, "observed": observed,
                             "passed": results.get(test, {}).get("status") == "pass"})
        rows[key] = outcomes
    missing = [key for key, checks in rows.items()
               if not checks or not all(c["observed"] and c["passed"] for c in checks)]
    return {"total": len(rows), "reached": len(rows) - len(missing), "missing": missing,
            "tests": results, "api": rows}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", type=Path, default=os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run"))
    ap.add_argument("--out", type=Path, default=ROOT / ".zig-cache/stdlib_audit")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--package", action="append", default=[])
    args = ap.parse_args()
    if args.jobs < 1:
        ap.error("--jobs must be positive")
    run = args.run.resolve()
    contracts.audit.check_sdk(run)
    identity = contracts.fingerprint(run)
    sys.path.insert(0, str(contracts.TESTS))
    from test_stdlib_checks import StdlibChecks

    inventory = contracts.public_inventory()
    names = set(unittest.defaultTestLoader.getTestCaseNames(StdlibChecks))
    cases = contracts.read_cases(contracts.MANIFEST, inventory, names)
    expected = inventory | contracts.audit.read_baseline(contracts.audit.BASELINE).keys()
    if cases.keys() != expected:
        raise ValueError(f"missing or removed APIs: {sorted(expected ^ cases.keys())}")
    if args.package:
        unknown = set(args.package) - {k.split(".", 1)[0] for k in cases}
        if unknown:
            ap.error(f"unknown packages: {sorted(unknown)}")
        cases = {k: v for k, v in cases.items() if k.split(".", 1)[0] in args.package}
    tests = sorted({c["test"] for checks in cases.values() for c in checks})
    with tempfile.TemporaryDirectory(prefix="run-sdk-trace-") as tmp:
        root = Path(tmp).resolve()
        binary = instrument(run, root, cases)
        markers = root / "visits"
        markers.mkdir()
        print(f"Tracing {len(tests)} native client tests", flush=True)
        with ProcessPoolExecutor(args.jobs, mp_context=multiprocessing.get_context("spawn")) as pool:
            results = dict(pool.map(execute, [(binary, markers, name) for name in tests]))
        report = coverage(cases, results, markers)
        report.update({"input_sha256": identity, "trace_compiler_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
                       "host": platform.system() + "-" + platform.machine(), "packages": args.package})
    if contracts.fingerprint(run) != identity:
        raise SystemExit("compiler, SDK or test inputs changed during trace")
    args.out.mkdir(parents=True, exist_ok=True)
    out = args.out / ("stdlib_trace_partial.json" if args.package else "stdlib_trace.json")
    temporary = out.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(report, indent=2) + "\n")
    temporary.replace(out)
    for key in report["missing"]:
        print(f"Missing {key}: {report['api'][key]}", file=sys.stderr)
    print(f"{report['reached']}/{report['total']} reached in the registered clients with passing tests")
    return int(bool(report["missing"]) or not report["total"])


if __name__ == "__main__":
    raise SystemExit(main())
