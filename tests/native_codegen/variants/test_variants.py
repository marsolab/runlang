#!/usr/bin/env python3
"""Compare direct machine code, C and fixture observations for tagged values."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "tests/bootstrap"))
from backend import expected_output, observation

E2E = (
    "nullable_compare", "nullable_compound", "nullable_null", "nullable_return", "nullable_some",
    "optional_unwrap", "optional_unwrap_null", "slice_nullable_elem", "sum_type_return",
    "sum_type_switch", "switch_payload_bindings", "error_set", "error_union_ok", "error_union_err",
    "error_union_bare", "explicit_result", "try_context", "variant_nested_records", "multi_return",
    "crypto_rand", "stdlib_path", "import_stdlib_conversions", "any_optional", "aggregate_ownership",
)

REJECTIONS = (
    ("var x int? = 1\n switch x { .some(v) :: {} }", "non-exhaustive switch on nullable"),
    ("var x !int = 1\n switch x { .err(e) :: {} }", "non-exhaustive switch on error union"),
    ("var x int? = null\n switch x { .null(v) :: {}\n .some :: {} }", "invalid payload binding"),
    ("var x int? = 1\n switch x { .some :: {}\n .some :: {} }", "duplicate variant"),
    ("var x !int = .err(4)", "invalid error payload"),
    ("var x !int = .ok", "requires data"),
    ("var x int? = 1\n try x", "'try' requires an error union operand"),
    ("var x !int = 1\n try x", "'try' requires enclosing function to return an error union"),
    ("__builtin_unwrap(3)", "invalid argument to __builtin_unwrap"),
    ("v := (42, 7)\n v[2]", "tuple index out of range"),
)


def fixtures():
    for name in E2E:
        source = ROOT / "tests/e2e/cases" / (name + ".run")
        yield source, expected_output(source, source.read_bytes().splitlines())
    for name, output in (("failable_if", b"empty\n7\n"), ("tuple", b"42 answer\n7 origin\n")):
        yield ROOT / "tests/bootstrap/cases" / (name + ".run"), (0, output, b"")
    for source in sorted(HERE.glob("*.run")):
        yield source, expected_output(source, source.read_bytes().splitlines())
    source = HERE / "cross_package"
    yield source, expected_output(source, (source / "main.run").read_bytes().splitlines())


def invoke(args, cwd, env):
    return subprocess.run(args, env=env, cwd=cwd, capture_output=True, timeout=60)


def verify_error_interface(prefix, compiler, work, native_env, c_env):
    source = HERE / "interfaces/main.run"
    expected = expected_output(source, source.read_bytes().splitlines())
    # C requires an explicit .message() call where the native backend accepts
    # the Error interface. Both versions dispatch to the same user method.
    reference = work / "explicit_message.run"
    reference.write_text(source.read_text()
                         .replace("!int { return value }", "!int { return .err(value.message()) }")
                         .replace("!int { return .err(value) }", "!int { return .err(value.message()) }"))
    for path, env, flags in ((reference, c_env, []), (source, native_env, ["--backend=native"])):
        binary = work / path.stem
        build = invoke([compiler, "build", *flags, "--runtime-prefix", prefix, "-o", binary, path], work, env)
        if build.returncode:
            raise AssertionError(f"{path}: {observation(build)!r}")
        actual = observation(invoke([binary], work, native_env))
        if actual != expected:
            raise AssertionError(f"{path}: expected {expected!r}, got {actual!r}")
    print("PASS errors.Error dispatch (native implicit, C explicit message)")


def verify_cleanup(prefix, compiler, zig, work, native_env, c_env):
    # A scalar C caller observes Run allocations after the generated frame closes.
    caller = work / "caller.o"
    built = invoke([zig, "cc", "-I", prefix / "include/run", "-c", HERE / "managed/caller.c",
                    "-o", caller], work, c_env)
    if built.returncode:
        raise AssertionError(observation(built))
    for flags, env, mode in (([], c_env, "C"), (["--backend=native"], native_env, "native")):
        obj = work / f"probe-{mode}.o"
        app = work / f"probe-{mode}"
        built = invoke([compiler, "build", *flags, "--runtime-prefix", prefix, "-c",
                        "-o", obj, HERE / "managed"], work, env)
        if built.returncode:
            raise AssertionError(f"{mode} object: {observation(built)!r}")
        linked = invoke([zig, "cc", "-fsanitize=undefined", caller, obj, prefix / "lib/librunrt.a",
                         prefix / "lib/librunxev.a", "-lpthread", *(["-lunwind"] if sys.platform.startswith("linux") else []), "-o", app], work, c_env)
        if linked.returncode:
            raise AssertionError(f"{mode} caller: {observation(linked)!r}")
        result = invoke([app], work, native_env)
        if observation(result) != (0, b"", b""):
            raise AssertionError(f"{mode} cleanup: {observation(result)!r}")
    print("PASS tagged return allocation probe (native and C)")


def verify(prefix, zig, work):
    compiler = prefix / "bin/run"
    native_env = dict(os.environ, PATH="", RUN_RUNTIME_PREFIX=str(prefix))
    c_env = dict(native_env, PATH=str(zig.parent) + os.pathsep + os.environ.get("PATH", ""))
    for source, expected in fixtures():
        for flags, env, mode in (([], c_env, "C"), (["--backend=native"], native_env, "native")):
            binary = work / f"{source.stem}-{mode}"
            build = invoke([compiler, "build", *flags, "--runtime-prefix", prefix,
                            "-o", binary, source], work, env)
            if build.returncode:
                raise AssertionError(f"{source.name} {mode} build failed: {observation(build)!r}")
            actual = observation(invoke([binary], work, native_env))
            if actual != expected:
                raise AssertionError(f"{source.name} {mode}: expected {expected!r}, got {actual!r}")
        print(f"PASS {source.name} (native and C)", flush=True)

    for body, reason in REJECTIONS:
        source = work / "invalid.run"
        source.write_text("package main\npub fun main() {\n " + body + "\n}\n")
        target = work / "invalid.o"
        build = invoke([compiler, "build", "--backend=native", "--runtime-prefix", prefix,
                        "-c", "-o", target, source], work, native_env)
        if build.returncode != 1 or reason.encode() not in build.stderr or target.exists():
            raise AssertionError(f"{body}: expected {reason}, got {observation(build)!r}")
    print(f"PASS {len(REJECTIONS)} native rejections without object emission", flush=True)
    verify_error_interface(prefix, compiler, work, native_env, c_env)
    verify_cleanup(prefix, compiler, zig, work, native_env, c_env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--zig", type=Path, default=shutil.which("zig"))
    args = parser.parse_args()
    if not args.zig:
        parser.error("supply --zig for the C reference compiler")
    (ROOT / ".zig-cache").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / ".zig-cache") as work:
        verify(args.prefix.resolve(), args.zig.resolve(), Path(work))


if __name__ == "__main__":
    main()
