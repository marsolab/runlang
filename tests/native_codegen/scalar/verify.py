#!/usr/bin/env python3
"""Check scalar execution, rejection, object ABI, and host/cross target predicates."""
import argparse
from itertools import product
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
EXPECTED = {
    "byte_return": "2\n",
    "byte_assign": "1\n",
    "byte_format": "320 320 320\n",
    "aliases": "18446744073709551615 42 2\n",
    "conversions": "1 1 -1 0 -9223372036854775808\n",
    "widths": (
        "-128 -1 -1 4294967295 18446744073709551615 18446744073709551615 9223372036854775807\n"
        "-128 1 256 -129 4294967296\n755 955 -1 2 500\ntrue false true true\n"
        "true true true false\n6148914691236517205 5 0 1\n42\n18446744073709551615 -1 ffffffff\n"
    ),
}


def run(args, env, *, success=True):
    result = subprocess.run(args, env=env, capture_output=True, timeout=120)
    if (result.returncode == 0) != success:
        raise AssertionError(f"{args}: {result.returncode}\n{result.stderr.decode(errors='replace')}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--zig", type=Path, default=shutil.which("zig"), required=not shutil.which("zig"))
    parser.add_argument("--wasm", action="store_true", help="also execute cross-target Wasm via Node")
    opts = parser.parse_args()
    prefix = opts.prefix.resolve()
    zig = opts.zig.resolve()
    compiler = prefix / "bin" / ("run.exe" if os.name == "nt" else "run")
    env = dict(os.environ, RUN_RUNTIME_PREFIX=str(prefix), PATH=str(zig.parent) + os.pathsep + os.environ["PATH"])

    def build(source, out, native, *flags, success=True):
        args = [compiler, "build", *(["--backend=native"] if native else []), *flags, "-o", out, source]
        result = run(args, dict(env, PATH="") if native else env, success=success)
        if not success and out.exists():
            raise AssertionError(f"rejected input produced {out}")
        return result

    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        for name, expected in EXPECTED.items():
            for native in (False, True):
                exe = work / f"{name}-{int(native)}.exe"
                build(HERE / f"{name}.run", exe, native)
                observed = run([exe], env)
                if (observed.stdout, observed.stderr) != (expected.encode(), b""):
                    raise AssertionError((name, native, observed.stdout, observed.stderr))

        # Nominal construction requires the direct base type, including through
        # a package import. Primitive numeric conversions execute above.
        invalid = [
            ("type Size = int", "Size(true)", False),
            ("type Size = int\ntype Count = int", "Size(Count(1))", False),
            ("", "bool(1)", False),
            ("type Size = int", "Size(1,2)", False),
            ("", "__builtin_is_x86_64(1)", False),
        ]
        source = work / "bad.run"
        out = work / "rejected.o"
        for decl, expr, checks in invalid:
            source.write_text(f"package main\n{decl}\npub fun main() {{ {expr} }}\n")
            run([compiler, "check", source], env, success=checks)
            for native in (True, False):
                build(source, out, native, success=False)

        if os.name == "posix":
            for ty, op in product(("int", "u64"), ("/", "%")):
                source.write_text('package main\nuse "fmt"\n' + f"fun f(x {ty}, y {ty}) int {{ return x {op} y }}\n"
                                  + "pub fun main() { fmt.println(f(8,0)) }\n")
                for native in (False, True):
                    exe = work / f"zero-{int(native)}"
                    build(source, exe, native)
                    trapped = run([exe], env, success=False)
                    if trapped.returncode != -signal.SIGABRT or trapped.stdout or b"division by zero" not in trapped.stderr:
                        raise AssertionError((ty, op, native, trapped.returncode, trapped.stdout, trapped.stderr))
                    if native and trapped.stderr != b"run: division by zero\n":
                        raise AssertionError((ty, op, trapped.stderr))

        # The C ABI uses narrow parameters/results and can export them. The
        # native scalar ABI intentionally diagnoses such public signatures.
        for width in ("byte", "i8", "i16", "i32", "u32", "bool"):
            for param in (True, False):
                result = "false" if width == "bool" else "0"
                fn = f"pub fun f(x {width}) int {{ return 1 }}" if param else f"pub fun f() {width} {{ return {result} }}"
                source.write_text("package api\n" + fn + "\n")
                build(source, work / "reference.o", False, "-c")
                build(source, out, True, "-c", success=False)

        source.write_text("package api\ntype Small = i8\npub fun f(x Small) Small { return x }\n")
        build(source, work / "reference.o", False, "-c")
        build(source, out, True, "-c", success=False)

        for native in (False, True):
            obj = work / f"api-{int(native)}.o"
            exe = work / f"caller-{int(native)}.exe"
            build(HERE / "library", obj, native, "-c")
            caller = work / "caller.o"
            run([zig, "cc", "-c", HERE / "caller.c", "-o", caller], env)
            run([zig, "cc", "-fsanitize=undefined", caller, obj, prefix / "lib/librunrt.a",
                 prefix / "lib/librunxev.a", "-lpthread", "-o", exe], env)
            run([exe], env)

        if opts.wasm:
            obj = work / "cross.o"
            wasm = work / "cross.wasm"
            build(HERE / "library", obj, True, "--target", "wasm32-freestanding", "-c")
            run([zig, "build-exe", "-target", "wasm32-freestanding", "-fno-entry", "-rdynamic", "-OReleaseSmall",
                 obj, "-femit-bin=" + str(wasm)], env)
            run(["node", "-e", """
const assert = require("node:assert/strict");
const mod = new WebAssembly.Module(require("node:fs").readFileSync(process.argv[1]));
assert.deepEqual(WebAssembly.Module.imports(mod), []);
const api = new WebAssembly.Instance(mod).exports;
assert.equal(api.run_main__arch(), 8n);
assert.equal(api.run_main__identity(-1n), -1n);
assert.equal(api.run_main__bits(-(1n << 63n)), -(1n << 63n));
""", wasm], env)
    print("Scalar differential, rejection and ABI checks passed" + (" (including Wasm)" if opts.wasm else ""))


if __name__ == "__main__":
    main()
