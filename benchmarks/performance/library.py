"""Measure projection vs full JSON decoding and filtered vs unfiltered NFA."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from measure import measure, metadata, summary


def run(args, tmp):
    compiler = args.compiler.resolve()
    env = dict(os.environ, RUN_MAXPROCS="1", RUN_CACHE_DIR=str(tmp / "cache"))
    env.pop("RUN_PROFILE", None)
    result = metadata(compiler, dict(rounds=args.rounds, rows=args.rows, RUN_MAXPROCS=1))
    source = Path(__file__).with_suffix(".run").resolve()
    prefix = compiler.parent.parent
    reference = tmp / "reference"
    shutil.copytree(prefix / "share/run", reference / "share/run")
    module = reference / "share/run/stdlib/regex/regex.run"
    text = module.read_text()
    marker = "prefix: literalPrefix(p.insts, start.entry),"
    assert marker in text
    module.write_text(text.replace(marker, 'prefix: "",'))
    for variant, sdk in [("default", prefix), ("unfiltered", reference)]:
        subprocess.run([compiler, "build", "--runtime-prefix", sdk, "-o", tmp / variant, source],
                       cwd=tmp, env=env, check=True, timeout=300)

    def record(i):
        return {"id": i, "drop": [{"data": "example " * 12, "items": [True, 3.125, None, "A\nB"]}] * 4,
                "meta": {"source": "bench", "active": False, "timestamp": 1234567890}}

    rows = [json.dumps(record(i), separators=(",", ":")) for i in range(args.rows)]
    expected = sum(range(args.rows))
    cases = {"array": ("[" + ",".join(rows) + "]", expected),
             "ndjson": ("\n".join(rows), expected),
             "absent": ("x" * 32768, 0),
             "rare": (("x" * 8189 + "NEEDLE:17") * 4, 68),
             "frequent": ("NEEDLE:17 " * 512, 17 * 512),
             "short": ("prefix NEEDLE:17", 17)}
    for case, (content, checksum) in cases.items():
        path = tmp / (case + ".txt")
        path.write_text(content)
        labels = ["full", "fields"] if case in ("array", "ndjson") else ["unfiltered", "filtered"]
        samples = {name: {} for name in labels}
        for i in range(-2, args.rounds):
            for name in labels if i % 2 == 0 else reversed(labels):
                exe = tmp / ("unfiltered" if name == "unfiltered" else "default")
                p, wall, rss = measure([exe, path, case, name, str(args.rows)], tmp, env)
                if p.returncode != 0 or p.stderr:
                    raise RuntimeError((p.returncode, p.stderr))
                total, elapsed, count, allocated = map(int, p.stdout.split())
                assert total == checksum, (case, name, total, checksum)
                if i >= 0:
                    for metric, value in dict(kernel_ns=elapsed, process_ms=wall, allocations=count,
                                              allocated_bytes=allocated, peak_bytes=rss).items():
                        if value is not None:
                            samples[name].setdefault(metric, []).append(value)
        result["samples"][case] = samples
        stats = {name: {k: summary(v) for k, v in metrics.items()} for name, metrics in samples.items()}
        result.setdefault("summary", {})[case] = stats
        result.setdefault("size", {})[case] = len(content.encode())
        args.out.write_text(json.dumps(result, indent=2) + "\n")
        print(case, [(name, stats[name]["kernel_ns"]["median"] / 1e6) for name in labels], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("--rounds", type=int, default=9)
    parser.add_argument("--rows", type=int, default=1024)
    parser.add_argument("--out", type=Path, required=True)
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        run(options, Path(directory))
