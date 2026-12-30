"""Compare loop, word and packed byte counts in fresh installed SDK clients."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from measure import metadata, summary

ROOT = Path(__file__).resolve().parents[2]


def run(args, tmp):
    compiler = args.compiler.resolve()
    prefix = compiler.parent.parent
    env = dict(os.environ, RUN_MAXPROCS="1", RUN_CACHE_DIR=str(tmp / "cache"))
    env.pop("RUN_PROFILE", None)
    fixture = (b"x" * 99 + b"\n") * 500000 + b"x" * 347177
    inputs = {"large": fixture, "short": b"AA\nAB\nC"}
    for name, data in inputs.items():
        (tmp / name).write_bytes(data)
    result = metadata(compiler, dict(rounds=args.rounds, latency=args.latency, blocks=args.blocks,
                                     RUN_MAXPROCS=1, word="--scalar-simd"))
    result.update(size=len(fixture), sha256=hashlib.sha256(fixture).hexdigest())
    source = Path(__file__).with_suffix(".run").read_text()
    loop = source.replace('use "bytes"\n', '').replace("return bytes.countByte(data, 10)", """
    total := 0
    for i in 0..len(data) { if data[i] == 10 { total = total + 1 } }
    return total""".strip())
    modes = {"loop": (compiler, loop, []), "word": (compiler, source, ["--scalar-simd"]),
             "packed": (compiler, source, [])}

    def build(cc, output, path, flags=()):
        subprocess.run([cc, "build", "--runtime-prefix", prefix, *flags, "-o", tmp / output, path],
                       cwd=tmp, env=env, check=True, timeout=360)

    if args.blocks:
        # Rebuild the same lowering with a shorter safe poll interval. No
        # production flag or extra slicing/dispatch in the timed loop.
        project = tmp / "compiler"
        shutil.copytree(ROOT / "src/compiler", project)
        lower = project / "native_count_byte.run"
        text = lower.read_text()
        for size in [4096, 8192]:
            modified = text.replace(":: 16320 else", f":: {size} else")
            assert modified != text
            lower.write_text(modified)
            cc = f"cc-{size}"
            build(compiler, cc, project)
            modes[f"packed-{size}"] = (tmp / cc, source, [])
    for mode, (cc, code, flags) in modes.items():
        path = tmp / (mode + ".run")
        path.write_text(code)
        build(cc, mode, path, flags)

    def sample(mode, case, record):
        data = "large" if case == "latency" else case
        start = time.perf_counter_ns()
        p = subprocess.run([tmp / mode, tmp / data, case], cwd=tmp, env=env,
                           text=True, capture_output=True, timeout=25)
        total = time.perf_counter_ns() - start
        if p.returncode or p.stderr:
            raise ValueError((p.args, p.returncode, p.stderr))
        values = [int(v) for v in p.stdout.split()]
        if case == "latency":
            assert len(values) == 160 and min(values) >= 0
            metrics = {"wakeup_p99_ns": sorted(values)[math.ceil(.99 * len(values)) - 1]}
            if record:
                result.setdefault("wakeups_ns", {}).setdefault(mode, []).append(values)
        else:
            count, kernel = values
            repeat = 50000 if case == "short" else 1
            assert count == expected[data] * repeat, (mode, data, count)
            metrics = {case + "_ns": kernel / repeat, case + "_process_ns": total}
        if record:
            for metric, elapsed in metrics.items():
                result["samples"].setdefault(mode, {}).setdefault(metric, []).append(elapsed)
            args.out.write_text(json.dumps(result, indent=2) + "\n")

    expected = {k: v.count(10) for k, v in inputs.items()}
    for case, rounds in [("short", args.rounds), ("large", args.rounds), ("latency", args.latency)]:
        if not rounds:
            continue
        order = list(modes)
        for i in range(-2, rounds):
            for mode in order:
                sample(mode, case, i >= 0)
            order = order[1:] + order[:1]
        print("verified", case, flush=True)
    result["summary"] = {mode: {k: summary(v) for k, v in values.items()}
                         for mode, values in result["samples"].items()}
    print(json.dumps(result["summary"], indent=2))
    args.out.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("--rounds", type=int, default=11)
    parser.add_argument("--latency", type=int, default=3)
    parser.add_argument("--blocks", action="store_true")
    parser.add_argument("--out", required=True, type=Path)
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        run(options, Path(directory))
