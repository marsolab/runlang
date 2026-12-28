#!/usr/bin/env python3
"""Exercise the floating point instruction set through installed tools.

With the Python unicorn package installed, add --emulate /path/to/llvm-objcopy
to execute the native text of every Mach-O, COFF and ELF object on one host.
"""
import argparse
import math
import operator
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
TARGETS = (
    "aarch64-macos", "x86_64-macos", "aarch64-linux-gnu", "x86_64-linux-gnu",
    "aarch64-windows-gnu", "x86_64-windows-gnu", "wasm32-wasi", "wasm32-freestanding",
    "aarch64-ios", "aarch64-ios-simulator", "x86_64-ios-simulator",
    "aarch64-linux-android", "arm-linux-androideabi", "x86-linux-android", "x86_64-linux-android",
)
SUFFIX = ".exe" if os.name == "nt" else ""


def invoke(*args, failure=None, expected=b"", env=None):
    if env is None:
        env = dict(os.environ, PATH="")
        env.pop("RUN_RUNTIME_PREFIX", None)
    p = subprocess.run(args, env=env, capture_output=True, timeout=120)
    ok = p.returncode == (1 if failure else 0) and (expected is None or p.stdout == expected)
    if not ok or not (failure in p.stderr if failure else not p.stderr):
        raise AssertionError((args, p.returncode, p.stdout, p.stderr))


def bits(width, value):
    # A negative f32 must leave the upper half zero even on 32-bit targets.
    fmt = "<f" if width == 32 else "<d"
    return int.from_bytes(struct.pack(fmt, value), "little", signed=width == 64)


def vectors():
    """Each expected result is a whole word, including sign and unused bits."""
    for width, prefix in ((64, "f"), (32, "s")):
        def literal(n, v):
            return f"f{width}const {n} {v}"

        tiny = 2.0 ** (-149 if width == 32 else -1074)
        limit = 2.0 ** (24 if width == 32 else 53)
        for op, x, y, answer in (
            ("add", -1.5, 4.25, 2.75), ("sub", -1.5, 4.25, -5.75),
            ("mul", -1.5, 4.25, -6.375), ("div", 1.5, -4.0, -0.375),
            ("div", 1.0, 3.0, 1.0 / 3.0), ("div", 1.5, -0.0, -math.inf),
            ("mul", -0.0, 7.0, -0.0), ("div", -1.0, math.inf, -0.0),
            ("add", limit, 1.0, limit), ("add", tiny, tiny, 2 * tiny),
        ):
            yield prefix + op, [literal(0, x), literal(1, y)], bits(width, answer)
        for x, y in ((-2.5, 7.0), (1.25, -2.5), (5.5, 5.5), (-0.0, 0.0),
                     (-math.inf, math.inf), (math.nan, 2.5), (3.5, math.nan), (math.nan, math.nan)):
            for op in ("eq", "ne", "lt", "le", "gt", "ge"):
                yield prefix + op, [literal(0, x), literal(1, y)], int(getattr(operator, op)(x, y))
        for x in (-7.5, -0.0, math.inf, tiny):
            answer = 0.0 if width == 64 and x == tiny else x
            yield ("ftos" if width == 64 else "stof"), [literal(0, x)], bits(32 if width == 64 else 64, answer)
    # Halfway rounds to even. A direct f32 literal just above halfway rounds up.
    yield "ftos", ["f64const 0 1.000000059604644775390625"], 0x3f800000
    yield "stof", ["f32const 0 1.000000059604644775390625000001"], bits(64, 1.0 + 2.0 ** -23)
    yield "ftos", ["f64const 0 -1.0e100"], bits(32, -math.inf)
    # Ignore high bits when reading f32 from untyped arguments.
    yield "sadd", [f"imm 0 {bits(32, 1.5) - 2**32}", "f32const 1 2.5"], bits(32, 4.0)
    yield "stof", [f"imm 0 {bits(32, -3.25) - 2**32}"], bits(64, -3.25)


def module():
    # Every operator receives the raw slot arguments via a real machine call.
    # On failure main returns the index of the first incorrect result.
    body = []
    functions = {}
    for case, (op, inputs, answer) in enumerate(vectors(), 1):
        args = "0 1" if len(inputs) == 2 else "0"
        functions[op] = [f"fn op_{op} 0 {len(inputs)} 1 2", f"{op} 0 {args}", "ret 1 0", "end"]
        body.extend(inputs)
        body.extend([f"addr 2 op_{op}", f"indirect 2 1 2 {args}", f"imm 3 {answer}",
                     "eq 4 2 3", f"imm 5 {case}", "jump_zero 4 FAIL"])
    body.extend(["imm 5 0", "ret 1 5"])
    lines = ["run-native 1", "fn main 1 0 1 6", *body, "end"]
    for fn in functions.values():
        lines.extend(fn)
    return ("\n".join(lines) + "\n").replace("FAIL", str(len(body) - 1))


