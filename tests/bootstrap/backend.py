"""Build through Stage 3 using the native CLI and compare C and program behavior."""

import argparse
import hashlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

import ownership


ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "tests/e2e/cases"
SELF_COMPILE_SECONDS = 120
SELF_COMPILE_MAX_RSS = 1024**3
SMOKE = (
    "spawn_closure", "err_spawn_closure_missing_args", "err_spawn_closure_capture",
    "fn_params", "fizzbuzz", "logical_short_circuit", "char_literal",
    "nullable_compare", "nullable_compound", "nullable_null", "nullable_return", "nullable_some",
    "slice_nullable_elem", "sum_type_return", "sum_type_switch", "switch_payload_bindings",
    "anon_struct_decl", "multi_return", "variant_nested_records",
    "struct_method_value", "struct_method_mut", "struct_method_readonly",
    "slice_elem_address", "slice_elem_stale_receiver", "slice_range_readonly_method",
    "struct_nested_method_mut", "aggregate_ownership", "aggregate_ownership_readonly",
    "err_method_readonly_member", "err_method_readonly_nested", "err_method_invalid_receiver",
    "import_stdlib_conversions", "import_stdlib_sort", "maps_and_slices", "crypto_rand", "stdlib_path",
    "for_string_bytes", "for_string_codepoints", "map_missing_key", "error_union_err", "try_context",
    "any_optional", "error_set", "switch_scalar", "err_null_comparison", "err_unused_default",
    "err_switch_nonliteral", "err_switch_duplicate_scalar",
    "string_index_effects", "map_element_reference",
    "stdlib_url_mime", "optional_unwrap", "optional_unwrap_null", "explicit_result",
    "stdlib_regex",
)


def invoke(argv, cwd, check=True, timeout=120):
    result = subprocess.run(argv, cwd=cwd, capture_output=True, timeout=timeout)
    if check and result.returncode:
        raise AssertionError(f"{argv}: {result.returncode}\n{result.stderr.decode(errors='replace')}")
    return result


def measured_build(argv, cwd, timeout, check):
    # wait4 returns this build's high-water mark, including its native compiler
    # children. File-backed output keeps pipes from blocking the build as we wait.
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        with subprocess.Popen(argv, cwd=cwd, stdout=stdout, stderr=stderr, start_new_session=True) as child:
            deadline = time.monotonic() + timeout
            while True:
                pid, status, usage = os.wait4(child.pid, os.WNOHANG)
                if pid:
                    child.returncode = os.waitstatus_to_exitcode(status)
                    break
                if time.monotonic() >= deadline:
                    os.killpg(child.pid, signal.SIGKILL)
                    raise subprocess.TimeoutExpired(argv, timeout)
                time.sleep(0.02)
            stdout.seek(0)
            stderr.seek(0)
            result = subprocess.CompletedProcess(argv, child.returncode, stdout.read(), stderr.read())
    if check and result.returncode:
        raise AssertionError(f"{argv}: {result.returncode}\n{result.stderr.decode(errors='replace')}")
    # Darwin reports bytes. Linux reports KiB.
    peak = usage.ru_maxrss if sys.platform == "darwin" else usage.ru_maxrss * 1024
    return result, peak


def build(compiler, prefix, source, binary, c_path=None, check=True, profile=None, flags=()):
    cmd = [compiler, "build", *flags, "--runtime-prefix", prefix, "-o", binary]
    if c_path:
        cmd += ["--emit-c", c_path]
    cmd.append(source)
    started = time.monotonic()
    peak = None
    timeout = SELF_COMPILE_SECONDS if profile else 120
    if profile and (sys.platform == "darwin" or sys.platform.startswith("linux")):
        result, peak = measured_build(cmd, binary.parent, timeout, check)
    else:
        result = invoke(cmd, binary.parent, check, timeout=timeout)
    if profile:
        rss = f"{peak / (1024 * 1024):.1f} MiB" if peak is not None else "unavailable"
        elapsed = time.monotonic() - started
        print(f"{profile}: {elapsed:.2f}s, peak RSS {rss}", flush=True)
        if elapsed > SELF_COMPILE_SECONDS:
            raise AssertionError(f"{profile} exceeded {SELF_COMPILE_SECONDS}s")
        if peak is not None and peak > SELF_COMPILE_MAX_RSS:
            raise AssertionError(f"{profile} exceeded the 1 GiB peak RSS budget ({rss})")
    return result


