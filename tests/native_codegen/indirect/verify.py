#!/usr/bin/env python3
"""Test raw function pointers, the Run linker and an independently compiled callback.

For the additional target matrix, supply --matrix and one --sdk TRIPLE=PREFIX
per Linux GNU target, built with zig build comparison-runtime -Dtarget=TRIPLE -p PREFIX.
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
TARGETS = (
    "aarch64-macos", "x86_64-macos", "aarch64-linux-gnu", "x86_64-linux-gnu",
    "aarch64-windows-gnu", "x86_64-windows-gnu", "wasm32-wasi", "wasm32-freestanding",
    "aarch64-ios", "aarch64-ios-simulator", "x86_64-ios-simulator",
    "aarch64-linux-android", "arm-linux-androideabi", "x86-linux-android", "x86_64-linux-android",
)


def invoke(*args, status=0, env=None):
    if env is None:
        env = dict(os.environ, PATH="")
        env.pop("RUN_RUNTIME_PREFIX", None)
    result = subprocess.run(args, capture_output=True, timeout=120, env=env)
    if result.returncode != status or result.stdout or (status != 1 and result.stderr):
        raise AssertionError((args, result.returncode, result.stdout, result.stderr))
    return result.stderr


def compare_backends(run, zig, work, suffix):
    # Exercise source lowering as well as the independent word-IR fixtures.
    env = dict(os.environ, PATH=str(zig.parent) + os.pathsep + os.environ["PATH"])
    env.pop("RUN_RUNTIME_PREFIX", None)
    for native in (False, True):
        exe = work / (("native" if native else "reference") + suffix)
        flags = ["--backend=native"] if native else []
        build = subprocess.run([run, "build", *flags, "-o", exe, HERE / "callbacks.run"],
                               capture_output=True, env=dict(env, PATH="") if native else env, timeout=120)
        if build.returncode:
            raise AssertionError((build.args, build.returncode, build.stdout, build.stderr))
        result = subprocess.run([exe], env=dict(env, PATH=""), capture_output=True, timeout=30)
        expected = b"42 42 42\n42\n47244640652\n"
        if os.name == "nt":
            expected = expected.replace(b"\n", b"\r\n")
        if (result.returncode, result.stdout, result.stderr) != (0, expected, b""):
            raise AssertionError((exe, result.returncode, result.stdout, result.stderr))


def rejected(tools, work):
    source = work / "bad.ir"
    obj = work / "bad.o"
    for instructions, reason in (
        ("addr 1 missing", b"UndefinedFunctionAddress"),
        ("indirect 1 1 1", b"UninitializedSlot"),
        ("addr 1 main\nindirect 1 0", b"InvalidCallSignature"),
        ("addr 1 main\nindirect 1 1 1 0", b"InvalidCallSignature"),
    ):
        source.write_text("run-native 1\nfn main 1 0 1 2\nimm 0 42\n" + instructions + "\nret 1 0\nend\n")
        for previous in (None, b"keep this object"):
            if previous:
                obj.write_bytes(previous)
            err = invoke(tools, "run", "native-object", "native", source, obj, status=1)
            if reason not in err or (obj.read_bytes() if obj.exists() else None) != previous:
                raise AssertionError((instructions, err))
            obj.unlink(missing_ok=True)


def matrix(run, tools, zig, work, sdks):
    node = shutil.which("node")
    if not node:
        raise RuntimeError("--matrix requires Node for Wasm execution")
    for target in TARGETS:
        obj = work / (target + ".o")
        output = work / (target + ".out")
        invoke(tools, "run", "native-object", target, HERE / "scalar.ir", obj)
        if target.endswith("-linux-gnu"):
            if target not in sdks:
                raise RuntimeError(f"--matrix requires --sdk {target}=PREFIX")
            invoke(run, "link", "--target", target, "--runtime-prefix", sdks[target], "-o", output, obj)
        elif "-ios" in target or "-android" in target:
            invoke(run, "link", "--target", target, "--shared", "-o", output, obj)
        elif target.startswith("wasm32"):
            invoke(run, "link", "--target", target, "-o", output, obj)
            independent = work / (target + "-lld.wasm")
            invoke(zig, "wasm-ld", "--no-entry", "--export=main", "-o", independent, obj, env=os.environ)
            invoke(node, "-e", """
const assert = require('node:assert/strict');
for (const p of process.argv.slice(1)) {
    const m = new WebAssembly.Module(require('node:fs').readFileSync(p));
    assert.deepEqual(WebAssembly.Module.imports(m), []);
    assert.equal(new WebAssembly.Instance(m).exports.main(), 42n);
}
""", output, independent)
        else:
            # No imports in this fixture. Link an ordinary main without a target runtime.
            invoke(tools, "run", "link-objects", target, output, "", obj)
        if not output.stat().st_size:
            raise AssertionError(target)
        print(f"Linked {target}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--zig", type=Path, default=shutil.which("zig"), required=not shutil.which("zig"))
    parser.add_argument("--matrix", action="store_true")
    parser.add_argument("--sdk", action="append", default=[])
    opts = parser.parse_args()
    suffix = ".exe" if os.name == "nt" else ""
    run = opts.prefix.resolve() / "bin" / ("run" + suffix)
    tools = run.parent / ("run-tools" + suffix)
    zig = opts.zig.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        compare_backends(run, zig, work, suffix)
        rejected(tools, work)
        scalar = work / "scalar.o"
        abi = work / "abi.o"
        consumer = work / "consumer.o"
        exe = work / ("scalar" + suffix)
        invoke(tools, "run", "native-object", "native", HERE / "scalar.ir", scalar)
        invoke(run, "link", "-o", exe, scalar)
        invoke(exe, status=42)
        invoke(tools, "run", "native-object", "native", HERE / "abi.ir", abi)
        invoke(zig, "cc", "-O2", "-c", HERE / "consumer.c", "-o", consumer, env=os.environ)
        for linker in ("run", "zig"):
            exe = work / (linker + "-abi" + suffix)
            if linker == "run":
                invoke(run, "link", "-o", exe, consumer, abi)
            else:
                invoke(zig, "cc", consumer, abi, "-o", exe, env=os.environ)
            invoke(exe)
        print("Native function pointers, stack arguments, void callbacks and malformed IR passed")
        if opts.matrix:
            matrix(run, tools, zig, work, dict(value.split("=", 1) for value in opts.sdk))


if __name__ == "__main__":
    main()