def rejected(tools, directory):
    source = directory / "bad.ir"
    obj = directory / "bad.o"
    for op, error in (
        ("f64const 1 missing", b"InvalidCharacter"), ("f32const 1", b"MissingOperand"),
        ("fadd 1 0", b"MissingOperand"), ("stof 1 0 0", b"ExtraOperand"),
        ("ftos 2 0", b"InvalidSlot"), ("sne 1 0 1", b"UninitializedSlot"),
        ("ftos 1 1", b"UninitializedSlot"), ("fdiv 1 0 0\nindirect 1 0", b"InvalidIndirectTarget"),
    ):
        source.write_bytes(f"run-native 1\nfn f 1 1 1 2\n{op}\nret 1 0\nend\n".encode("ascii"))
        for existing in (None, b"previous"):
            if existing:
                obj.write_bytes(existing)
            invoke(tools, "run", "native-object", "native", source, obj, failure=error)
            if (obj.read_bytes() if obj.exists() else None) != existing:
                raise AssertionError(f"invalid {op} changed the output")
            obj.unlink(missing_ok=True)


def check_header(obj, target):
    data = obj.read_bytes()
    arch, system, *_ = target.split("-")
    if system == "linux":
        machine = {"arm": 40, "x86": 3, "x86_64": 62, "aarch64": 183}[arch]
        ok = data[:4] == b"\x7fELF" and struct.unpack_from("<HH", data, 16) == (1, machine)
    elif system in ("macos", "ios"):
        machine = 0x0100000c if arch == "aarch64" else 0x01000007
        ok = struct.unpack_from("<II4xI", data) == (0xfeedfacf, machine, 1)
    elif system == "windows":
        machine = 0xaa64 if arch == "aarch64" else 0x8664
        ok = struct.unpack_from("<H", data)[0] == machine
    else:
        ok = data[:8] == b"\0asm\1\0\0\0"
    if not ok:
        raise AssertionError(f"incorrect {target} object header")