def observation(result):
    return result.returncode, result.stdout, result.stderr


def expected_output(source, lines):
    stdout = b"".join(line.removeprefix(b"// expect:").removeprefix(b" ") + b"\n"
                      for line in lines if line.startswith(b"// expect:"))
    stderr = b"".join(line.removeprefix(b"// expect-stderr:").lstrip() + b"\n"
                      for line in lines if line.startswith(b"// expect-stderr:"))
    exit_code = next((int(line.split(b":")[1]) for line in lines
                      if line.startswith(b"// expect-exit:")), 0)
    expected_signal = next((line.partition(b":")[2].strip().decode() for line in lines
                            if line.startswith(b"// expect-signal:")), None)
    status = -signal.Signals["SIG" + expected_signal] if expected_signal else exit_code
    if expected_signal and exit_code != 128 - status:
        raise AssertionError(f"{source.name}: inconsistent signal and exit code in fixture")
    return status, stdout, stderr


def differential(stage0, compiler, source, temp, prefix, flags=()):
    code, binary = temp / "probe.c", temp / "actual"
    lines = [line.strip() for line in source.read_bytes().splitlines()]
    errors = [line.partition(b":")[2].strip() for line in lines
              if line == b"// compile-error" or line.startswith(b"// compile-error:")]
    # A feature the explicit C export does not implement must be rejected
    # there with its diagnostic while the native build still runs.
    c_export = [line.partition(b":")[2].strip() for line in lines if line.startswith(b"// c-export-error:")]
    if c_export:
        exported = invoke([compiler, "build", "--runtime-prefix", prefix, "--emit-c-only", code, source],
                          temp, check=False)
        if exported.returncode != 1 or not all(reason in exported.stderr for reason in c_export) or code.exists():
            raise AssertionError(f"{source.name}: expected C export rejection {c_export}, got {observation(exported)}")
        result = build(compiler, prefix, source, binary, check=False, flags=flags)
        if not result.returncode:
            code.write_bytes(b"")
        # The comparison driver compiles through C and rejects the program
        # the same way; the checker below still decides whether it is valid.
        c_rejected = (result.returncode == 1 and not binary.exists()
                      and all(reason in result.stderr for reason in c_export))
    else:
        c_rejected = False
        result = build(compiler, prefix, source, binary, code, check=False, flags=flags)
    checked = invoke([compiler, "check", "--no-color", "--runtime-prefix", prefix, source],
                     temp, check=False)
    if (checked.returncode != int(bool(errors)) or checked.stdout
            or errors and (source.name.encode() not in checked.stderr
                           or not all(reason in checked.stderr for reason in errors))):
        raise AssertionError(f"{source.name}: check expected {errors}, got {observation(checked)}")
    if c_rejected:
        return "rejected by C export"
    if errors:
        if (result.returncode != 1 or source.name.encode() not in result.stderr
                or not all(reason in result.stderr for reason in errors)
                or binary.exists() or code.exists()):
            raise AssertionError(f"{source.name}: expected rejection {errors}, got {observation(result)}")
    else:
        if result.returncode or not binary.is_file() or not code.is_file():
            raise AssertionError(f"{source.name}: build failed {observation(result)}")
        actual = observation(invoke([binary], ROOT, check=False))
        expected = expected_output(source, lines)
        if actual != expected:
            raise AssertionError(f"{source.name}: expected {expected}, got {actual}")

    if stage0 and not c_export:
        ref_bin, ref_c = temp / "historical", temp / "historical.c"
        historical = invoke([stage0, "build", "--emit-c", ref_c, "-o", ref_bin, source], temp, check=False)
        if errors:
            if (historical.returncode != 1 or not all(reason in historical.stderr for reason in errors)
                    or ref_c.exists() or ref_bin.exists()):
                raise AssertionError(f"{source.name}: historical rejection {observation(historical)}")
        elif historical.returncode or observation(invoke([ref_bin], ROOT, check=False)) != actual:
            raise AssertionError(f"{source.name}: historical execution differs")
    return "rejected invalid" if errors else "matched execution"


