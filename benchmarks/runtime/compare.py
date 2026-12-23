"""Compare multiple ReleaseFast install prefixes against a fixed stage1 input."""

import argparse
import collections
import hashlib
import json
import os
import platform
import re
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path


def compile_caller(prefix, output, source="compare.c", kernel=None, cpu_source=None,
                   program="hosted.run", flags=(), instrument=None, library_dir=None,
                   support=None):
    cc = [os.environ.get("RUN_BENCH_CC", "clang"), "-O3", "-fno-builtin", *flags]
    if sys.platform == "darwin":
        cc.append("-mmacosx-version-min=" + platform.mac_ver()[0])
    if prefix is None:
        subprocess.run([*cc, "-DRUN_BENCH_LIBC", Path(__file__).with_name(source),
                        "-lpthread", "-o", output], check=True)
        return
    cc.extend(["-I", prefix / "include/run"])
    extra = []
    if cpu_source:
        # The later Git tree already normalizes CPU counts in Run. Compile
        # only its predecessor's CPU query, including the matching platform
        # header. Leave all other symbols and benchmark inputs unchanged.
        api = (cpu_source / "run_runtime_api.c").read_text()
        start = api.index("int64_t run_runtime_num_cpu(void) {")
        query = api[start:api.index("\n}", start) + 2]
        query = query.replace("run_runtime_num_cpu", "historical_num_cpu")
        cpu = output.with_suffix(".cpu.c")
        cpu.write_text('#include "run_platform.h"\n' + query + "\n")
        cpu_object = cpu.with_suffix(".o")
        subprocess.run(["zig", "cc", "-O3", "-D_GNU_SOURCE", "-I", cpu_source,
                        "-c", cpu, "-o", cpu_object], check=True)
        cc.append("-DRUN_CPU_REFERENCE")
        extra.append(cpu_object)
    if kernel in ("c", "native"):
        client = output.with_suffix(".client.o")
        backend = ["--backend=native"] if kernel == "native" else []
        subprocess.run([prefix / "bin/run", "build", *backend, "-c", "-o", client,
                        Path(__file__).parent / program], check=True)
        if instrument:
            instrument(client)
        if program == "hosted.run":
            cc.append("-DRUN_HOSTED")
        extra.append(client)
    elif kernel == "core":
        cc.append("-DRUN_FREESTANDING")
    obj = output.with_suffix(".o")
    subprocess.run([*cc, "-c", Path(__file__).with_name(source), "-o", obj], check=True)
    library_dir = library_dir or prefix / "lib"
    link = ["zig", "cc", obj, *extra, library_dir / "librunrt.a", library_dir / "librunxev.a"]
    if support:
        # Resolve integer helpers before compiler-rt. On Linux pulling a
        # compiler-rt object for e.g. __divti3 can also define memcpy locally.
        link.append(support)
    link.append("-lpthread")
    if kernel == "c":
        link.append("-fsanitize=undefined")
    if sys.platform == "linux":
        link.append("-lunwind")
    subprocess.run([*link, "-o", output], check=True)


MEMORY_SYMBOLS = {"memcpy", "memmove", "memset", "memcmp"}


def memory_symbols(executable):
    symbols = {}
    for row in subprocess.check_output(["nm", executable], text=True).splitlines():
        parts = row.split()
        if len(parts) < 2:
            continue
        name = parts[-1].split("@", 1)[0]
        if sys.platform == "darwin":
            name = name.removeprefix("_")
        if name in MEMORY_SYMBOLS:
            symbols[name] = "import" if parts[-2] == "U" else "local"
    return symbols


def system_support():
    filename = subprocess.check_output([os.environ.get("RUN_BENCH_CC", "clang"),
                                       "--rtlib=libgcc", "--print-libgcc-file-name"], text=True)
    support = Path(filename.strip())
    if not support.is_file() or support.name != "libgcc.a":
        raise ValueError(f"expected the system libgcc archive, got {support}")
    return support


