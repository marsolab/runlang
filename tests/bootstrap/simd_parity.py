"""Check SIMD expression types and diagnostics against the installed native compiler."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[2]
LANES = {
    "f32": (4, 8), "f64": (2, 4), "i32": (4, 8),
    "i16": (8, 16), "i8": (16, 32), "bool": (2, 4, 8, 16, 32),
}


def matrix():
    # Keep the expected results independent of the compiler's operation table.
    for elem, sizes in LANES.items():
        for n in sizes:
            ty = f"v{n}{elem}"
            numeric_error = "expected a numeric SIMD vector" if elem == "bool" else None
            float_error = None if elem in ("f32", "f64") else "expected floating point vector"
            for op in ("+", "-", "*", "/"):
                yield ty, f"v {op} v", ty, numeric_error
            yield ty, "v % v", ty, numeric_error or "invalid SIMD operator %"
            for op in ("==", "!=", "<", ">", "<=", ">="):
                yield ty, f"v {op} v", f"v{n}bool", numeric_error
            for call in ("sqrt(v)", "abs(v)", "floor(v)", "ceil(v)", "round(v)", "fma(v,v,v)"):
                yield ty, f"simd.{call}", ty, numeric_error or float_error
            for call in ("min(v,v)", "max(v,v)", "clamp(v,v,v)"):
                yield ty, f"simd.{call}", ty, numeric_error
            for call in ("hadd(v)", "dot(v,v)"):
                yield ty, f"simd.{call}", elem, numeric_error
            for name, src, dst in (("i32ToF32", "i32", "f32"), ("f32ToI32", "f32", "i32")):
                error = None if elem == src else "invalid SIMD conversion"
                yield ty, f"simd.{name}(v)", f"v{n}{dst}", numeric_error or error


MIXED = (
    ("v4f32", "(v + v) * v", "v4f32", None),
    ("v4i32", "simd.select(v == v,v,v)", "v4i32", None),
    ("v4i32", "v + 1", None, "matching vector operands"),
    ("v4i32", "v + v8i32{1,2,3,4,5,6,7,8}", None, "matching vector operands"),
    ("v4i32", "simd.min(v,v4f32{1,2,3,4})", None, "type mismatch"),
    ("v4i32", "simd.select(v2bool{true,false},v,v)", None, "mask type mismatch"),
)


def compare(case, compiler, prefix):
    ty, expression, result, error = case
    binding = "x :=" if error else f"var x {result} ="
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "main.run").write_text(
            'package main\nuse "simd"\npub fun main() {\n'
            f'    var v {ty}\n    {binding} {expression}\n}}\n'
        )
        obj = work / "probe.o"
        failures = []
        for args in (("check", "--no-color"), ("build", "-c", "-o", obj)):
            proc = subprocess.run(
                [compiler, *args, "--runtime-prefix", prefix, "main.run"],
                cwd=work, env=dict(os.environ, PATH=""), capture_output=True, text=True, timeout=90,
            )
            if proc.returncode != int(error is not None) or (
                error and (error not in proc.stderr or "main.run:5:" not in proc.stderr)
            ):
                message = proc.stderr.strip() or "no diagnostic"
                failures.append(f"{args[0]} exited {proc.returncode}: {message}")
        if not error and (not obj.is_file() or not obj.stat().st_size):
            failures.append("missing native object")
        if error and obj.exists():
            failures.append("failed build wrote an object")
        if failures:
            return f"{ty} {expression} expected {error or result!r}: " + "\n".join(failures)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT / "zig-out/bin/run")
    parser.add_argument("--runtime-prefix", type=Path)
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    compiler = args.compiler.resolve()
    prefix = (args.runtime_prefix or compiler.parent.parent).resolve()
    cases = list(matrix())
    if len(cases) != 360:
        raise AssertionError(f"incomplete SIMD matrix: {len(cases)} cases")
    with ThreadPoolExecutor(max_workers=args.jobs) as workers:
        results = workers.map(lambda case: compare(case, compiler, prefix), [*cases, *MIXED])
        failures = [message for message in results if message]
    if failures:
        raise AssertionError(f"{len(failures)} SIMD cases failed:\n" + "\n".join(failures))
    accepted = sum(error is None for _, _, _, error in cases)
    print(f"{len(cases)} SIMD cases matched: {accepted} accepted, {len(cases) - accepted} rejected, "
          f"plus {len(MIXED)} mixed expressions")


if __name__ == "__main__":
    main()