def diagnostics(stage1, temp, prefix):
    for body, diagnostic in [
        ("x := missing", "unknown local"),
        ("let x = 1\nx = 2", "immutable local"),
        ("if 42 {}", "expected bool"),
        ("var x = alloc(chan[void])", "invalid channel element"),
        ("fmt.println(1)", "missing import"),
        ("var x = Pair{number: 0}", "missing struct field"),
        ("var x Pair? = .some(3)", "expected Pair"),
        ("var x int? = null\nswitch x { .null :: {} }", "non-exhaustive"),
        ("var x int? = null\nswitch x { .null(v) :: {}, .some :: {} }", "payload binding"),
        ("var x (int, string) = (3, 4)", "expected string"),
        ("var x = (3, 4)\nvar y = x[2]", "tuple index out of range"),
    ]:
        source = temp / "invalid.run"
        source.write_text("package main\ntype Pair struct { number int, text string }\n"
                          "pub fun main() {\n" + body + "\n}\n", encoding="utf-8")
        path = temp / "invalid.c"
        result = build(stage1, prefix, source, temp / "invalid-bin", path, check=False)
        if result.returncode != 1 or (temp / "invalid-bin").exists() or path.exists() or diagnostic.encode() not in result.stderr:
            raise AssertionError(f"{body!r}: {observation(result)}")
        if b"invalid.run" not in result.stderr or b"byte" not in result.stderr:
            raise AssertionError(f"missing source location: {result.stderr!r}")


def loop_safe_points(compiler, temp, prefix):
    source = temp / "safe_points.run"
    source.write_text("""package main
use "fmt"
pub fun main() {
    i := 0
    for {
        i = i + 1
        if i == 1 { continue }
        break
    }
    sum := 0
    for i < 4 {
        i = i + 1
        if i == 3 { continue }
        sum = sum + i
    }
    for n in 0..4 {
        if n == 2 { continue }
        sum = sum + n
    }
    var items []int
    items = append(items, 5)
    items = append(items, 6)
    for item in items {
        if item == 5 { continue }
        sum = sum + item
    }
    for index, c in "ab" {
        if index == 0 { continue }
        sum = sum + c
    }
    fmt.println(sum)
}
""", encoding="utf-8")
    binary, c_path = temp / "loops", temp / "loops.c"
    build(compiler, prefix, source, binary, c_path)
    code = c_path.read_text()
    entries = re.findall(r"\bfor\s*\([^\n]*\)\s*\{\s*run_(?:preemption_check|loop_poll)\(\);", code)
    if len(entries) != 5:
        raise AssertionError(f"expected all five loop entries to poll, found {len(entries)}")
    if observation(invoke([binary], temp)) != (0, b"112\n", b""):
        raise AssertionError("unexpected output from loop safe-point program")


def stage1_value_cases(compiler, temp, prefix):
    # Stage 0 cannot yet lower these two programs to native executables.
    for case, expected in [("tuple", b"42 answer\n7 origin\n"), ("failable_if", b"empty\n7\n")]:
        source = ROOT / "tests/bootstrap/cases" / f"{case}.run"
        binary = temp / case
        build(compiler, prefix, source, binary)
        observed = observation(invoke([binary], temp))
        if observed != (0, expected, b""):
            raise AssertionError(f"{case}: {observed}")


def fixed_arrays(compiler, temp, prefix):
    source = temp / "fixed_arrays.run"
    source.write_text("""package main
use "fmt"
type Point struct { x int }
fun (p &Point) set(x int) { p.x = x }
fun read(points [2]Point) int { return points[0].x + points[1].x }
pub fun main() {
    var table [2][2]Point
    table[0][1].set(11)
    q := &table[0][0].x
    q.* = 9
    v := table[0]
    v[0].set(7)
    fmt.println(read(table[0]), read(v))
}
""", encoding="utf-8")
    binary = temp / "fixed_arrays"
    build(compiler, prefix, source, binary)
    if observation(invoke([binary], temp)) != (0, b"20 18\n", b""):
        raise AssertionError("fixed-array projection or value copy failed")

    source.write_text("package main\nuse \"fmt\"\npub fun main() {\n"
                      "var xs [2]int\ni := -1\nfmt.println(xs[i])\n}\n", encoding="utf-8")
    build(compiler, prefix, source, binary)
    result = invoke([binary], temp, check=False)
    if result.returncode == 0 or b"array index out of bounds" not in result.stderr:
        raise AssertionError("out-of-range fixed-array index was accepted")


