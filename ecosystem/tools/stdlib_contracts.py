#!/usr/bin/env python3
"""Execute native library clients and report explicitly asserted contracts.

The manifest links a group of named API contracts to an importing client
and the unittest that checks its results. An unlisted API has no evidence.
Package builds, compiled probes and heuristic source matches earn no credit.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import sys
import time
import unittest

import stdlib_audit as audit

ROOT = audit.ROOT
TESTS = ROOT / "tests/e2e"
FIXTURES = TESTS / "stdlib"
MANIFEST = FIXTURES / "contracts.json"


def public_inventory() -> set[str]:
    inventory = set()
    for package, _ in audit.catalog():
        if "/internal/" in package:
            continue
        decls, _, _ = audit.scan_package(package)
        for d in decls:
            if d.kind in ("function", "method"):
                key = audit.call_key(package, d.receiver_type, d.name)
                if key in inventory:
                    raise ValueError(f"duplicate public symbol: {key}")
                inventory.add(key)
    return inventory


def read_cases(manifest: Path, inventory: set[str], tests: set[str]) -> dict:
    """Validate human-reviewed assertions. Syntax checks only catch stale links."""
    cases = defaultdict(list)
    entries = json.loads(manifest.read_text())
    if not isinstance(entries, list) or not entries:
        raise ValueError("empty contract inventory")
    for case in entries:
        test, client, package = case["test"], case["client"], case["package"]
        if test not in tests or not case["expect"].strip() or not case["symbols"]:
            raise ValueError(f"incomplete contract: {case}")
        if not re.fullmatch(r"[a-z0-9_]+", client):
            raise ValueError(f"invalid client name: {client}")
        code, _ = audit.strip_comments((manifest.parent / (client + ".run")).read_text())
        if not re.search(r"^package main\s*$", code, re.M) or f'use "{package}"' not in code.splitlines():
            raise ValueError(f"{client} is not an importing client for {package}")
        # Match only calls outside strings. Receiver types and the actual
        # assertions are reviewed in the client and its expected-output test.
        code = re.sub(r'''"(?:[^"\\]|\\.)*"|`[^`]*`|'(?:[^'\\]|\\.)*' ''', ' ', code, flags=re.X)
        callbacks = set(case.get("callbacks", []))
        if not callbacks.issubset(case["symbols"]):
            raise ValueError(f"{client}: callback without contract")
        indirect = set(case.get("indirect", []))
        if not indirect.issubset(case["symbols"]) or any("." not in s for s in indirect):
            raise ValueError(f"{client}: indirect call must name a contracted method")
        for symbol in case["symbols"]:
            key = package + "." + symbol
            if key not in inventory:
                raise ValueError(f"{client}: unknown public symbol {key}")
            name = symbol.rsplit(".", 1)[-1]
            qualifier = "" if "." in symbol else r"\b" + re.escape(package.rsplit("/", 1)[-1])
            suffix = r"\s*[,)]" if symbol in callbacks else r"\s*\("
            selection = qualifier + r"\." + re.escape(name)
            called = re.search(selection + suffix, code)
            if not called and symbol in callbacks:
                binding = re.search(r"^\s*let\s+(\w+)\s*=\s*" + selection + r"[ \t]*$", code, re.M)
                if binding:
                    called = re.search(r"\b" + binding[1] + r"\s*\(", code[binding.end():])
            if not called:
                raise ValueError(f"{client}: no call to {key}")
            if any(test == c["test"] and client == c["client"] for c in cases[key]):
                raise ValueError(f"{client}: duplicate contract for {key} in {test}")
            trace = "entry" if symbol in indirect or symbol in callbacks else "call"
            cases[key].append({"test": test, "client": client, "expect": case["expect"], "trace": trace})
    return dict(cases)


def run_test(suite, name: str) -> tuple[str, dict]:
    start = time.monotonic()
    result = unittest.TestResult()
    suite(name).run(result)
    messages = [message for _, message in result.errors + result.failures + result.expectedFailures + result.skipped]
    passed = (result.testsRun == 1 and result.wasSuccessful() and not messages
              and not result.unexpectedSuccesses)
    status = "pass" if passed else "skipped" if result.skipped else "fail"
    print(f"{status.upper()} {name}", flush=True)
    if messages:
        print("\n".join(messages), file=sys.stderr)
    return name, {"status": status, "seconds": round(time.monotonic() - start, 3),
                  "diagnostics": messages}


def summarize(original: dict, inventory: set[str], cases: dict, results: dict) -> dict:
    rows = {}
    for key in sorted(inventory | original.keys()):
        checks = cases.get(key, [])
        outcomes = [results.get(c["test"], {}).get("status", "not-run") for c in checks]
        if key not in inventory:
            status = "removed"
        elif not checks:
            status = "no-contract"
        elif "fail" in outcomes:
            status = "fail"
        elif "skipped" in outcomes:
            status = "skipped"
        elif "not-run" in outcomes:
            status = "not-run"
        elif all(outcome == "pass" for outcome in outcomes):
            status = "pass"
        else:
            raise ValueError(f"unrecognized outcome for {key}")
        rows[key] = {"originally_compiled": original.get(key), "behavior": status, "cases": checks}

    def group(keys):
        statuses = Counter(rows[k]["behavior"] for k in keys)
        return {"total": len(keys), "with_contract": sum(bool(rows[k]["cases"]) for k in keys),
                "passed": statuses["pass"], "outcomes": dict(sorted(statuses.items()))}

    groups = {"original": group(original),
              "originally_compiled": group([k for k, ok in original.items() if ok]),
              "originally_unconfirmed": group([k for k, ok in original.items() if not ok]),
              "added": group(inventory - original.keys())}
    packages = defaultdict(list)
    for key in rows:
        packages[key.split(".", 1)[0]].append(key)
    return {"groups": groups, "by_package": {p: group(keys) for p, keys in packages.items()},
            "api": rows, "tests": results}


def fingerprint(run: Path) -> str:
    digest = hashlib.sha256()
    paths = [run, Path(__file__), Path(audit.__file__), audit.BASELINE, TESTS / "test_stdlib_checks.py",
             TESTS / "crypto_findings.py", TESTS.parent / "linker/wasi_command.cjs",
             audit.STDLIB / "packages.txt", ROOT / "website/src/content/docs/stdlib/design.md",
             ROOT / "website/src/content/docs/stdlib/packages.md"]
    paths.extend(sorted(audit.STDLIB.rglob("*.run")))
    paths.extend(sorted(p for p in FIXTURES.rglob("*") if p.is_file() and "__pycache__" not in p.parts))
    paths.extend(sorted(p for p in (run.parent.parent / "share/run").rglob("*") if p.is_file()))
    for path in paths:
        if path == run:
            label = "bin/run"
        elif run.parent.parent / "share/run" in path.parents:
            label = path.relative_to(run.parent.parent).as_posix()
        else:
            label = path.resolve().relative_to(ROOT).as_posix()
        digest.update(label.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", type=Path, default=os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run"))
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--out", type=Path, default=ROOT / ".zig-cache/stdlib_audit")
    ap.add_argument("--package", action="append", default=[])
    ap.add_argument("--inventory-only", action="store_true", help="validate links without running any test")
    ap.add_argument("--require-complete", action="store_true", help="require all contracts and all checks to pass")
    args = ap.parse_args()
    if args.require_complete and (args.package or args.inventory_only):
        ap.error("--require-complete needs a full execution")
    if args.jobs < 1:
        ap.error("--jobs must be positive")
    run = args.run.resolve()
    os.environ["RUN_COMPILER"] = str(run)
    os.environ["RUN_RUNTIME_PREFIX"] = str(run.parent.parent)
    sys.path.insert(0, str(TESTS))
    from test_stdlib_checks import StdlibChecks

    original = audit.read_baseline(audit.BASELINE)
    inventory = public_inventory()
    tests = set(unittest.defaultTestLoader.getTestCaseNames(StdlibChecks))
    cases = read_cases(MANIFEST, inventory, tests)
    for package in args.package:
        if not any(k.startswith(package + ".") for k in cases):
            ap.error(f"no contracts registered for {package}")
    if args.package:
        tests = {c["test"] for k, checks in cases.items() if k.split(".", 1)[0] in args.package for c in checks}
    if not tests:
        ap.error("no execution checks selected")
    results = {}
    identity = None
    if not args.inventory_only:
        audit.check_sdk(run)
        identity = fingerprint(run)
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            results = dict(pool.map(lambda t: run_test(StdlibChecks, t), sorted(tests)))
        if fingerprint(run) != identity:
            raise SystemExit("compiler, SDK or test inputs changed during execution")
    report = summarize(original, inventory, cases, results)
    report.update({"input_sha256": identity, "host": platform.system() + "-" + platform.machine(),
                   "packages": args.package, "inventory_only": args.inventory_only})
    args.out.mkdir(parents=True, exist_ok=True)
    name = "stdlib_inventory.json" if args.inventory_only else "stdlib_behavior.json"
    if args.package:
        name = name.replace(".json", "_partial.json")
    output = args.out / name
    temporary = output.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(report, indent=2) + "\n")
    temporary.replace(output)
    for label, counts in report["groups"].items():
        print(f'{label}: {counts["with_contract"]}/{counts["total"]} with contracts, '
              f'{counts["passed"]}/{counts["total"]} passed')
    if original.keys() - inventory or any(r["status"] != "pass" for r in results.values()):
        return 1
    if args.require_complete and any(row["behavior"] != "pass" for row in report["api"].values()):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
