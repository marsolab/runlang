#!/usr/bin/env python3
"""Build the native program corpus for a target, then execute it, possibly elsewhere.

  programs.py list  --target T
  programs.py build --compiler C --prefix P --target T --out DIR
  programs.py run   DIR [--results FILE]
  programs.py native --compiler C --prefix P --out DIR [--target T] [--results FILE]

`build` writes one executable per program plus DIR/manifest.json with the expected
standard output. `run` executes them with the sanitized environment used by the
source bootstrap, so a directory built on an Arm64 runner can be executed on an
Intel runner. `native` is build followed by run for the host target.
"""
import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time

from common import EXE, ROOT, host_target, write_json
from source_bootstrap import run
from source_cases import programs


def case_list(target):
    return [{"name": f"{i:02d}-{case.parent.name if case.stem == 'main' else case.stem}",
             "source": case.relative_to(ROOT.parent).as_posix(), "expected": expected.hex()}
            for i, (case, expected) in enumerate(programs(target))]


def build(compiler, prefix, target, out):
    out.mkdir(parents=True, exist_ok=True)
    manifest = {"target": target, "programs": []}
    failures = []
    for item in case_list(target):
        binary = out / (item["name"] + (".exe" if "windows" in target else ""))
        with tempfile.TemporaryDirectory(prefix="run-build-") as tmp:
            try:
                run(Path(tmp), compiler, "build", "--runtime-prefix", prefix, "--target", target,
                    "-o", binary, ROOT.parent / item["source"])
            except AssertionError as err:
                failures.append({"name": item["name"], "phase": "build", "error": str(err)[:2000]})
                continue
        item["binary"] = binary.name
        manifest["programs"].append(item)
    manifest["build_failures"] = failures
    write_json(out / "manifest.json", manifest)
    print(f"{target}: built {len(manifest['programs'])} programs, {len(failures)} failed to build", flush=True)
    return len(failures)


def execute(directory, results=None):
    manifest = json.loads((directory / "manifest.json").read_text())
    passed, failed = [], list(manifest.get("build_failures", []))
    start = time.time()
    for item in manifest["programs"]:
        binary = (directory / item["binary"]).resolve()
        with tempfile.TemporaryDirectory(prefix="run-exec-") as tmp:
            try:
                run(Path(tmp).resolve(), binary, output=bytes.fromhex(item["expected"]))
                passed.append(item["name"])
                print(f"PASS {item['name']}", flush=True)
            except (AssertionError, OSError, Exception) as err:  # noqa: BLE001 - report every failure
                failed.append({"name": item["name"], "phase": "run", "error": str(err)[:2000]})
                print(f"FAIL {item['name']}: {str(err)[:400]}", flush=True)
    summary = {"target": manifest["target"], "passed": len(passed), "failed": len(failed),
               "failures": failed, "seconds": round(time.time() - start, 1)}
    if results:
        write_json(results, summary)
    print(f"{manifest['target']}: {len(passed)} passed, {len(failed)} failed", flush=True)
    return len(failed)


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = cli.add_subparsers(dest="command", required=True)
    for name in ("list", "build", "native"):
        p = sub.add_parser(name)
        p.add_argument("--target", default=host_target() if name != "build" else None, required=name == "build")
        if name != "list":
            p.add_argument("--compiler", required=name != "list", type=Path)
            p.add_argument("--prefix", required=True, type=Path)
            p.add_argument("--out", required=True, type=Path)
        if name == "native":
            p.add_argument("--results", type=Path)
    p = sub.add_parser("run")
    p.add_argument("directory", type=Path)
    p.add_argument("--results", type=Path)
    args = cli.parse_args()
    if args.command == "list":
        for item in case_list(args.target or host_target()):
            print(item["name"], item["source"])
        return 0
    if args.command == "run":
        return 1 if execute(args.directory.resolve(), args.results) else 0
    out = args.out.resolve()
    if args.command == "native" and out.exists():
        shutil.rmtree(out)
    bad = build(args.compiler.resolve(), args.prefix.resolve(), args.target, out)
    if args.command == "native":
        bad += execute(out, args.results)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
