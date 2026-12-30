#!/usr/bin/env python3
"""Exercise global initialization, lifetime and shared storage through the installed CLI."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
E2E = ROOT / "tests/e2e"
PROGRAMS = {
    HERE / "app": (
        b"shared\nmain\n42 40 41 41 10\n0 0 false 255 0\n"
        b"21 new value true 1 2 21 22\n11 42 41\n"
    ),
    HERE / "managed.run": b"first second\nx y second\n15 0 13 99\n",
    HERE / "callbacks.run": b"initialize\n42 38 42\n",
    E2E / "cases/global_callback_order.run": b"initialized\n40 41\n",
    HERE / "refs.run": b"20 42 42 42\n",
    HERE / "dispatch.run": b"seed\n42 43\n",
    E2E / "packages/variant_globals": b"model\n42\n",
}
CYCLES = (
    "let a = b\nlet b = a",
    "let a = recurse()\nfun recurse() int { return intermediary() }\nfun intermediary() int { return a }",
    "let cycle = apply()\nlet action = read\nfun apply() int { return action() }\nfun read() int { return cycle }",
    "let cycle = invoke()\nlet invoke = fun() int { return cycle }",
)


def verify(work, prefix, zig):
    compiler = prefix / "bin/run"
    native_env = dict(os.environ, PATH="", RUN_RUNTIME_PREFIX=str(prefix))
    tool_env = dict(native_env, PATH=str(zig.parent) + os.pathsep + os.environ.get("PATH", ""))

    def run(command, *, tools=False, failure=None):
        p = subprocess.run(command, cwd=work, env=tool_env if tools else native_env,
                           capture_output=True, timeout=90)
        if failure is None:
            valid = p.returncode == 0
        else:
            valid = p.returncode == 1 and failure in p.stderr
        if not valid:
            raise AssertionError(f"{command} exited {p.returncode}: {p.stdout!r} {p.stderr!r}")
        return p

    def build(src, out, native, *flags, failure=None):
        backend = ["--backend=native"] if native else []
        run([compiler, "build", *backend, "--runtime-prefix", prefix, *flags, "-o", out, src],
            tools=not native, failure=failure)
        if failure is None and (not out.is_file() or not out.stat().st_size):
            raise AssertionError(f"missing artifact {out}")

    def observe(exe, expected):
        p = run([exe])
        if (p.stdout, p.stderr) != (expected, b""):
            raise AssertionError(f"{exe}: expected {expected!r}, got {p.stdout!r} {p.stderr!r}")

    def consumer(name, objects, exe):
        caller = work / f"{name}.o"
        run([zig, "cc", "-O1", "-I", prefix / "include/run", "-c", HERE / f"{name}.c",
             "-o", caller], tools=True)
        run([zig, "cc", "-fsanitize=undefined", caller, *objects, prefix / "lib/librunrt.a",
             prefix / "lib/librunxev.a", "-lpthread", "-o", exe], tools=True)

    for native in (False, True):
        label = "native" if native else "C"
        for src, expected in PROGRAMS.items():
            exe = work / f"{label}-{src.stem}"
            build(src, exe, native)
            observe(exe, expected)
            if native:
                build(src, exe, native, "--no-dce")
                observe(exe, expected)
            print(f"{label}: {src.name} passed", flush=True)

        objects = []
        for name in ("library", "other"):
            obj = work / f"{label}-{name}.o"
            build(HERE / name, obj, native, "-c")
            objects.append(obj)
        exe = work / f"{label}-caller"
        consumer("caller", objects, exe)
        observe(exe, b"once shared isolated\n")
        print(f"{label}: concurrent entry, cross-thread mutation and module isolation passed", flush=True)

    exe = work / "lifetime"
    consumer("lifetime", [], exe)
    observe(exe, b"balanced retained\n")
    print("native: balanced repeated teardown and live-task guard passed", flush=True)

    # fmt imports io, whose empty discard value must not turn an otherwise
    # stateless object into a library with permanent module storage.
    stateless = work / "stateless.run"
    stateless.write_text('package lib\nuse "fmt"\npub fun write() { fmt.println(42) }\n')
    obj = work / "stateless.o"
    build(stateless, obj, True, "-c")
    if b"run_native_globals_begin" in obj.read_bytes():
        raise AssertionError("unused empty record retained module storage")
    module = work / "storage"
    module.mkdir()
    (module / "storage.run").write_text("""package storage
use "fmt"
pub Token struct {}
pub var token = Token{}
var effect = initialize()
fun initialize() Token {
    fmt.println("initialize")
    return Token{}
}
pub fun (t @Token) value() int { return 42 }
""")
    user = work / "user.run"
    user.write_text('package main\nuse "storage"\nuse "fmt"\npub fun main() { fmt.println(storage.token.value()) }\n')
    build(user, exe, True)
    observe(exe, b"initialize\n42\n")

    source = work / "bad.run"
    rejected = work / "bad.o"
    cycle = b"global initialization cycle"
    for body in CYCLES:
        source.write_text("package main\n" + body + "\npub fun main() {}\n")
        for native in (False, True):
            build(source, rejected, native, "-c", failure=cycle)
            if rejected.exists():
                raise AssertionError("failed cycle check left an object")
    build(E2E / "packages/method_global_cycle", rejected, True, "-c", failure=cycle)
    if rejected.exists():
        raise AssertionError("failed method cycle check left an object")
    source.write_text("package main\nlet fixed = 3\npub fun main() { fixed = 5 }\n")
    rejected.write_bytes(b"existing object")
    build(source, rejected, True, "-c", failure=b"immutable")
    if rejected.read_bytes() != b"existing object":
        raise AssertionError("failed build modified previous output")
    print("native: initializer cycles and immutable global rejected without output changes", flush=True)

    wasm = work / "globals.wasm"
    target = ["--target", "wasm32-freestanding"]
    build(HERE / "constants.run", wasm, True, *target)
    node = shutil.which("node")
    if node:
        run([node, "-e", """
            const m = new WebAssembly.Module(require('fs').readFileSync(process.argv[1]));
            const a = new WebAssembly.Instance(m).exports;
            if (WebAssembly.Module.imports(m).length || a.run_main__result(1n) !== 42n) process.exit(1)
        """, wasm])
    build(HERE / "library", work / "bad.wasm", True, *target, failure=b"require a runtime")
    if (work / "bad.wasm").exists():
        raise AssertionError("freestanding build produced a module for unsupported globals")
    print("freestanding: scalar constants " + ("executed" if node else "linked") +
          ", mutable globals diagnosed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--zig", type=Path, default=shutil.which("zig"))
    opts = parser.parse_args()
    if not opts.zig:
        parser.error("provide --zig for the reference backend and independent ABI consumers")
    cache = ROOT / ".zig-cache"
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache, prefix="globals-") as directory:
        verify(Path(directory), opts.prefix.resolve(), opts.zig.resolve())


if __name__ == "__main__":
    main()
