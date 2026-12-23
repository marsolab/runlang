"""Compile and execute a fixed stage1 with empty generated-source and Zig caches."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from compare import build_watch, run_process

SOURCE = Path(__file__).with_name("identifiers.run").resolve()


def measure(prefix, stage, backend, tokens, hashes, watch):
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        cache = work / "global"
        env = dict(os.environ, ZIG_GLOBAL_CACHE_DIR=str(cache),
                   ZIG_LOCAL_CACHE_DIR=str(work / "local"))
        binary = work / "stage"
        flags = ["--backend=native"] if backend == "native" else []
        command = [prefix / "bin/run", "build", *flags, "-o", binary, stage]
        elapsed, peak, _ = run_process(watch, command, env=env)
        # The checked C input must be freshly emitted in the private cache.
        # The native backend can directly emit machine code without this file.
        if backend == "c":
            generated = list((cache / "runlang/generated").glob("*.c"))
            if len(generated) != 1 or not generated[0].stat().st_size:
                raise RuntimeError(f"missing fresh C input for {prefix}")
            digest = hashlib.sha256(generated[0].read_bytes()).digest()
            if digest != hashes.setdefault(prefix, digest):
                raise RuntimeError(f"inconsistent C input for {prefix}")
        run_process(watch, [binary, "tokens", SOURCE], tokens, env=env)
        return {f"fresh_{backend}_ms": elapsed, f"fresh_{backend}_peak_MiB": peak}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefixes", nargs="+", help="label=/path/to/zig-out")
    parser.add_argument("--stage1", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds must be positive")
    with tempfile.TemporaryDirectory() as directory:
        run(args, build_watch(Path(directory)))


def run(args, watch):
    prefixes = {k: Path(v).resolve() for k, v in (s.split("=", 1) for s in args.prefixes)}
    stage = args.stage1.resolve()
    hashes = {}
    tokens = {}
    results = {k: [] for k in prefixes}
    for label, prefix in prefixes.items():
        tokens[label] = subprocess.check_output([prefix / "bin/run", "tokens", SOURCE], timeout=30)
        if not tokens[label]:
            raise RuntimeError("expected nonempty compiler output")
    order = list(prefixes)
    for i in range(args.rounds + 1):
        for label in order:
            row = {}
            for backend in ("c", "native"):
                row.update(measure(prefixes[label], stage, backend, tokens[label], hashes, watch))
            print(f"Round {i} {label}", row, flush=True)
            if i:
                results[label].append(row)
        order = order[1:] + order[:1]
        args.out.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