def packages(stage1, temp, prefix):
    package = temp / "example"
    package.mkdir()
    caller = package / "caller.run"
    helper = package / "helper.run"
    caller.write_text('package main\nuse "fmt"\npub fun main() { fmt.println(value()) }\n')
    helper.write_text('package main\nfun value() int { return 17 }\n')
    binary = temp / "example-bin"
    build(stage1, prefix, package, binary)
    if observation(invoke([binary], temp)) != (0, b"17\n", b""):
        raise AssertionError("cross-file call failed")
    helper.write_text('package main\nfun value() int { fmt.println(42)\nreturn 17 }\n')
    artifact = temp / "rejected.c"
    result = build(stage1, prefix, package, temp / "rejected", artifact, check=False)
    if (result.returncode != 1 or b"helper.run" not in result.stderr
            or b"missing import fmt" not in result.stderr or artifact.exists() or (temp / "rejected").exists()):
        raise AssertionError(f"file import scope: {observation(result)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, help="optional independent historical compiler")
    parser.add_argument("--stage1", type=Path, default=Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run")), help="installed Run compiler")
    parser.add_argument("--runtime-prefix", type=Path, default=Path(os.environ.get("RUN_RUNTIME_PREFIX", ROOT / "zig-out")))
    parser.add_argument("--corpus", action="store_true", help="require every e2e fixture and verify package imports and ownership")
    parser.add_argument("--source-dir", type=Path, default=Path(os.environ.get("RUN_COMPILER_SOURCES", ROOT / "src/compiler")), help="Stage 1 compiler package")
    args = parser.parse_args()
    stage0 = args.stage0.resolve() if args.stage0 else None
    prefix = args.runtime_prefix.resolve()
    source_dir = args.source_dir.resolve()
    with tempfile.TemporaryDirectory() as work:
        temp = Path(work)
        stage1 = args.stage1.resolve()
        sources = [p for p in source_dir.glob("*.run") if not p.name.endswith("_test.run")]
        stage2, stage3 = temp / "runc2", temp / "runc3"
        c2, c3 = temp / "stage2.c", temp / "stage3.c"
        build(stage1, prefix, source_dir, stage2, c2, profile="Stage 1 building Stage 2")
        build(stage2, prefix, source_dir, stage3, c3, profile="Stage 2 building Stage 3")
        output = c2.read_bytes()
        if b"void run_main__main(void)" not in output:
            raise AssertionError("generated programs must enter through the shared runtime scheduler")
        if output != c3.read_bytes():
            raise AssertionError("Stage 1 and Stage 2 emitted different C for their own package")
        print(f"self-compilation: {len(sources)} unmodified files, {len(output)} identical C bytes, "
              f"SHA-256 {hashlib.sha256(output).hexdigest()}", flush=True)
        leaf = temp / "hello"
        build(stage3, prefix, CASES / "fn_params.run", leaf)
        if observation(invoke([leaf], temp)) != (0, b"7\n", b""):
            raise AssertionError("Stage 3 native build failed the function-call smoke test")
        diagnostics(stage3, temp, prefix)
        packages(stage3, temp, prefix)
        stage1_value_cases(stage3, temp, prefix)
        fixed_arrays(stage3, temp, prefix)
        loop_safe_points(stage3, temp, prefix)
        fixtures = sorted(CASES.glob("*.run")) if args.corpus else [CASES / f"{s}.run" for s in SMOKE]
        def compare(source):
            case_dir = temp / "cases" / source.stem
            case_dir.mkdir(parents=True)
            return differential(stage0, stage2, source, case_dir, prefix)

        # Each case has its own output paths and working directory.
        with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as workers:
            outcomes = list(workers.map(compare, fixtures))
        counts = Counter(outcomes)
        print(", ".join(f"{key}: {n}" for key, n in sorted(counts.items())))
        if args.corpus:
            ownership.verify(stage2, prefix, temp)
            invoke([sys.executable, ROOT / "tests/bootstrap/package_imports.py",
                    *(["--stage0", stage0] if stage0 else []), "--stage1", stage2, "--runtime-prefix", prefix],
                   ROOT, timeout=300)
            invoke([sys.executable, ROOT / "tests/bootstrap/interfaces.py",
                    "--compiler", stage2, "--runtime-prefix", prefix], ROOT, timeout=300)
            print("allocation lifetimes, interface dispatch and package imports passed")


if __name__ == "__main__":
    main()
