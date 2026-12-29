#!/usr/bin/env python3
"""Compare ReleaseFast runtime clients in alternating order on one host."""

import argparse
import json
import math
import os
from pathlib import Path
from statistics import median
import subprocess
import tempfile


# Loose single-processor limits for Apple Silicon. A failed run warrants
# remeasurement on an idle host before attributing a regression.
LIMITS = {
    "context_switch": 2.6,
    "channel_throughput": 1.8,
    "work_steal": 2.0,
    "memcpy_31": 1.9,
}


def measure(client, procs, path):
    env = dict(os.environ, RUN_MAXPROCS=procs, RUN_BENCH_RESULTS=str(path))
    subprocess.run([client.resolve()], env=env, check=True, timeout=120, stdout=subprocess.DEVNULL)
    rows = json.loads(path.read_text())["results"]
    samples = {row["name"]: row["ns_per_op"] for row in rows}
    if len(samples) != len(rows) or not LIMITS.keys() <= samples.keys():
        raise ValueError(f"missing or duplicate results from {client}")
    if any(not math.isfinite(v) or v <= 0 for v in samples.values()):
        raise ValueError(f"invalid timing from {client}")
    return samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, default=Path("zig-out/bin/runtime-bench"))
    parser.add_argument("--translated", type=Path, default=Path("zig-out/comparison/bin/runtime-bench"))
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--procs", choices=("1", "default"), default="1")
    parser.add_argument("--output", type=Path, help="save timed samples as JSON")
    parser.add_argument("--check", action="store_true", help="enforce Apple Silicon single-P limits")
    args = parser.parse_args()
    if args.rounds < 1 or (args.check and args.procs != "1"):
        parser.error("use positive rounds and only enable --check with --procs 1")
    clients = [args.native, args.translated]
    runs = []
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(args.rounds + 1):
            order = (0, 1) if i % 2 else (1, 0)
            pair = {j: measure(clients[j], args.procs, Path(tmp) / f"{i}-{j}.json") for j in order}
            if pair[0].keys() != pair[1].keys() or (runs and pair[0].keys() != runs[0]["native"].keys()):
                raise ValueError("benchmark sets differ")
            if i:
                runs.append({"native": pair[0], "translated": pair[1]})
    if args.output:
        args.output.write_text(json.dumps({"procs": args.procs, "pairs": runs}, indent=2) + "\n")
    failed = []
    print("operation                 native  translated  ratio")
    for name in runs[0]["native"]:
        a, b = (median(row[key][name] for row in runs) for key in ("native", "translated"))
        print(f"{name:23} {a:8.2f} {b:11.2f} {a / b:6.2f}")
        if args.check and name in LIMITS and a / b > LIMITS[name]:
            failed.append(f"{name} > {LIMITS[name]}")
    if failed:
        raise SystemExit("Ratio limits exceeded for " + ", ".join(failed))


if __name__ == "__main__":
    main()
