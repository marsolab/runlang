"""Publish or regenerate per-case comparisons from a completed suite.py run."""

import argparse
from collections import defaultdict
import csv
from functools import lru_cache
import gzip
import json
import math
from pathlib import Path
import re
from statistics import median


LABELS = ("C", "First", "Port", "Run", "libc", "system", "system_threaded", "system_zig")
MODES = {
    "extended": ("",),
    "edges": ("",),
    "mixed": ("",),
    "kernels": ("", "_c", "_native", "_core"),
    "language": ("_c", "_native"),
    "access": ("",),
    "system_link": ("",),
    "system_access": ("",),
    "cold_build": ("",),
    "heap": ("_c", "_native", "_c_compiler", "_native_compiler"),
}
MEMORY = re.compile(r"^(?:shift_|mixed_(?:edge_)?)?(copy|move_right|move_left|right|left|disjoint|fill|zero|"
                    r"compare|first|last|equal|unequal)_\d+(?:_\d+)?$")


def suites(env):
    for suite in MODES:
        if suite == "cold_build" and not env["fresh_rounds"]:
            continue
        if suite in ("system_link", "system_access") and "libgcc_sha256" not in env:
            continue
        yield suite


def load(source):
    if source.is_dir():
        def read(name):
            return json.loads((source / f"{name}.json").read_bytes())

        results = {"environment": read("environment"), "inventory": read("inventory")}
        for suite in suites(results["environment"]):
            results[suite] = read(suite)
        return results
    return json.loads(gzip.decompress(source.read_bytes()))


def summary(samples):
    if any(not math.isfinite(x) or x < 0 for x in samples):
        raise ValueError(f"invalid sample series {samples}")
    center = median(samples)
    return center, median(abs(x - center) for x in samples)


def unit(suite, name):
    if name.endswith("_ms"):
        return "ms"
    if name.endswith("_peak_MiB"):
        return "MiB"
    if name.endswith(("_bytes", "_released")) or name in ("bytes", "released"):
        return "bytes"
    if suite == "heap" or name.endswith(("_allocs", "_frees", "_blocks")) or name in ("frames", "buffers", "chunks"):
        return "count"
    return "ns"


def sample_key(suite, label, mode):
    # The historical SDK predates unsafe/memory. Its public C entry is
    # the common historical comparison for all four kernel consumers.
    if label in LABELS[4:] or (suite == "kernels" and label == "C"):
        return label
    return label + mode


def rows(results):
    env = results["environment"]
    builds = set(env["installations"])
    if not {"C", "First", "Run"} <= builds:
        raise ValueError("the suite needs C, First and Run installations")
    for suite in suites(env):
        modes = MODES[suite]
        required = {sample_key(suite, b, m) for b in builds for m in modes}
        if suite in ("extended", "edges", "mixed", "kernels", "system_link"):
            required.add("libc")
        if suite == "language":
            required.update(("system", "system_threaded", "system_zig"))
        missing = required.difference(results[suite])
        if missing:
            raise ValueError(f"missing {suite} results for {sorted(missing)}")
        samples = {}
        for key, raw in results[suite].items():
            if suite == "heap":
                # heap.py checks that the independent profiles match exactly.
                if not raw:
                    raise ValueError(f"empty profile for {key}")
                samples[key] = {k: summary([v]) for k, v in raw.items()}
                continue
            n = env["fresh_rounds"] if suite == "cold_build" else env["rounds"]
            if len(raw) != n or not raw or not raw[0] or any(r.keys() != raw[0].keys() for r in raw):
                raise ValueError(f"incomplete results for {suite}/{key}")
            samples[key] = {k: summary([r[k] for r in raw]) for k in raw[0]}
        for mode in modes:
            selected = {}
            for label in LABELS:
                key = sample_key(suite, label, mode)
                if key in samples:
                    selected[label] = samples[key]
            if suite != "language":
                for label in builds.intersection(selected):
                    if selected[label].keys() != selected["Run"].keys():
                        raise ValueError(f"mismatched cases for {suite}/{label}{mode}")
            for case in selected["Run"]:
                values = {k: v[case] for k, v in selected.items() if case in v}
                if MEMORY.fullmatch(case) and "libc" not in values:
                    raise ValueError(f"missing libc timing for {suite}/{case}")
                yield suite, mode.lstrip("_") or "abi", case, unit(suite, case), values


def change(values, ref):
    if ref not in values or values[ref][0] == 0:
        return None
    return 100 * (values["Run"][0] / values[ref][0] - 1)


def flag(values, ref):
    delta = change(values, ref)
    if delta is None:
        return ""
    a, b = values["Run"], values[ref]
    if abs(a[0] - b[0]) > max(0.03 * b[0], 2 * (a[1] + b[1])):
        return "higher" if delta > 0 else "lower"
    return "within band"


