"""Measure literal creation and uncontended synchronization on installed SDKs."""
import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile

from compare import compile_caller


def instrument(client, objcopy):
    # Only redirect calls made by the program. Calls inside the runtime (for
    # example from the launcher) do not belong to the measured operation.
    prefix = "_" if sys.platform == "darwin" else ""
    args = [objcopy]
    for entry in ("new", "frame_open", "chunk"):
        probe = entry.split("_")[0]
        args.extend(["--redefine-sym", f"{prefix}run_native_str_{entry}={prefix}count_{probe}"])
    subprocess.run([*args, client], check=True)


def run(program):
    p = subprocess.run([program], check=True, env=dict(os.environ, RUN_MAXPROCS="1"),
                       capture_output=True, text=True, timeout=90)
    return {k: float(v) for k, v in (row.split() for row in p.stdout.splitlines())}


def prepare(prefix, directory, mode, objcopy):
    programs = []
    metrics = {}
    flags = ["-DREFERENCE"] if not prefix else []
    if not prefix and mode in ("threaded", "zig"):
        flags.extend(["-DSTART_THREAD", "-DCHECKED"])
    for package in ("literals", "sync"):
        if package == "sync" and prefix:
            catalog = (prefix / "share/run/stdlib/packages.txt").read_text()
            if "+sync" not in catalog.splitlines():
                continue
        app = directory / package
        opts = flags + (["-DLITERALS"] if package == "literals" else [])
        if mode == "zig":
            # Mirror driverNativeCc's flags for a small hosted C unit.
            subprocess.run(["zig", "cc", "-O1", "-gline-tables-only", "-fsanitize=undefined",
                            "-fno-stack-protector", "-D_GNU_SOURCE", *opts,
                            Path(__file__).with_name("language.c"), "-lpthread", "-o", app],
                           check=True)
        else:
            compile_caller(prefix, app, "language.c", mode, program=package + ".run", flags=opts)
        programs.append(app)
        if package == "literals" and mode == "native":
            metrics["literal_object_bytes"] = app.with_suffix(".client.o").stat().st_size
            counted = directory / "counted"
            compile_caller(prefix, counted, "language.c", mode, program=package + ".run",
                           flags=[*opts, "-DCOUNT_CALLS"],
                           instrument=lambda obj: instrument(obj, objcopy))
            counters = run(counted)
            counters.pop("literal")
            if counters.keys() != {"frames", "buffers", "chunks"}:
                raise RuntimeError(f"wrong counters in {counted}")
            metrics.update(counters)
    return programs, metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", nargs="+", help="label=/path/to/installed/prefix")
    parser.add_argument("--rounds", type=int, default=9)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--objcopy", default="llvm-objcopy")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("use at least one timed round")
    setups = {"system": (None, None), "system_threaded": (None, "threaded"),
              "system_zig": (None, "zig")}
    for pair in args.prefix:
        key, path = pair.split("=", 1)
        for mode in ("c", "native"):
            setups[f"{key}_{mode}"] = (Path(path).resolve(), mode)
    results = defaultdict(list)
    with tempfile.TemporaryDirectory() as temp:
        suites = {}
        for index, (key, (prefix, mode)) in enumerate(setups.items()):
            directory = Path(temp) / str(index)
            directory.mkdir()
            suites[key] = prepare(prefix, directory, mode, args.objcopy)
        order = list(suites)
        for r in range(args.rounds + 1):
            for key in order:
                programs, metrics = suites[key]
                row = metrics.copy()
                for exe in programs:
                    row.update(run(exe))
                if r:
                    results[key].append(row)
            order = order[1:] + order[:1]
    args.out.write_text(json.dumps(results, indent=2) + "\n")
    print("median and MAD", *results)
    for metric in dict.fromkeys(k for rows in results.values() for k in rows[0]):
        fields = []
        for rows in results.values():
            samples = [r[metric] for r in rows if metric in r]
            if not samples:
                fields.append("-")
                continue
            center = statistics.median(samples)
            mad = statistics.median(abs(t - center) for t in samples)
            fields.append(f"{center:.3f} ± {mad:.3f}")
        print(metric, *fields, sep="\t")


if __name__ == "__main__":
    main()
