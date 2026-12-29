#!/usr/bin/env python3
"""Validate Run's COFF archives, DLL export table and short import library."""
import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

from source_bootstrap import HERE, ROOT, run
from win.run import MACHINES, PE

DLL = "runrt-link.dll"


def check_arm64_unwind(pe):
    """Check that FP/LR-only unwind records match the runtime DLL's frames."""
    directory = pe.opt + 112 + 3 * 8  # IMAGE_DIRECTORY_ENTRY_EXCEPTION
    start, size = pe.offset(pe.uint(directory)), pe.uint(directory + 4)
    assert size and size % 8 == 0
    for entry in range(start, start + size, 8):
        rva, info = pe.uint(entry), pe.uint(entry + 4)
        if info & 3:  # Packed records have their own frame description.
            continue
        xdata = pe.offset(info)
        # set_fp, save_fplr_x (16 or 80 bytes), end, nop
        codes = pe.data[xdata + 4:xdata + 8]
        if codes not in (b"\xe1\x81\xe4\xe3", b"\xe1\x89\xe4\xe3"):
            continue
        pos = pe.offset(rva)
        words = pe.uint(xdata) & 0x3FFFF
        save = 0xA9BF7BFD if codes[1] == 0x81 else 0xA9BB7BFD
        assert words >= 2 and pe.uint(pos) == save and pe.uint(pos + 4) == 0x910003FD, (
            f"Arm64 unwind describes a missing FP/LR frame at {rva:#x}")
        for offset in range(pos + 8, pos + words * 4, 4):
            insn = pe.uint(offset)
            # STP x19..x28, ..., [sp, #offset] needs additional unwind codes.
            if insn & 0xFFC003E0 == 0xA90003E0 and 19 <= (insn & 31) <= 28:
                raise AssertionError(f"unrecorded Arm64 callee save at {rva + offset - pos:#x}")


def check_arm64_host_message(pe):
    """Resolve the ADRP/ADD pair used by target.c to pass "host ok" to puts."""
    # A COFF section-relative addend is in bytes, even in PAGEBASE_REL21.
    # An extra shift here still produces a loadable PE with valid imports.
    text, size, raw = pe.sections[0]
    message = b"host ok\0"
    for pos in range(raw, raw + size - 4, 4):
        adrp, add = pe.uint(pos), pe.uint(pos + 4)
        if adrp & 0x9F000000 != 0x90000000 or add & 0xFFC00000 != 0x91000000:
            continue
        if (adrp & 31) != (add >> 5 & 31):
            continue
        pages = (adrp >> 5 & 0x7FFFF) * 4 + (adrp >> 29 & 3)
        if pages & 0x100000:
            pages -= 0x200000
        address = ((text + pos - raw) & ~4095) + pages * 4096 + (add >> 10 & 4095)
        for base, length, start in pe.sections:
            offset = address - base
            if 0 <= offset <= length - len(message) and pe.data.startswith(message, start + offset):
                return
    raise AssertionError("No Arm64 ADRP/ADD pair addresses the host message")


def zig_command(out, *argv):
    # Zig may run under x64 emulation on Windows Arm64. Bound each invocation
    # so that a stuck tool reports its arguments and later checks can run.
    subprocess.run(argv, cwd=out, check=True, timeout=600)


