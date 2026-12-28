"""Run historical language and CLI oracles against an installed Run compiler."""

import argparse
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
UNIT = ROOT / "tests/unit"


def check_case(compiler, work, suite, case, parser_probe):
    source = work / "input.run"
    data = case["input"].encode("latin1") if suite == "lexer" else case["source"].encode()
    source.write_bytes(data)

    def run(command, *args):
        return subprocess.run([compiler, command, *args, source], cwd=work,
                              capture_output=True, timeout=30)

    if suite in ("lexer", "parser"):
        result = run("tokens" if suite == "lexer" else "ast")
        expected = (0, case["out"].encode("latin1"), case["err"].encode("latin1"))
        observed = result.returncode, result.stdout, result.stderr
        if observed != expected:
            raise AssertionError(f"expected {expected!r}, got {observed!r}")
        if suite == "parser":
            layout = subprocess.run([parser_probe, source], cwd=work, check=True,
                                    capture_output=True, timeout=30)
            if layout.stderr or layout.stdout.decode().splitlines() != case["layout"]:
                raise AssertionError(f"expected AST layout {case['layout']!r}, got {layout.stdout!r}, {layout.stderr!r}")
    elif suite == "semantics":
        result = run("check", "--no-color")
        errors = case["errors"]
        if result.returncode != int(bool(errors)) or any(e.encode() not in result.stderr for e in errors):
            raise AssertionError(f"expected errors {errors!r}, got exit {result.returncode}: {result.stderr!r}")
        if errors:
            generated = work / "invalid.c"
            for command in (("build", "--emit-c-only", generated), ("ir", "--no-color")):
                result = run(*command)
                if result.returncode != 1 or result.stdout or not result.stderr or generated.exists():
                    raise AssertionError(f"{command[0]} must reject invalid input without output: {result!r}")
    elif suite == "diagnostics":
        result = subprocess.run([compiler, "check", "--no-color", source.name], cwd=work,
                                capture_output=True, timeout=30)
        expected = (1, b"", case["stderr"].encode())
        if (result.returncode, result.stdout, result.stderr) != expected:
            raise AssertionError(f"expected {expected!r}, got {result!r}")
    elif suite == "formatter":
        result = run("fmt")
        if result.returncode or source.read_text() != case["formatted"]:
            raise AssertionError(f"exit {result.returncode}, formatted {source.read_bytes()!r}: {result.stderr!r}")
        result = run("fmt", "--check")
        if result.returncode or source.read_text() != case["formatted"]:
            raise AssertionError("formatting was not idempotent")


def units(compiler, suites, sources, prefix):
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        parser_probe = Path(tmp) / "inspect"
        if "parser" in suites:
            package = Path(tmp) / "parser"
            package.mkdir()
            for path in [sources / "lexer.run", *sources.glob("parser*.run"), UNIT / "parser_layout.run"]:
                shutil.copy(path, package)
            opts = ["--runtime-prefix", prefix] if prefix else []
            subprocess.run([compiler, "build", *opts, "-o", parser_probe, package], cwd=tmp, check=True, timeout=120)
        for suite in suites:
            cases = json.loads((UNIT / f"{suite}.json").read_text())
            if not cases:
                raise AssertionError(f"{suite}: empty oracle")
            failed = 0
            for case in cases:
                try:
                    check_case(compiler, Path(tmp), suite, case, parser_probe)
                except (AssertionError, subprocess.SubprocessError) as error:
                    print(f"FAIL {suite}: {case['name']}: {error}", file=sys.stderr)
                    failed += 1
            print(f"{suite}: {len(cases) - failed}/{len(cases)}", flush=True)
            failures += failed
    return failures


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--compiler", type=Path, default=Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run")))
    cli.add_argument("--runtime-prefix", type=Path)
    cli.add_argument("--source-dir", type=Path, default=Path(os.environ.get("RUN_COMPILER_SOURCES", ROOT / "src/compiler")))
    suites = ("lexer", "parser", "semantics", "formatter", "diagnostics")
    cli.add_argument("--suite", choices=suites, action="append")
    cli.add_argument("--full", action="store_true", help="also run frontend, fuzz, bootstrap, corpus and CLI integrations")
    args = cli.parse_args()
    compiler = args.compiler.resolve()
    failures = units(compiler, args.suite or suites, args.source_dir.resolve(),
                     args.runtime_prefix.resolve() if args.runtime_prefix else None)
    if not args.suite:
        result = subprocess.run([sys.executable, UNIT / "test_native.py"], cwd=ROOT,
                                env={**os.environ, "RUN_COMPILER": str(compiler)})
        failures += int(result.returncode != 0)
    if args.full:
        prefix = args.runtime_prefix.resolve() if args.runtime_prefix else compiler.parent.parent
        env = dict(os.environ, RUN_COMPILER=str(compiler), RUN_RUNTIME_PREFIX=str(prefix),
                   RUN_COMPILER_SOURCES=str(args.source_dir.resolve()))
        commands = [[ROOT / "tests/fuzz.py", mode, "--compiler", compiler] for mode in ("lexer", "parser", "pipeline")]
        for script in ("lexer.py", "parser.py"):
            commands.append([ROOT / "tests/bootstrap" / script, "--stage1", compiler, "--source-dir", args.source_dir])
        commands.append([ROOT / "tests/bootstrap/backend.py", "--stage1", compiler,
                         "--runtime-prefix", prefix, "--source-dir", args.source_dir, "--corpus"])
        commands.extend([ROOT / "tests/bootstrap" / script] for script in ("driver.py", "cli.py"))
        commands.append([ROOT / "tests/bootstrap/tools.py", compiler])
        commands.append([ROOT / "tests/bootstrap/ir.py", "--frontend", compiler, "--corpus"])
        commands.append([ROOT / "tests/bootstrap/semantic_check.py", "--compiler", compiler,
                         "--runtime-prefix", prefix])
        commands.extend([p] for p in sorted((ROOT / "tests/e2e").glob("test_*.py")))
        invocations = [[sys.executable, *command] for command in commands]
        invocations += [["zig", "run", ROOT / runner] for runner in ("tests/e2e/runner.zig", "tests/examples/runner.zig")]
        for argv in invocations:
            print("+", *argv, flush=True)
            result = subprocess.run(argv, cwd=ROOT, env=env)
            failures += int(result.returncode != 0)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
