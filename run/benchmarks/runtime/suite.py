"""Run all comparisons serially against restored ReleaseFast installations."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

from compare import system_support


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def version(*cmd):
    return subprocess.check_output(cmd, text=True).splitlines()[0]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cpu():
    if sys.platform == "darwin":
        return version("sysctl", "-n", "machdep.cpu.brand_string")
    if sys.platform.startswith("linux"):
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            key, _, value = line.partition(":")
            if key.strip() in ("model name", "Hardware"):
                return value.strip()
    return platform.processor() or platform.machine()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("references", type=Path, help="directory from baselines/restore.py")
    parser.add_argument("--prefix", type=Path, default=ROOT / "zig-out/comparison",
                        help="comparison-sdk installation containing the C backend and Run tools")
    parser.add_argument("--port", type=Path, help="also include an intermediate Run installation")
    parser.add_argument("--out", type=Path, required=True, help="new results directory")
    parser.add_argument("--rounds", type=int, default=11)
    parser.add_argument("--fresh-rounds", type=int, default=5,
                        help="full stage1 builds with new caches per run, zero skips them")
    parser.add_argument("--objcopy", default="llvm-objcopy")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds must be positive")
    if args.fresh_rounds < 0:
        parser.error("fresh-rounds must be nonnegative")
    refs = args.references.resolve()
    stage = refs / "C/stage1"
    builds = {"C": refs / "C/zig-out", "First": refs / "First/zig-out"}
    if args.port:
        builds["Port"] = args.port.resolve()
    builds["Run"] = args.prefix.resolve()
    versions = {
        "os": platform.platform(),
        "machine": platform.machine(),
        "cpu": cpu(),
        "logical_cpus": os.cpu_count(),
        "page_bytes": os.sysconf("SC_PAGESIZE"),
        "python": platform.python_version(),
        "zig": version("zig", "version"),
        "cc": version(os.environ.get("RUN_BENCH_CC", "clang"), "--version"),
        "objcopy": version(args.objcopy, "--version"),
        "rounds": args.rounds,
        "fresh_rounds": args.fresh_rounds,
        "seed": digest(ROOT / "bootstrap/run.c"),
        "inputs": {p.name: digest(p) for p in sorted(stage.glob("*.run"))
                   if not p.name.endswith("_test.run")},
        "benchmarks": {p.name: digest(p) for p in sorted(HERE.iterdir())
                       if p.suffix in (".py", ".c", ".h", ".run")},
        "installations": {
            label: {name: digest(path / name) for name in
                    ("bin/run", "bin/runtime-bench", "lib/librunrt.a", "lib/librunxev.a")}
            for label, path in builds.items()
        },
    }
    if versions["zig"] != "0.16.0" or not versions["inputs"]:
        parser.error("expected Zig 0.16.0 and the historical compiler sources")
    if sys.platform == "linux":
        versions["libgcc_sha256"] = digest(system_support())
    destination = args.out.resolve()
    destination.mkdir(parents=True)
    (destination / "environment.json").write_text(json.dumps(versions, indent=2) + "\n")
    with (destination / "inventory.json").open("w") as stream:
        subprocess.run([sys.executable, HERE / "inventory.py", "--json", "--references", refs],
                       stdout=stream, check=True)

    def run(script, name, *options):
        print(f"Measuring {name}", flush=True)
        cmd = [sys.executable, HERE / script, *(f"{k}={p}" for k, p in builds.items()),
               *options, "--out", destination / f"{name}.json"]
        record = name in ("extended", "access", "system_link", "system_access")
        if record:
            symbols = destination / f"{name}-symbols.json"
            cmd += ["--symbols", symbols]
        with (destination / f"{name}.log").open("w") as log:
            subprocess.run(cmd, cwd=ROOT, stdout=log, check=True)
        if record:
            versions.setdefault("memory_symbols", {})[name] = json.loads(symbols.read_bytes())
            (destination / "environment.json").write_text(json.dumps(versions, indent=2) + "\n")

    repeats = ["--rounds", str(args.rounds)]
    for suite in ("extended", "edges", "mixed", "kernels"):
        options = ["--" + suite, "--libc", *repeats]
        if suite == "extended":
            options += ["--stage1", stage, "--full-build", "--pre-policy", refs / "PrePolicy/src/runtime"]
        run("compare.py", suite, *options)
    run("compare.py", "access", "--access", *repeats)
    if sys.platform == "linux":
        run("compare.py", "system_link", "--system-link", "--extended", "--libc",
            "--pre-policy", refs / "PrePolicy/src/runtime", *repeats)
        run("compare.py", "system_access", "--system-link", "--access", *repeats)
    run("language.py", "language", "--objcopy", args.objcopy, *repeats)
    run("heap.py", "heap", "--objcopy", args.objcopy, "--stage1", stage, "--compiler")
    if args.fresh_rounds:
        run("cold_build.py", "cold_build", "--stage1", stage, "--rounds", str(args.fresh_rounds))
    print(f"Completed all suites in {destination}")


if __name__ == "__main__":
    main()
