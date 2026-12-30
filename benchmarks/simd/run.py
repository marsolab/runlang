"""Measure scalar and fixed-width or portable Run slice kernels. Run on an idle host.

python3 benchmarks/simd/run.py zig-out/bin/run --revision "$(git rev-parse HEAD)"
"""
import argparse
import hashlib
import json
from pathlib import Path
import platform
from statistics import median
import subprocess
import tempfile
import time


def cpu():
    if platform.system() == "Darwin":
        return subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
    if Path("/proc/cpuinfo").exists():
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    return platform.processor() or platform.machine()


def measure(app, reverse, portable):
    output = subprocess.check_output([app] + ["reverse"] * reverse, text=True)
    lines = output.splitlines()
    width = None
    if portable:
        tag, current = lines.pop(0).split()
        width = int(current)
        if tag != "width" or width not in (0, 128, 256):
            raise ValueError("invalid kernel width")
    rows = {}
    for line in lines:
        op, n, repeats, loop, vector = line.split()
        key = (op, int(n), int(repeats))
        if key in rows or int(n) * int(repeats) != 65536:
            raise ValueError(f"unexpected benchmark row {line}")
        rows[key] = int(loop), int(vector)
    return width, rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("--revision", required=True, help="source revision of this installed compiler")
    parser.add_argument("--rounds", type=int, default=9)
    parser.add_argument("--builds", type=int, default=1, help="linked builds to time")
    parser.add_argument("--portable", action="store_true", help="use simd.map2 on scalar slices")
    parser.add_argument("--simd-width", type=int, choices=(128, 256), help="limit portable kernel width")
    parser.add_argument("--element", choices=("f32", "i32"), default="f32")
    parser.add_argument("--scalar-simd", action="store_true", help="force scalar vector lowering")
    args = parser.parse_args()
    if args.simd_width and (not args.portable or args.scalar_simd):
        parser.error("--simd-width requires --portable and excludes --scalar-simd")
    if args.builds < 1:
        parser.error("expected at least one build")
    if args.rounds < 1:
        parser.error("expected at least one round")
    flags = ["--backend=native"]
    if args.scalar_simd:
        flags.append("--scalar-simd")
    if args.simd_width:
        flags.append(f"--simd-width={args.simd_width}")
    results = {}
    build_ns = []
    width = None
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "kernels"
        source = Path(__file__).with_name("portable.run" if args.portable else "kernels.run")
        if args.element == "i32":
            # The same exact integer inputs fit both types. Change the
            # scalar and vector declarations together, keeping both loops.
            integer = Path(tmp) / "integer.run"
            integer.write_text(source.read_text().replace("f32", "i32"))
            source = integer
        for _ in range(args.builds):
            app.unlink(missing_ok=True)
            start = time.perf_counter_ns()
            subprocess.run([args.compiler, "build", *flags, "-o", app, source], check=True,
                           stdout=subprocess.DEVNULL)
            build_ns.append(time.perf_counter_ns() - start)
        binary_bytes = app.stat().st_size
        # The ordinary loop can now be vectorized. A separate build
        # keeps the scalar reference independent of that optimization.
        baseline = Path(tmp) / "baseline"
        if not args.scalar_simd:
            subprocess.run([args.compiler, "build", "--backend=native", "--scalar-simd",
                            "-o", baseline, source], check=True, stdout=subprocess.DEVNULL)
        for i in range(args.rounds):
            samples = {}
            apps = [app] if args.scalar_simd else [app, baseline]
            for binary in (apps if i % 2 == 0 else reversed(apps)):
                samples[binary] = measure(binary, i % 2, args.portable)
            current, rows = samples[app]
            if width not in (None, current):
                raise ValueError("unstable kernel width")
            width = current
            scalar_width, scalar_rows = samples[app if args.scalar_simd else baseline]
            if scalar_width not in (None, 0) or rows.keys() != scalar_rows.keys():
                raise ValueError("incompatible scalar reference")
            for key, (loop, vector) in rows.items():
                op, n, repeats = key
                row = results.setdefault(f"{op}/{n}", dict(elements=n, repeats=repeats,
                                                           scalar_ns=[], loop_ns=[], vector_ns=[]))
                row["scalar_ns"].append(scalar_rows[key][0])
                row["loop_ns"].append(loop)
                row["vector_ns"].append(vector)
    if set(results) != {f"{op}/{n}" for op in ("add", "transform") for n in (64, 65536)}:
        raise ValueError("unexpected set of benchmark cases")
    for row in results.values():
        count = row["elements"] * row["repeats"]
        for mode in ("scalar", "loop", "vector"):
            times = row[f"{mode}_ns"]
            if len(times) != args.rounds or min(times) <= 0:
                raise ValueError(f"invalid {mode} timings {times}")
            row[f"{mode}_million_elements_s"] = 1000 * count / median(times)
        row["loop_speedup"] = median(row["scalar_ns"]) / median(row["loop_ns"])
        row["speedup"] = median(row["scalar_ns"]) / median(row["vector_ns"])
    print(json.dumps(dict(cpu=cpu(), host=platform.platform(), revision=args.revision,
                          compiler_sha256=hashlib.sha256(args.compiler.read_bytes()).hexdigest(),
                          flags=flags, element=args.element, portable=args.portable,
                          selected_width=width, binary_bytes=binary_bytes, build_ns=build_ns,
                          median_build_ms=median(build_ns) / 1e6, results=results), indent=2))


if __name__ == "__main__":
    main()