@lru_cache(None)
def median_rank(n):
    # For independent continuous observations the number below the
    # population median is binomial(n, 1/2). Spend at most 2.5% in each tail.
    tail = 0
    for rank in range(n // 2):
        tail += math.comb(n, rank)
        if 40 * tail > 2**n:
            return rank - 1
    return -1


def paired_changes(run, reference):
    """Median percent change by round and a two-sided sign interval."""
    if not run or len(run) != len(reference) or any(v <= 0 for v in reference):
        return None
    pct = sorted(100 * (a / b - 1) for a, b in zip(run, reference))
    rank = median_rank(len(pct))
    if rank < 0:
        return median(pct), None, None
    return median(pct), pct[rank], pct[-1 - rank]


def paired(results, suite, mode, name, label):
    suffix = "" if mode == "abi" else "_" + mode
    key = sample_key(suite, label, suffix)
    rows = results[suite]
    return paired_changes([r[name] for r in rows["Run" + suffix]], [r[name] for r in rows[key]])


def spreadsheet(path, cases, results=None):
    with path.open("w", newline="") as stream:
        writer = csv.writer(stream)
        header = ["suite", "consumer", "case", "unit"]
        for label in LABELS:
            header.extend([label, label + "_mad"])
            if label != "Run":
                header.extend("run_vs_" + label + "_" + k for k in
                              ("pct", "band", "paired_pct", "paired_low_pct", "paired_high_pct"))
        writer.writerow(header)
        for suite, mode, name, scale, values in cases:
            fields = [suite, mode, name, scale]
            for label in LABELS:
                fields.extend(values.get(label, ("", "")))
                if label != "Run":
                    delta = change(values, label)
                    fields.extend(["" if delta is None else round(delta, 5), flag(values, label)])
                    interval = None
                    if results and label in values and scale in ("ms", "ns"):
                        interval = paired(results, suite, mode, name, label)
                    fields.extend("" if x is None else round(x, 5) for x in (interval or (None,) * 3))
            writer.writerow(fields)


def group(suite, name):
    match = MEMORY.fullmatch(name)
    if match:
        op = match[1]
        if op in ("left", "right", "move_left", "move_right", "disjoint"):
            return "memmove"
        if op in ("fill", "zero"):
            return "memset"
        return "memcpy" if op == "copy" else "memcmp"
    if suite in ("access", "system_access"):
        return name.split("_")[0]
    if suite == "language":
        return "literal" if name == "literal" else "sync"
    for pattern, title in (
        ("alloc|generation|vm_", "allocation and VM"),
        ("map", "maps"),
        ("slice", "slices"),
        ("format", "formatting"),
        ("dir_|cpu_count|poll_", "host APIs and poller"),
        ("identifiers|compile|stage1|fresh_", "programs and compiler"),
        ("utf8|bytes|c_string|concat|eq_|native_", "strings"),
    ):
        if re.match(pattern, name):
            return title
    return "scheduler and channels"


def bands(cases):
    data = defaultdict(list)
    for suite, mode, name, scale, values in cases:
        if scale not in ("ms", "ns"):
            continue
        for ref in ("C", "libc", "system", "system_threaded", "system_zig"):
            pct = change(values, ref)
            if pct is None:
                continue
            key = (suite, mode, group(suite, name), ref)
            data[key].append((pct, name, flag(values, ref)))
    for key, metrics in data.items():
        largest, case, _ = max(metrics)
        counts = [sum(f == band for _, _, f in metrics) for band in ("lower", "within band", "higher")]
        yield (*key, *map(str, counts), f"`{case}` {largest:+.1f}%")


def detail(suite, name):
    if suite == "kernels":
        return name.startswith(("copy_", "move_right_", "zero_", "compare_")) and name.endswith(("_31_1", "_4096_1"))
    if suite == "heap":
        return name in ("requests", "requested_bytes", "peak_bytes", "external_copies", "external_copy_bytes")
    if suite == "mixed":
        return True
    if suite in ("access", "system_access"):
        return name.startswith("large_") or name.endswith(("_32", "_129", "_4096", "_32768", "_65536"))
    if suite == "edges":
        return name.endswith(("_128_2", "_256_2", "_129_129", "_256_1", "_4096_31", "_4096_4096"))
    if suite in ("extended", "system_link") and MEMORY.fullmatch(name):
        return name.endswith(("_8_0", "_31_1", "_256_0", "_4096_1", "_65536_0", "_4194304_1"))
    return True


def report(path, env, cases):
    sections = defaultdict(list)
    controls = []

    def sample(values, label):
        if label not in values:
            return "—"
        v, mad = values[label]
        if mad == 0 and int(v) == v:
            return str(int(v))
        return f"{v:.5g} ± {mad:.2g}"

    def percent(values, label):
        delta = change(values, label)
        return "—" if delta is None else f"{delta:+.1f}%"

    for suite, mode, name, scale, values in cases:
        if not detail(suite, name):
            continue
        external = "libc"
        if suite == "language":
            external = "system_zig" if name == "literal" else "system_threaded"
            if scale == "ns":
                labels = ("system", "system_threaded", "system_zig")
                controls.append([mode, f"`{name}`", sample(values, "Run"),
                                 *(sample(values, label) for label in labels),
                                 *(percent(values, label) for label in labels)])
        row = [f"`{name}`", scale]
        row.extend(sample(values, label) for label in ("C", "First", "Port", "Run", external))
        row.extend(percent(values, label) for label in ("C", "First", "Port", external))
        sections[suite, mode].append(row)

    lines = [
        f'# Runtime measurements on {env["os"]}', "",
        f'{env["cpu"]}, {env["page_bytes"]:,}-byte pages, Zig {env["zig"]} ReleaseFast, {env["cc"]}.',
        f'{env["rounds"]} timed rounds after warm-up and {env["fresh_rounds"]} fresh-cache rounds.',
        f'Seed `{env["seed"]}`.', "",
        "See the [benchmark method](../../README.md) for the four installations, input and counter definitions.",
        "The [raw data](samples.json.gz) include every sample, the source inventory and installation hashes.",
        "Use `report.py` to export all cases to CSV.", "",
        "## Timing by operation", "",
        "Each count is a number of individual timing cases. Lower and higher require both a change",
        "over 3% and a difference larger than twice the sum of the two median absolute deviations.",
        "The band is a screening rule. It cannot establish statistical equivalence. The last column",
        "shows the largest signed change in the group, including cases inside the band.", "",
    ]

    def table(header, data):
        lines.append("| " + " | ".join(header) + " |")
        lines.append("| --- |" + " ---: |" * (len(header) - 1))
        lines.extend("| " + " | ".join(row) + " |" for row in data)
        lines.append("")

    table(["Suite", "Consumer", "Group", "Reference", "Lower", "In band", "Higher", "Largest Δ"], bands(cases))
    if env.get("memory_symbols"):
        lines.extend(["## Memory functions in each executable", "",
                      "Import means the platform provides the symbol. Local means the executable",
                      "contains the implementation. A dash means the symbol is absent.", ""])
        functions = ("memcpy", "memmove", "memset", "memcmp")
        table(["Suite", "Installation", *functions],
              ([name, label, *(symbols.get(f, "—") for f in functions)]
               for name, builds in env["memory_symbols"].items() for label, symbols in builds.items()))
    if controls:
        lines.extend(["## Standalone C controls", "",
                      "Values are nanoseconds per operation. The direct literal lookup assumes a valid",
                      "key. The other two C programs preserve both the fallback and the bounds check.",
                      "They also create and join a thread before timing to exercise threaded pthread paths.", ""])
        table(["Backend", "Case", "Run", "Clang", "Clang threaded", "Zig cc threaded",
               "Δ Clang", "Δ threaded", "Δ Zig cc"], controls)
    lines.extend([
        "## Selected cases", "",
        "Values are median ± MAD or exact counts. Changes compare Run with each column using",
        "unrounded medians. Negative time changes mean faster execution. External means libc for",
        "memory, checked Zig cc for literals and threaded Clang for synchronization. The C column",
        "for all kernel consumers uses the historical C ABI. A dash means the",
        "measurement or percentage is unavailable.", "",
    ])
    for (suite, mode), entries in sections.items():
        lines.extend([f"### {suite} ({mode})", ""])
        table(["Case", "Unit", "C", "First", "Port", "Run", "External", "Δ C", "Δ First", "Δ Port", "Δ external"], entries)
    path.write_text("\n".join(lines), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="suite output directory or samples.json.gz")
    parser.add_argument("--publish", type=Path, help="new local directory for README.md and samples.json.gz")
    parser.add_argument("--csv", type=Path, help="write a table of all cases")
    args = parser.parse_args()
    if not args.publish and not args.csv:
        parser.error("specify --publish or --csv")
    results = load(args.source)
    cases = list(rows(results))
    if args.csv:
        spreadsheet(args.csv, cases, results)
    if args.publish:
        args.publish.mkdir(parents=True)
        raw = json.dumps(results, separators=(",", ":"), allow_nan=False).encode()
        (args.publish / "samples.json.gz").write_bytes(gzip.compress(raw, mtime=0))
        report(args.publish / "README.md", results["environment"], cases)
    print(f"Compared {len(cases)} cases")


if __name__ == "__main__":
    main()
