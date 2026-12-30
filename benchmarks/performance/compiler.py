"""Reproduce the edit/build/check workloads with independent compiler processes."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from measure import metadata, measure, summary

ROOT = Path(__file__).resolve().parents[2]


def scale_source(index, n):
    lines = ["package scale"]
    for i in range(index * 32, index * 32 + 32):
        arg = f"f{i - 1}(x)" if i % 32 else "x"
        lines.append(f"pub fun f{i}(x int) int {{ return {arg} + {n if i == 0 else 5} }}")
    return "\n".join(lines) + "\n"


def run(args, tmp):
    compiler = args.compiler.resolve()
    result = metadata(compiler, {k: v for k, v in vars(args).items() if k not in ("compiler", "out")})
    env = os.environ.copy()
    env.pop("RUN_CACHE_DIR", None)
    env.pop("RUN_PROFILE", None)
    if args.profile:
        env["RUN_PROFILE"] = "1"
    app = tmp / "app"
    runtime = tmp / "runtime.o"
    prefix = compiler.parent.parent
    package = tmp / args.case
    if args.case == "scale":
        package.mkdir()
        for i in range(64):
            (package / f"p{i}.run").write_text(scale_source(i, 1))
    elif args.case == "test":
        package.mkdir()
        (package / "sample_test.run").write_text("package sample\n" + "".join(
            f'test "case {i}" (t) {{ t.assert(call() == 1) }}\n' for i in range(args.count)))
        (package / "helper.run").write_text("package sample\nfun leaf() int { return 1 }\n"
                                            "fun call() int { return leaf() }\n")
    else:
        src = {"hello": "examples/hello", "local": "tests/e2e/packages/frontend",
               "compiler": "src/compiler"}[args.case]
        shutil.copytree(ROOT / src, package)
        main = package / "main.run"
        content = main.read_text()

    def edit(n):
        if args.case == "scale":
            (package / "p0.run").write_text(scale_source(0, n))
        elif args.case == "hello":
            main.write_text(content.replace("Hi there! 👋", str(n)))
        elif args.case == "local":
            main.write_text(content.replace('score("run")', f'score("run") + {n}'))
        elif args.case == "compiler":
            main.write_text(content.replace("Show version", f"Show version {n}"))

    metrics = []

    def invoke(*params, cached=False):
        current = dict(env, RUN_CACHE_DIR=str(tmp / "cache")) if cached else env
        p, ms, rss = measure([compiler, *params], tmp, current)
        phases = re.findall(r"run-profile phase=(\S+) ms=(\d+) count=(\d+) detail=(\S+)",
                            p.stderr.decode(errors="replace"))
        metrics.append(dict(action=params[0], peak_bytes=rss, phases=phases))
        if p.returncode:
            raise RuntimeError((p.args, p.stdout[-800:], p.stderr[-1600:]))
        if args.case == "test" and f"{args.count} passed, 0 failed".encode() not in p.stdout:
            raise AssertionError(p.stdout)
        return ms

    def sample(mode, n):
        if args.case in ("scale", "test") or args.check:
            return invoke("test" if args.case == "test" else "check", package, cached=mode == "cached")
        if mode == "split":
            ms = invoke("build", "-c", "-o", "app.o", package)
            ms += invoke("link", "-o", app, "app.o", runtime)
        else:
            ms = invoke("build", "-o", app, package, cached=mode == "cached")
        if args.case == "compiler":
            assert f"Show version {n}".encode() in subprocess.check_output([app, "--help"], stderr=subprocess.STDOUT)
        else:
            assert subprocess.check_output([app]) == f"{n + (9 if args.case == 'local' else 0)}\n".encode()
        return ms

    modes = args.modes.split(",")
    if "split" in modes:
        result["prepare_ms"] = invoke("build-runtime", "-o", runtime, prefix / "share/run/runtime")
    samples = result["samples"]
    for i in range(args.rounds + 1):
        for j, mode in enumerate(modes if i % 2 == 0 else reversed(modes)):
            n = 1000 + i * len(modes) + j
            edit(n)
            phases = ["edit"] if args.edits_only else ["edit", "unchanged"]
            if args.case == "test":
                phases = ["repeat"]
            for phase in (["cold"] if i == 0 else phases):
                metrics.clear()
                elapsed = sample(mode, n)
                name = mode + "-" + phase
                result.setdefault("work", {}).setdefault(name, []).append(metrics.copy())
                if args.profile and args.case != "scale" and not args.check and mode != "split":
                    counts = [int(count) for m in metrics for key, _, count, _ in m["phases"] if key == "runtime"]
                    assert counts == [int(mode == "plain" or phase == "cold")], (name, metrics)
                if args.profile and (args.check or args.case == "scale"):
                    bodies = [int(count) for m in metrics for key, _, count, _ in m["phases"] if key == "bodies"]
                    if mode == "cached" and phase != "cold":
                        assert bodies == [1 if phase == "edit" else 0], (name, metrics)
                    if args.case == "scale" and (mode == "plain" or phase == "cold"):
                        assert bodies == [2048], (name, metrics)
                samples.setdefault(name, []).append(elapsed)
                print(name, round(elapsed, 2), flush=True)
                args.out.write_text(json.dumps(result, indent=2, default=str) + "\n")
    result["summary_ms"] = {}
    for name, values in samples.items():
        result["summary_ms"][name] = summary(values)
    result["cache_bytes"] = sum(f.stat().st_size for f in (tmp / "cache").rglob("*") if f.is_file())
    args.out.write_text(json.dumps(result, indent=2, default=str) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("--case", choices=["hello", "local", "compiler", "scale", "test"], default="hello")
    parser.add_argument("--count", type=int, default=10)
    parser.add_argument("--modes", default="plain,cached")
    parser.add_argument("--rounds", type=int, default=7)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--edits-only", action="store_true",
                        help="skip redundant unchanged builds in extra trials of slow workloads")
    parser.add_argument("--out", required=True, type=Path)
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        run(options, Path(directory))
