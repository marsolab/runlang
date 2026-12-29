#!/usr/bin/env python3
"""Run the native map and iteration regressions against an installed Run SDK."""
import argparse
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "tests/bootstrap"))
from backend import expected_output, observation
from ownership import PROBE


# Keep the source-package cases here too. They exercise map iteration, callback
# dispatch, nested slices and lifetime transfers inside the installed packages.
E2E = (
    "map_basic", "map_get", "map_iterate", "map_missing_key", "map_element_reference",
    "for_collection_bindings", "maps_and_slices", "import_stdlib_conversions",
    "stdlib_url_mime", "stdlib_regex",
)

REJECTIONS = (
    ('var m = alloc(map[string]int)\nm[7] = 42', "expected 'string', got 'int'"),
    ('var m = alloc(map[int]int)\nm[1] = "x"', "type mismatch in assignment"),
    ('var m = alloc(map[int]int)\nhasKey(m, false)', "expected 'int', got 'bool'"),
    ('var m = alloc(map[int]int)\ndelete(m, "k")', "expected 'int', got 'string'"),
    ("var m = alloc(map[int]int)\nvar ref = &m[1]", "requires addressable storage"),
    ("var m = alloc(map[int]int)\nfor k in m { k = 1 }", "immutable variable 'k'"),
    ("var m = alloc(map[int]int)\nfor k,v in m { v = 1 }", "immutable variable 'v'"),
    ("var m map[int]int", "map local requires an initializer"),
    ('var m = alloc(map[int]int, "x")', "allocation capacity must be an integer"),
    ("var m = alloc(map[int]int)\nvar r = @m\nr[1] = 8", "cannot assign through read-only"),
)


def verify(prefix, zig, work):
    compiler = prefix / "bin/run"
    native_env = dict(os.environ, RUN_RUNTIME_PREFIX=str(prefix), PATH="")
    tools = dict(native_env, PATH=str(zig.parent) + os.pathsep + os.environ.get("PATH", ""))

    def invoke(args, env, *, check=True):
        result = subprocess.run(args, cwd=work, env=env, capture_output=True, timeout=90)
        if check and result.returncode:
            raise AssertionError(f"{args}: {observation(result)!r}")
        return result

    def build(source, dest, native, *flags):
        backend = ["--backend=native"] if native else []
        invoke([compiler, "build", *backend, "--runtime-prefix", prefix, *flags,
                "-o", dest, source], native_env if native else tools)
        if not dest.is_file() or not dest.stat().st_size:
            raise AssertionError(f"missing artifact: {dest}")

    fixtures = [ROOT / "tests/e2e/cases" / (name + ".run") for name in E2E]
    fixtures.extend(sorted(HERE.glob("*.run")))
    for source in fixtures:
        expected = expected_output(source, source.read_bytes().splitlines())
        for native in (False, True):
            app = work / (source.stem + ("-native" if native else "-c"))
            build(source, app, native)
            actual = observation(invoke([app], native_env, check=False))
            if actual != expected:
                raise AssertionError(f"{app.name}: expected {expected!r}, got {actual!r}")
        print(f"PASS {source.name} (native and C)", flush=True)

    # A recycled address is still a stale borrow. The two runtimes allocate
    # different numbers of descriptors, so compare the epochs within each run.
    for native in (False, True):
        app = work / ("recycled-native" if native else "recycled-c")
        build(HERE / "runtime/recycled.run", app, native)
        result = invoke([app], native_env, check=False)
        epochs = re.fullmatch(rb"run: generation check failed \(expected ([0-9]+), got ([0-9]+)\)\n",
                              result.stderr)
        if (result.returncode != -signal.SIGABRT or result.stdout or not epochs
                or not 0 < int(epochs[1]) < int(epochs[2])):
            raise AssertionError(f"{app.name}: expected stale generation, got {observation(result)!r}")
    print("PASS recycled map address rejects stale alias (native and C)", flush=True)

    source = HERE / "runtime/readonly.run"
    expected = expected_output(source, source.read_bytes().splitlines())
    for native in (False, True):
        app = work / ("readonly-native" if native else "readonly-c")
        build(source, app, native)
        actual = observation(invoke([app], native_env, check=False))
        if actual != expected:
            raise AssertionError(f"{app.name}: expected {expected!r}, got {actual!r}")
    print("PASS read-only view through a returned map (native and C)", flush=True)

    # Build the object and its caller separately so both linkers see the
    # caller's main before searching the runtime archive.
    caller = work / "caller.c"
    caller.write_text(PROBE)
    caller_obj = work / "caller.o"
    invoke([zig, "cc", "-I", prefix / "include/run", "-c", caller, "-o", caller_obj], tools)
    for native in (False, True):
        label = "native" if native else "c"
        obj = work / f"managed-{label}.o"
        exe = work / f"caller-{label}"
        build(HERE / "managed", obj, native, "-c")
        invoke([zig, "cc", "-fsanitize=undefined", caller_obj, obj, prefix / "lib/librunrt.a",
                prefix / "lib/librunxev.a", "-lpthread", *(["-lunwind"] if sys.platform.startswith("linux") else []), "-o", exe], tools)
        result = invoke([exe], native_env)
        if result.stdout or result.stderr:
            raise AssertionError(f"{label} managed entries: {observation(result)!r}")
    print("PASS managed map allocation and live heap checks (20 calls per backend)", flush=True)

    source = work / "readonly-delete.run"
    source.write_text("package main\npub fun main() {\n    var m = alloc(map[int]int)\n"
                      "    var r = @m\n    delete(r.*, 1)\n}\n")
    for label, options, env in (("check", ["check", "--no-color"], native_env),
                                ("build", ["build"], tools),
                                ("native", ["build", "--backend=native"], native_env)):
        obj = work / f"readonly-delete-{label}.o"
        code = obj.with_suffix(".c")
        flags = [] if label == "check" else ["-c", "-o", obj]
        if label == "build":
            flags.extend(["--emit-c", code])
        result = invoke([compiler, *options, "--runtime-prefix", prefix, *flags, source],
                        env, check=False)
        if (result.returncode != 1 or result.stdout or source.name.encode() not in result.stderr
                or b"cannot delete through read-only reference (@T)" not in result.stderr
                or obj.exists() or code.exists()):
            raise AssertionError(f"{label}: expected read-only rejection, got {observation(result)!r}")
    print("PASS read-only delete rejected by check, C and native without artifacts", flush=True)

    for i, (body, reason) in enumerate(REJECTIONS):
        source = work / f"invalid-{i}.run"
        target = source.with_suffix(".o")
        source.write_text("package main\npub fun main() {\n" + body + "\n}\n")
        result = invoke([compiler, "build", "--backend=native", "--runtime-prefix", prefix,
                         "-c", "-o", target, source], native_env, check=False)
        if (result.returncode != 1 or reason.encode() not in result.stderr
                or source.name.encode() not in result.stderr or target.exists()):
            raise AssertionError(f"{body!r}: expected {reason!r}, got {observation(result)!r}")
    print(f"PASS {len(REJECTIONS)} native rejections without object emission", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--zig", type=Path, default=shutil.which("zig"))
    args = parser.parse_args()
    if not args.zig:
        parser.error("--zig must point to the Zig compiler")
    (ROOT / ".zig-cache").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / ".zig-cache", prefix="native-maps-") as tmp:
        verify(args.prefix.resolve(), args.zig.resolve(), Path(tmp))


if __name__ == "__main__":
    main()
