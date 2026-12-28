#!/usr/bin/env python3
"""Exercise direct WebAssembly output with only the Preview 1 host interface."""
import argparse
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import tempfile

from source_bootstrap import HERE, ROOT, prepare, run, sources
from source_cases import FILES, PACKETS, programs

WASI = "wasm32-wasi"
FREE = "wasm32-freestanding"
NODE = [shutil.which("node"), "--no-warnings", "--stack-size=4096"]


def execute(folder, program, *args, stdout=None, stderr=b"", code=0):
    p = subprocess.run([*NODE, HERE / "source_wasm.cjs", program, *args], env={"PATH": ""},
                       cwd=folder, capture_output=True, timeout=1800)
    if p.returncode != code or (stdout is not None and p.stdout != stdout) or p.stderr != stderr:
        raise AssertionError(f"{program} {args}: {p.returncode} {p.stdout[:512]!r} {p.stderr[:1024]!r}")
    return p.stdout


def verify(compiler, prefix, folder, bootstrap, zig):
    def build(source, name="app.wasm", target=WASI, obj=False):
        dest = folder / name
        flags = ["--runtime-prefix", prefix, "--backend=native", "--target", target]
        if obj:
            flags.append("-c")
        elif target == WASI:
            flags.extend(["--runtime-source", ROOT / "src/runtime"])
        run(folder, compiler, "build", *flags, "-o", dest, source)
        return dest

    for fixture, args in [("mathbox", ["library"]), ("freestanding.run", [])]:
        wasm = build(HERE / fixture, target=FREE)
        run(folder, *NODE, HERE / "wasm.cjs", wasm, *args, output=b"ABI OK\n")
        obj = build(HERE / fixture, "free.o", target=FREE, obj=True)
        run(folder, compiler, "link", "--runtime-prefix", prefix, "--target", FREE, "-o", wasm, obj)
        run(folder, *NODE, HERE / "wasm.cjs", wasm, *args, output=b"ABI OK\n")
    print("Freestanding library and command passed without imports", flush=True)
    for case, expected in programs(WASI):
        execute(folder, build(case), stdout=expected)
    cases = ROOT / "tests/e2e/cases"
    for name in ("time_timers", "atomic_receivers", "stdlib_regex"):
        case = cases / f"{name}.run"
        expected = b"".join(line[11:] + b"\n" for line in case.read_bytes().splitlines() if line.startswith(b"// expect: "))
        execute(folder, build(case), stdout=expected)
    execute(folder, build(HERE / "os/files.run"), stdout=FILES)
    execute(folder, build(ROOT / "tests/linker/wasi_hello.run"), "first", "last",
            stdout=b"hello first 42\n", stderr=b"stderr 3 last\n", code=23)
    print("Preview 1 channels, timers, atomics, OS, args, interfaces, slices, SIMD and regex passed", flush=True)

    runtime = folder / "runtime.o"
    run(folder, compiler, "build-runtime", "--target", WASI, "--runtime-prefix", prefix,
        "-o", runtime, ROOT / "src/runtime")
    archive = folder / "librunrt.a"
    run(folder, compiler, "build-runtime", "--target", WASI, "--runtime-prefix", prefix,
        "--archive", "-o", archive, ROOT / "src/runtime")
    events = folder / "librunxev.a"
    run(folder, compiler, "build-runtime", "--target", WASI, "--runtime-prefix", prefix,
        "--archive", "--events", "-o", events, ROOT / "src/runtime")
    if not events.read_bytes().startswith(b"!<arch>\n"):
        raise AssertionError("standalone poller archive missing")
    obj = build(HERE / "channels/packets.run", "app.o", obj=True)
    for inputs in ((obj, runtime), (obj, archive), (obj,)):
        linked = folder / "relinked.wasm"
        explicit = ("--runtime-source", "absent") if len(inputs) == 2 else ()
        run(folder, compiler, "link", "--runtime-prefix", prefix, "--target", WASI,
            *explicit, "-o", linked, *inputs)
        execute(folder, linked, stdout=PACKETS)
    print("Run linked freestanding objects, WASI objects and the source runtime", flush=True)
    if zig:
        # Independent ABI oracle only. The commands above link entirely in Run.
        linked = folder / "independent.wasm"
        subprocess.run([zig, "wasm-ld", "--allow-undefined", "-z", "stack-size=16777216",
                        obj, runtime, "-o", linked], check=True)
        execute(folder, linked, stdout=PACKETS)
        subprocess.run([zig, "wasm-ld", "--allow-undefined", "-z", "stack-size=16777216",
                        obj, archive, "-o", linked], check=True)
        execute(folder, linked, stdout=PACKETS)
        print("Independent wasm-ld accepted both objects and the runtime archive", flush=True)
    if bootstrap:
        package = folder / "package"
        sources(ROOT / "src/compiler", package, {".run"})
        work = folder / "guest"
        first = prepare(work, prefix, build(package, "compiler.wasm"), package)
        shutil.copyfile(ROOT.parent / "examples/hello/main.run", work / "hello.run")
        execute(work, first, "build", "-o", "hello.wasm", "hello.run")
        execute(work, work / "hello.wasm", stdout="Hi there! 👋\n".encode())
        execute(work, first, "build", "-o", "next.wasm", "src/compiler")
        successor = work / "next.wasm"
        if first.read_bytes() != successor.read_bytes():
            raise AssertionError("WASI compiler did not reproduce its own binary")
        print("WASI compiler SHA-256", sha256(successor.read_bytes()).hexdigest(), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", required=True, type=Path)
    parser.add_argument("--prefix", required=True, type=Path)
    parser.add_argument("--bootstrap", action="store_true")
    parser.add_argument("--zig", help="also check object interoperability using Zig's wasm-ld")
    args = parser.parse_args()
    if not NODE[0]:
        parser.error("Node is required to run the generated WebAssembly modules")
    with tempfile.TemporaryDirectory(prefix="run-wasm-") as tmp:
        verify(args.compiler.resolve(), args.prefix.resolve(), Path(tmp).resolve(), args.bootstrap, args.zig)


if __name__ == "__main__":
    main()