def build_watch(work):
    watch = work / "watch"
    subprocess.run([os.environ.get("RUN_BENCH_CC", "clang"), "-O2",
                    Path(__file__).with_name("watch.c"), "-o", watch], check=True)
    return watch


def run_process(watch, cmd, expected=None, *, env=None):
    data = subprocess.check_output([watch, *cmd],
                                   env=dict(os.environ if env is None else env, RUN_MAXPROCS="1"),
                                   timeout=300)
    # The separator belongs to the launcher. Preserve even an unterminated
    # last line or a binary payload from the actual program.
    output, metrics, _ = data.rsplit(b"\n", 2)
    if expected is not None and output != expected:
        raise ValueError(f"unexpected output from {cmd[0]}: {output!r}")
    elapsed, peak = map(int, metrics.split())
    return elapsed / 1e6, peak / (1048576 if sys.platform == "darwin" else 1024), output


def prepare_directories(work):
    for count in (32, 2048):
        directory = work / f"names-{count}"
        directory.mkdir()
        for i in range(count):
            # Both sizes are powers of two. An odd stride visits every file once.
            index = (i * 173) % count
            (directory / f"run-file-{index:05d}-{index % 97:02d}.run").touch()


def measure_directories(work, executable):
    timings = {}
    for count in (32, 2048):
        raw = subprocess.check_output([executable, work / f"names-{count}", str(count)],
                                      text=True, timeout=60)
        timings.update({k: float(v) for k, v in (line.split() for line in raw.splitlines())})
    return timings


def prepare_source(stage, work):
    corpus = work / "source.txt"
    data = b"\n".join(p.read_bytes() for p in sorted(stage.glob("*.run"))
                      if not p.name.endswith("_test.run"))
    corpus.write_bytes(data)
    words = collections.Counter(re.findall(rb"[a-zA-Z0-9_]+", data))
    checksum = sum(n * n for n in words.values())
    expected = f"{sum(words.values())} {len(words)} {checksum}\n".encode()
    return corpus, expected


def prepare_apps(prefix, directory, source_data):
    source = Path(__file__).with_name("identifiers.run")
    corpus, expected = source_data
    apps = {}
    for backend, flags in [("c", []), ("native", ["--backend=native"])]:
        app = directory / backend
        subprocess.run([prefix / "bin/run", "build", *flags, "-o", app, source], check=True)
        counted = directory / (backend + "-counts")
        compile_caller(prefix, counted, "allocations.c", backend, program=source.name)
        reports = []
        for _ in range(2):
            raw = subprocess.check_output([counted, corpus], timeout=30,
                                          env=dict(os.environ, RUN_MAXPROCS="1"))
            if not raw.startswith(expected):
                raise ValueError(f"incorrect output from {counted}: {raw!r}")
            reports.append({key: int(value) for key, value in
                            (row.split() for row in raw[len(expected):].decode().splitlines())})
        if reports[0] != reports[1] or set(reports[0]) != {"allocs", "frees", "bytes", "released"}:
            raise ValueError(f"inconsistent allocation counters for {app}: {reports}")
        apps[backend] = (app, reports[0])
    return apps