def verify(compiler, prefix, zig, target, out):
    out.mkdir(parents=True, exist_ok=True)
    flags = ["--target", target, "--runtime-prefix", prefix]
    runtime = ROOT / "src/runtime"
    for name, options in ((DLL, ["--shared"]), ("runrt-link.lib", ["--import-library", DLL]),
                          ("runrt.lib", ["--archive"]), ("runxev.lib", ["--archive", "--events"])):
        print(f"{target}: building {name}", flush=True)
        run(out, compiler, "build-runtime", *flags, *options, "-o", name, runtime)
    machine = MACHINES[target.split("-")[0]]
    dll = PE(out / DLL, machine)
    if machine == MACHINES["aarch64"]:
        check_arm64_unwind(dll)
    assert set(dll.imports()) == {"kernel32.dll", "ucrtbase.dll", "ws2_32.dll"}
    exports = dll.exports()
    assert {"run_os_host_target", "run_start_program", "run_xev_init", "run_native_boot"} <= exports
    (out / "noinit.c").write_text("void run_main__main(void) {}\n")
    native_arch = "aarch64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64"
    native = os.name == "nt" and machine == MACHINES[native_arch]
    clients = 0
    for name, source, library, expected in (
        ("entry", HERE / "runtime/entry.c", "runrt.lib", b"initialized\n"),
        ("noinit", out / "noinit.c", "runrt.lib", b""),
        ("standalone", HERE / "runtime/standalone.c", "runxev.lib", b""),
        ("static", HERE / "runtime/target.c", "runrt.lib", b"host ok\n"),
        ("dynamic", HERE / "runtime/target.c", "runrt-link.lib", b"host ok\n"),
        ("import_data", HERE / "runtime/import_data.c", "runrt-link.lib", b"imports ok\n"),
    ):
        # Only the independent client and the reference link need a C toolchain.
        print(f"{target}: checking {name}", flush=True)
        obj = out / (name + ".obj")
        cc = [zig, "cc", "-target", target, "-O1", "-fno-sanitize=undefined"]
        zig_command(out, *cc, "-I", ROOT / "stage0/runtime", "-c", source, "-o", obj)
        dynamic = library == "runrt-link.lib"
        for suffix, provider in [("", None), ("-run", library)] + ([("-dll", DLL)] if dynamic else []):
            binary = out / (name + suffix + ".exe")
            if provider is None:
                zig_command(out, *cc, obj, library, "-lws2_32", "-o", binary)
            else:
                # A supplied library must suffice with no runtime source tree.
                run(out, compiler, "link", *flags, "--runtime-source", "absent",
                    "-o", binary, obj, provider)
            pe = PE(binary, machine)
            if target.startswith("aarch64-") and provider and name in ("static", "dynamic"):
                check_arm64_host_message(pe)
            imports = pe.imports()
            if dynamic:
                symbol = "run_os_host_target" if name == "dynamic" else "run_gen_checks_enabled"
                assert symbol in imports[DLL] and imports[DLL] <= exports
            else:
                assert DLL not in imports
            if native:
                run(out, binary, output=expected)
            clients += 1
    # Reject invalid or inconsistent providers before replacing any output.
    sentinel = out / "dynamic-run.exe"
    expected_image = sentinel.read_bytes()
    (out / "short.dll").write_bytes((out / DLL).read_bytes()[:60])
    (out / "alternate.dll").write_bytes((out / DLL).read_bytes())
    for providers, reason in ((["short.dll"], b"InvalidRuntimeDll"),
                              (["runrt-link.lib", "alternate.dll"], b"ConflictingImport")):
        error = run(out, compiler, "link", *flags, "-o", sentinel, "dynamic.obj", *providers, fails=True)
        assert reason in error and sentinel.read_bytes() == expected_image, error

    # The system UCRT supplies __stdio_common_vfprintf. The Run linker
    # should add only the missing legacy variadic entry points, even when
    # the input does not use the Run runtime or writable global data.
    stdio = HERE / "runtime/stdio.c"
    zig_command(out, *cc, "-fno-builtin", "-c", stdio, "-o", "stdio.obj")
    for override in (False, True):
        inputs = ["stdio.obj"]
        if override:
            # A definition in a user archive wins over the SDK provider.
            (out / "provider.c").write_text("int printf(const char *fmt, ...) { return 25; }\n")
            zig_command(out, *cc, "-fno-builtin", "-c", "provider.c", "-o", "provider.obj")
            zig_command(out, zig, "ar", "rcs", "provider.lib", "provider.obj")
            inputs.append("provider.lib")
        binary = out / ("override.exe" if override else "stdio.exe")
        run(out, compiler, "link", *flags, "-o", binary, *inputs)
        pe = PE(binary, machine)
        assert "__stdio_common_vfprintf" in pe.imports()["ucrtbase.dll"]
        assert all(rva + size <= pe.uint(pe.opt + 56) for rva, size, _ in pe.sections)
        if native:
            proc = subprocess.run([binary], cwd=out, check=True, capture_output=True, timeout=30)
            assert proc.stdout.splitlines() == ([] if override else [b"args 1 2 3 4 5 6 7 8 9.5"])
            assert proc.stderr.splitlines() == [b"stdio error 42"]
        clients += 1
    print(f"{target}: {len(exports)} DLL exports, {clients} clients linked, "
          f"{clients if native else 0} executed", flush=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--compiler", required=True, type=Path)
    cli.add_argument("--prefix", required=True, type=Path)
    cli.add_argument("--zig", default="zig")
    cli.add_argument("--output", type=Path, help="keep SDK and clients for a separate Windows runner")
    args = cli.parse_args()
    zig = Path(shutil.which(args.zig) or args.zig).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        root = (args.output or Path(tmp)).resolve()
        for arch in MACHINES:
            verify(args.compiler.resolve(), args.prefix.resolve(), zig, arch + "-windows-gnu", root / arch)


if __name__ == "__main__":
    main()