def emulate(obj, target, objcopy):
    """main is first in text. All the probe's function references are PC-relative."""
    import unicorn as uc
    from unicorn import arm_const as arm, arm64_const as a64, x86_const as x86

    section = "__TEXT,__text" if "-ios" in target or "-macos" in target else ".text"
    text = obj.with_suffix(".bin")
    invoke(objcopy, "--dump-section", f"{section}={text}", obj, obj.with_suffix(".copy.o"))
    code = text.read_bytes()
    arch = target.split("-")[0]
    cpu = uc.Uc(*{
        "aarch64": (uc.UC_ARCH_ARM64, uc.UC_MODE_ARM), "arm": (uc.UC_ARCH_ARM, uc.UC_MODE_ARM),
        "x86_64": (uc.UC_ARCH_X86, uc.UC_MODE_64), "x86": (uc.UC_ARCH_X86, uc.UC_MODE_32),
    }[arch])
    start, stop, stack = 0x100000, 0x200000, 0x400000
    cpu.mem_map(start, stop - start, uc.UC_PROT_READ | uc.UC_PROT_EXEC)
    cpu.mem_write(start, code)
    cpu.mem_map(stack - 0x100000, 0x110000, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
    if arch == "aarch64":
        cpu.reg_write(a64.UC_ARM64_REG_SP, stack)
        cpu.reg_write(a64.UC_ARM64_REG_LR, stop)
        cpu.reg_write(a64.UC_ARM64_REG_CPACR_EL1, 0x300000)
        pc, result = a64.UC_ARM64_REG_PC, a64.UC_ARM64_REG_X0
    elif arch == "arm":
        cpu.reg_write(arm.UC_ARM_REG_SP, stack)
        cpu.reg_write(arm.UC_ARM_REG_LR, stop)
        cpu.reg_write(arm.UC_ARM_REG_C1_C0_2, 0xf00000)
        cpu.reg_write(arm.UC_ARM_REG_FPEXC, 0x40000000)
        pc, result = arm.UC_ARM_REG_PC, arm.UC_ARM_REG_R0
    else:
        wide = arch == "x86_64"
        size = 8 if wide else 4
        cpu.mem_write(stack - size, stop.to_bytes(size, "little"))
        cpu.reg_write(x86.UC_X86_REG_RSP if wide else x86.UC_X86_REG_ESP, stack - size)
        cpu.reg_write(x86.UC_X86_REG_CR4, cpu.reg_read(x86.UC_X86_REG_CR4) | 0x600)
        cpu.reg_write(x86.UC_X86_REG_MXCSR, 0x1f80)
        pc = x86.UC_X86_REG_RIP if wide else x86.UC_X86_REG_EIP
        result = x86.UC_X86_REG_RAX if wide else x86.UC_X86_REG_EAX
    cpu.emu_start(start, stop, count=2_000_000, timeout=4_000_000)
    if cpu.reg_read(pc) != stop or cpu.reg_read(result) != 0:
        raise AssertionError((target, hex(cpu.reg_read(pc)), cpu.reg_read(result)))


def raw(work, prefix, zig, objcopy):
    tools = prefix / "bin" / ("run-tools" + SUFFIX)
    run = prefix / "bin" / ("run" + SUFFIX)
    rejected(tools, work)
    source = work / "floats.ir"
    source.write_bytes(module().encode("ascii"))
    obj = work / "host.o"
    exe = work / ("floats" + SUFFIX)
    invoke(tools, "run", "native-object", "native", source, obj)
    invoke(run, "link", "-o", exe, obj)
    invoke(exe)
    node = shutil.which("node")
    for target in TARGETS:
        obj = work / (target + ".o")
        invoke(tools, "run", "native-object", target, source, obj)
        check_header(obj, target)
        if objcopy and not target.startswith("wasm32"):
            emulate(obj, target, objcopy)
        if target.startswith("wasm32"):
            wasm = work / (target + ".wasm")
            other = work / (target + "-lld.wasm")
            invoke(run, "link", "--target", target, "-o", wasm, obj)
            invoke(zig, "wasm-ld", "--no-entry", "--export=main", "-o", other, obj)
            if node:
                invoke(node, "-e", """
const assert = require("node:assert/strict");
for (const file of process.argv.slice(1)) {
    const mod = new WebAssembly.Module(require("node:fs").readFileSync(file));
    assert.deepEqual(WebAssembly.Module.imports(mod), []);
    assert.equal(new WebAssembly.Instance(mod).exports.main(), 0n);
}
""", wasm, other)
    if objcopy:
        print("Executed all 13 native target objects under CPU emulation")
    print(f"Floating point: {len(list(vectors()))} native word checks, {len(TARGETS)} objects,"
          f" both Wasm targets {'executed' if node else 'linked'} with Run and LLD")


def language(work, prefix, zig):
    compiler = prefix / "bin" / ("run" + SUFFIX)
    with_zig = dict(os.environ, PATH=str(zig.parent) + os.pathsep + os.environ.get("PATH", ""))

    def build(src, out, *flags, native=True):
        backend = ["--backend=native"] if native else []
        invoke(compiler, "build", *backend, "--runtime-prefix", prefix, *flags, "-o", out, src,
               env=None if native else with_zig, expected=None)
        if not out.stat().st_size:
            raise AssertionError(f"missing build result {out}")

    expected = b"""-5 -10 -18.75 -3
false true true true false false
7.5 11.5 -19 -4.75
false true false false true true
false true false false false false
false true false false false false
42 1.25 8.5 9.75
8 -7 11 -1.25
true true
true true
3.25 20 -1.75 1000
"""
    for name, native, flags in (("reference", False, []), ("native", True, []),
                                ("all", True, ["--no-dce"])):
        exe = work / (name + SUFFIX)
        build(HERE / "arithmetic.run", exe, *flags, native=native)
        invoke(exe, expected=expected)

    source = HERE / "freestanding.run"
    for target in TARGETS:
        obj = work / ("app-" + target + ".o")
        build(source, obj, "--target", target, "-c")
        check_header(obj, target)

    wasm = work / "app.wasm"
    constants = work / "constants.wasm"
    target = ("--target", "wasm32-freestanding")
    build(source, wasm, *target)
    build(HERE / "constants.run", constants, *target)

    # Unused mutables and calls still require a runtime. A function named
    # f32 must not be mistaken for a conversion during constant validation.
    bad = work / "nonconstant.run"
    out = work / "bad.wasm"
    for declaration in ("var x f32 = 1.25", "let x f64 = make()\nfun make() f64 { return -0.5 }",
                        "let x = f32(7.5)\nfun f32(v f64) f32 { return v + 1.0 }"):
        bad.write_text(f"package constants\n{declaration}\npub fun result() int {{ return 42 }}\n")
        invoke(compiler, "build", "--backend=native", "--runtime-prefix", prefix, *target,
               "-o", out, bad, failure=b"require a runtime")
        if out.exists():
            raise AssertionError("unsupported global published a Wasm module")

    node = shutil.which("node")
    if node:
        invoke(node, "-e", """
const assert = require("node:assert/strict");
for (const [i, file] of process.argv.slice(1).entries()) {
    const m = new WebAssembly.Module(require("node:fs").readFileSync(file));
    assert.deepEqual(WebAssembly.Module.imports(m), []);
    const args = i === 0 ? [41n] : [];
    assert.equal(new WebAssembly.Instance(m).exports.run_main__result(...args), 42n);
}
""", wasm, constants)
    print(f"Run floating point: C and both native modes matched, {len(TARGETS)} Run objects,"
          f" freestanding Wasm {'executed' if node else 'linked'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--zig", type=Path, default=shutil.which("zig"), required=not shutil.which("zig"))
    parser.add_argument("--emulate", type=Path, metavar="LLVM_OBJCOPY",
                        help="execute every native object with Python unicorn")
    opts = parser.parse_args()
    cache = ROOT / ".zig-cache"
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="floats-", dir=cache) as tmp:
        raw(Path(tmp), opts.prefix.resolve(), opts.zig.resolve(), opts.emulate and opts.emulate.resolve())
        language(Path(tmp), opts.prefix.resolve(), opts.zig.resolve())


if __name__ == "__main__":
    main()