def measure(prefix, caller, work, stage, mode, source, apps, full_build, checks, iteration, watch):
    flags = [mode] if mode and mode != "--access" else []
    if mode == "--mixed":
        # Change the trace between rounds. Use the same trace for every
        # installation in a round, including the independent libc process.
        flags.append(str(1337 + iteration))
    raw = subprocess.check_output([caller, *flags], text=True)
    values = {key: float(value) for key, value in (line.split() for line in raw.splitlines())}
    if mode == "--access":
        for trace in ("grow", "alternate", "fixed", "shrink", "read", "write", "wide", "batch"):
            _, peak, output = run_process(watch, [caller, trace])
            values[f"large_{trace}_peak_MiB"] = peak
            raw = output.decode()
            values.update({k: float(v) for k, v in (line.split() for line in raw.splitlines())})
    if stage:
        values.update(measure_directories(work, caller.parent / "directory"))
        suite = subprocess.check_output([prefix / "bin/runtime-bench"], cwd=work,
                                        env=dict(os.environ, RUN_MAXPROCS="1",
                                                 RUN_BENCH_RESULTS=str(work / "bench.json")))
        for row in json.loads(suite)["results"]:
            if row["name"] in ("spawn", "context_switch", "channel_throughput",
                               "work_steal", "scheduler_throughput", "poll_delivery"):
                values[row["name"]] = row["ns_per_op"]
        concurrency = subprocess.check_output([caller.with_name("concurrency")],
                                              text=True, timeout=60)
        values.update({key: float(value) for key, value in
                       (line.split() for line in concurrency.splitlines())})
        corpus, expected = source
        for backend, (app, counters) in apps.items():
            elapsed, peak, _ = run_process(watch, [app, corpus], expected)
            values[f"identifiers_{backend}_ms"] = elapsed
            values[f"identifiers_{backend}_peak_MiB"] = peak
            values.update({f"identifiers_{backend}_{k}": v for k, v in counters.items()})
        build = [prefix / "bin/run", "build"]
        measurements = [("stage1", ["--emit-c-only", caller.parent / "compiler.c"])]
        if full_build:
            for backend, flags in [("c", []), ("native", ["--backend=native"])]:
                measurements.append(("compile_" + backend, [*flags, "-o", caller.parent / "stage"]))
        for key, flags in measurements:
            artifact = flags[-1]
            artifact.unlink(missing_ok=True)
            elapsed, peak, _ = run_process(watch, [*build, *flags, stage])
            values[key + "_ms"] = elapsed
            values[key + "_peak_MiB"] = peak
            # Verify after stopping the clock. The three compilers can emit
            # different C, but a given compiler must reproduce its warm-up.
            if key == "stage1":
                digest = hashlib.sha256(artifact.read_bytes()).digest()
                if not artifact.stat().st_size or digest != checks.setdefault(key, digest):
                    raise ValueError(f"empty or inconsistent translation from {prefix}")
            else:
                source_path = Path(__file__).with_name("identifiers.run")
                run_process(watch, [artifact, "tokens", source_path], checks["tokens"])
    return values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefixes", nargs="+", help="label=/path/to/zig-out")
    parser.add_argument("--access", action="store_true",
                        help="measure first use of recycled blocks, byte equality and slice access")
    parser.add_argument("--kernels", action="store_true", help="compare direct ABI, hosted C, hosted native and standalone core kernels")
    parser.add_argument("--libc", action="store_true",
                        help="also time an independent buffer caller linked only against the system libc")
    parser.add_argument("--system-link", action="store_true",
                        help="on Linux, link the same archives with system memory functions")
    parser.add_argument("--symbols", type=Path, help="record linked memory symbols as JSON")
    parser.add_argument("--stage1", type=Path, help="also run scheduler suite and translate this stage1")
    parser.add_argument("--pre-policy", type=Path, help="PrePolicy/src/runtime for the C column's original CPU query")
    parser.add_argument("--extended", action="store_true", help="measure both alignments from 0 to 4 MiB")
    parser.add_argument("--edges", action="store_true",
                        help="measure page crossings and different overlap distances")
    parser.add_argument("--mixed", action="store_true",
                        help="vary length, alignment, overlap and first mismatch within each timed loop")
    parser.add_argument("--full-build", action="store_true", help="also link stage1 using each backend")
    parser.add_argument("--rounds", type=int, default=9)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds must be positive")
    if args.system_link and (sys.platform != "linux" or args.stage1 or not (args.extended or args.access)):
        parser.error("--system-link requires standalone --extended or --access on Linux")
    support = system_support() if args.system_link else None
    if args.access and (args.libc or args.stage1 or args.extended or args.kernels or args.edges or
                        args.mixed or args.pre_policy):
        parser.error("--access requires standalone runtime installations")
    if args.full_build and not args.stage1:
        parser.error("--full-build requires --stage1")
    prefixes = {k: Path(v).resolve() for k, v in (s.split("=", 1) for s in args.prefixes)}
    if args.pre_policy and ("C" not in prefixes or args.kernels):
        parser.error("--pre-policy requires a C= prefix in the runtime suite")
    if args.kernels and (args.extended or args.stage1):
        parser.error("--kernels is a separate memory-only suite")
    if (args.edges or args.mixed) and (args.extended or args.stage1 or args.kernels or
                                      args.pre_policy or (args.edges and args.mixed)):
        parser.error("--edges and --mixed are separate memory-only suites")
    modes = {}
    if args.kernels:
        for label, path in list(prefixes.items()):
            if not (path / "include/run/run_core.h").is_file():
                continue
            for mode in ["c", "native", "core"]:
                key = label + "_" + mode
                prefixes[key] = path
                modes[key] = mode
    if args.libc:
        if "libc" in prefixes:
            parser.error("the label libc is reserved for --libc")
        prefixes["libc"] = None
    results = {k: [] for k in prefixes}
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        watch = build_watch(work) if args.stage1 or args.access else None
        if args.stage1:
            prepare_directories(work)
        source = prepare_source(args.stage1, work) if args.stage1 else None
        callers, apps, checks, symbols = {}, {}, {}, {}
        for i, (label, prefix) in enumerate(prefixes.items()):
            directory = work / str(i)
            directory.mkdir()
            checks[label] = {}
            if prefix is not None and args.full_build:
                checks[label]["tokens"] = subprocess.check_output(
                    [prefix / "bin/run", "tokens", Path(__file__).with_name("identifiers.run")],
                    timeout=30)
            callers[label] = directory / "compare"
            compile_caller(prefix, callers[label], source="access.c" if args.access else "compare.c",
                           kernel=modes.get(label),
                           cpu_source=args.pre_policy if label == "C" else None, support=support)
            if args.system_link or args.symbols:
                bindings = memory_symbols(callers[label])
                symbols[label] = bindings
                require_all = args.extended and label in ("C", "libc")
                if args.system_link and ("local" in bindings.values() or
                                         (require_all and bindings.keys() != MEMORY_SYMBOLS)):
                    raise ValueError(f"{label} failed the system link check: {bindings}")
            if prefix is not None and args.stage1:
                compile_caller(prefix, directory / "concurrency", "concurrency.c")
                compile_caller(prefix, directory / "directory", "directory.c")
                apps[label] = prepare_apps(prefix, directory, source)
        if args.symbols:
            args.symbols.write_text(json.dumps(symbols, indent=2, sort_keys=True) + "\n")
        # Warm up every executable. Rotate the order to reduce drift.
        mode = "--kernels" if args.kernels else ("--extended" if args.extended else None)
        if args.edges:
            mode = "--edges"
        if args.mixed:
            mode = "--mixed"
        if args.access:
            mode = "--access"
        order = list(prefixes)
        for i in range(args.rounds + 1):
            for label in order:
                stage = args.stage1 if prefixes[label] is not None else None
                sample = measure(prefixes[label], callers[label], work, stage, mode,
                                 source, apps.get(label), args.full_build, checks[label], i, watch)
                if i:
                    results[label].append(sample)
            order = order[1:] + order[:1]
            args.out.write_text(json.dumps(results, indent=2) + "\n")
    print("median ± median absolute deviation", *prefixes)
    for name in next(iter(results.values()))[0]:
        columns = []
        for label, series in results.items():
            if prefixes[label] is None and name not in series[0]:
                columns.append(f"{'':>19}")
                continue
            data = [row[name] for row in series]
            med = statistics.median(data)
            mad = statistics.median(abs(x - med) for x in data)
            columns.append(f"{med:9.3f} ± {mad:7.3f}")
        print(f"{name:24}", *columns)


if __name__ == "__main__":
    main()
