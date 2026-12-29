"""Check optional SIMD128 code generation and execution on WASI."""

import argparse
import difflib
from io import BytesIO
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import simd_codegen
import simd_coverage
import simd_partial


ROOT = Path(__file__).resolve().parents[2]
HOST = ROOT / "tests/native_codegen/source_wasm.cjs"
WASI = "wasm32-wasi"


def uleb(stream):
    value = shift = 0
    while True:
        b = stream.read(1)[0]
        value |= (b & 127) << shift
        if b < 128:
            return value
        shift += 7


def check_code(module, packed):
    # Inspect function bodies only. Data and LEB128 operands can contain 0xfd.
    wasm = BytesIO(module.read_bytes())
    if wasm.read(8) != b"\0asm\1\0\0\0":
        raise AssertionError(f"{module}: invalid Wasm header")
    while section := wasm.read(1):
        payload = BytesIO(wasm.read(uleb(wasm)))
        if section == b"\x0a":
            break
    else:
        raise AssertionError(f"{module}: missing code section")

    # Each binary operation and select writes its result with local.set (0x21).
    required = {"i8x16.add": "fd6e21", "i16x8.mul": "fd950121", "i32x4.mul": "fdb50121",
                "f32x4.div": "fde70121", "f64x2.div": "fdf30121", "i8x16.lt_s": "fd2521",
                "v128.bitselect": "fd5221"}
    for _ in range(uleb(payload)):
        body = BytesIO(payload.read(uleb(payload)))
        groups = [(uleb(body), body.read(1)) for _ in range(uleb(body))]
        if not any(ty == b"\x7b" for _, ty in groups):
            continue
        if not packed:
            raise AssertionError(f"{module}: unexpected v128 local")
        code = body.read()
        required = {name: op for name, op in required.items() if bytes.fromhex(op) not in code}
    if packed and required:
        raise AssertionError(f"{module}: missing {', '.join(required)}")


def verify(compiler, prefix, work):
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node.js is required to execute WASI tests")
    env = dict(os.environ, PATH="")
    build = [compiler, "build", "--runtime-prefix", prefix]
    source, expected = simd_coverage.program()
    main = "pub fun main() {"
    (work / "app.run").write_text(source.replace(main, main + "\n    fmt.println(simd.width())", 1))
    (work / "partial.run").write_text(simd_partial.program())
    (work / "arithmetic.run").write_text(simd_codegen.APP)

    def compile_wasi(name, flags):
        module = work / f"{name}.wasm"
        subprocess.run([*build, "--target", WASI, *flags, "-o", module, f"{name}.run"],
                       cwd=work, env=env, check=True, timeout=120)
        return module

    def execute(module, output, mode="", diagnostic=""):
        proc = subprocess.run([node, "--no-warnings", "--stack-size=4096", HOST, module, *([mode] if mode else [])],
                              cwd=work, env=env, capture_output=True, text=True, timeout=60)
        if (proc.returncode, proc.stdout, proc.stderr) != (134 if diagnostic else 0, output, diagnostic):
            diff = difflib.unified_diff(output.splitlines(), proc.stdout.splitlines(), lineterm="")
            raise AssertionError(f"{module} {mode} exit {proc.returncode} {proc.stderr}\n" + "\n".join(diff))

    for flags, error in (([], "requires a hosted"), (["--target", "wasm32-freestanding"], "requires a hosted"),
                         (["--target", WASI, "--scalar-simd"], "mutually exclusive")):
        proc = subprocess.run([*build, "--wasm-simd", *flags, "app.run"], cwd=work, env=env,
                              capture_output=True, text=True, timeout=30)
        if proc.returncode != 1 or error not in proc.stderr:
            raise AssertionError(f"--wasm-simd {flags}: exit {proc.returncode} {proc.stderr}")

    for flags, width in (([], 0), (["--scalar-simd"], 0), (["--wasm-simd"], 128)):
        app = compile_wasi("app", flags)
        check_code(app, width == 128)
        execute(app, f"{width}\n{expected}")
        if flags:
            execute(compile_wasi("arithmetic", flags), "", "divide", "run: division by zero\n")
            partial = compile_wasi("partial", flags)
            for mode, diagnostic in simd_partial.CASES:
                execute(partial, "", mode, diagnostic)
        print(f"PASS WASI {flags[0] if flags else 'default'} SIMD width {width}, opcodes and execution")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT / "zig-out/bin/run")
    parser.add_argument("--runtime-prefix", type=Path)
    args = parser.parse_args()
    compiler = args.compiler.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        verify(compiler, (args.runtime_prefix or compiler.parent.parent).resolve(), Path(tmp))
