#!/usr/bin/env python3
"""Cross-link both Win64 targets and check the actual PE imports against their SDK.

Run with --prefix zig-out --zig /path/to/zig. By default build fresh SDKs.
--sdk-root DIR reuses DIR/<triple>/bin/runrt-link.dll and the matching headers.
"""

import argparse
import os
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]
MACHINES = {"aarch64": 0xAA64, "x86_64": 0x8664}
DLL = "runrt-link.dll"
BRIDGE = "run_link_mingw_fprintf"
CASES = {
    "interface_dispatch": b"1\n42\n42\n42\n42\n",
    "interface_dynamic": b"42\nitem\n42\n",
    "interface_sdk": b"42\n",
    "interface_signatures": b"42 45 4\n",
}


class PE:
    """Read named imports and exports without a target loader or an LLVM install."""

    def __init__(self, path, machine):
        self.data = path.read_bytes()
        pe = self.uint(60)
        actual, count = struct.unpack_from("<HH", self.data, pe + 4)
        self.opt = pe + 24
        if (self.data[:2] != b"MZ" or self.data[pe:pe + 4] != b"PE\0\0" or actual != machine
                or self.data[self.opt:self.opt + 2] != b"\x0b\x02"):
            raise ValueError(f"invalid PE32+ target in {path}")
        start = self.opt + struct.unpack_from("<H", self.data, pe + 20)[0]
        self.sections = [struct.unpack_from("<III", self.data, start + 40 * i + 12)
                         for i in range(count)]

    def uint(self, pos):
        return struct.unpack_from("<I", self.data, pos)[0]

    def offset(self, rva):
        for base, size, raw in self.sections:
            if base <= rva < base + size:
                return raw + rva - base
        raise ValueError(f"unmapped PE address {rva:#x}")

    def string(self, rva):
        start = self.offset(rva)
        return self.data[start:self.data.index(b"\0", start)].decode("ascii")

    def exports(self):
        directory = self.offset(self.uint(self.opt + 112))
        names = self.offset(self.uint(directory + 32))
        return {self.string(self.uint(names + 4 * i)) for i in range(self.uint(directory + 24))}

    def imports(self):
        directory = self.offset(self.uint(self.opt + 120))
        result = {}
        while self.uint(directory + 12):
            dll = self.string(self.uint(directory + 12)).lower()
            table = self.offset(self.uint(directory))
            iat = self.offset(self.uint(directory + 16))
            while (hint := struct.unpack_from("<Q", self.data, table)[0]):
                if hint != struct.unpack_from("<Q", self.data, iat)[0]:
                    raise ValueError(f"lookup and address tables disagree for {dll}")
                result.setdefault(dll, set()).add(self.string(hint + 2))
                table += 8
                iat += 8
            directory += 20
        return result


def check_target(opts, arch, work):
    target = arch + "-windows-gnu"
    machine = MACHINES[arch]
    work.mkdir()
    sdk = opts.sdk_root / target if opts.sdk_root else work / "sdk"
    if not opts.sdk_root:
        subprocess.run([opts.zig, "build", "comparison-runtime", "-j3", "-Dtarget=" + target, "-p", sdk],
                       cwd=ROOT, check=True, timeout=600)
    dll = sdk / "bin" / DLL
    exports = PE(dll, machine).exports()
    shutil.copyfile(dll, work / DLL)
    runner = opts.arm64_runner if arch == "aarch64" else opts.x64_runner
    host = platform.machine().lower()
    host = {"amd64": "x86_64", "arm64": "aarch64"}.get(host, host)
    execute = runner or (os.name == "nt" and host == arch)
    ext = ".exe" if os.name == "nt" else ""
    run = opts.prefix / "bin" / ("run" + ext)
    tools = run.with_name("run-tools" + ext)
    flags = ["--target", target, "--runtime-prefix", sdk]
    native_env = dict(os.environ, PATH="")
    native_env.pop("RUN_RUNTIME_PREFIX", None)
    cc_env = dict(native_env, PATH=str(opts.zig.parent) + os.pathsep + os.environ.get("PATH", ""))

    def check_image(exe, required, stdout, stderr=b""):
        imports = PE(exe, machine).imports()
        actual = imports[DLL]
        if not required <= actual or not actual <= exports:
            raise AssertionError((exe, "missing imports", required - actual,
                                  "missing exports", actual - exports))
        if "__mingw_fprintf" in imports["ucrtbase.dll"]:
            raise AssertionError(f"invalid formatter import from UCRT in {exe}")
        if BRIDGE in required and "__acrt_iob_func" not in imports["ucrtbase.dll"]:
            raise AssertionError(f"missing UCRT stderr provider in {exe}")
        if "run_start_program" in required and BRIDGE in actual:
            raise AssertionError(f"unexpected inline diagnostic formatter in {exe}")
        if execute:
            p = subprocess.run([*([runner] if runner else []), exe], capture_output=True, timeout=30)
            streams = p.stdout.replace(b"\r\n", b"\n"), p.stderr.replace(b"\r\n", b"\n")
            if p.returncode or streams != (stdout, stderr):
                raise AssertionError((exe, p.returncode, p.stdout, p.stderr))

    for stem, expected in CASES.items():
        source = ROOT / "tests/bootstrap/cases" / (stem + ".run")
        for native in (False, True):
            exe = work / (stem + ("-native.exe" if native else "-c.exe"))
            mode = "--backend=native" if native else "--linker=run"
            subprocess.run([run, "build", mode, *flags, "-o", exe, source], cwd=work,
                           env=native_env if native else cc_env, check=True, timeout=120)
            required = {"run_start_program"}
            if native:
                required.update(("run_native_dispatch_prepare", "run_native_dispatch_receiver"))
            elif stem == "interface_dynamic":
                required.update(("run_interface_require", "run_interface_check", "run_fmt_println_args"))
            check_image(exe, required, expected)

    # Force the diagnostic's MinGW call even on the success path. Include
    # enough arguments for stack slots on both Windows calling conventions.
    source = work / "stdio.c"
    source.write_text(r'''
#include <stdio.h>
int main(void) {
    int n = fprintf(stderr, "%s %lld %d %d %d %d %d %d %.2f\n",
                    "Counter", 4294967297LL, 3, 4, 5, 6, 7, 8, 0.25);
    return n == sizeof("Counter 4294967297 3 4 5 6 7 8 0.25\n") - 1 ? 0 : 1;
}
''')
    obj = source.with_suffix(".obj")
    exe = source.with_suffix(".exe")
    subprocess.run([opts.zig, "cc", "-target", target, "-O1", "-g0", "-D_GNU_SOURCE", "-fno-autolink",
                    "-fno-stack-protector", "-fno-builtin", "-c", source, "-o", obj], check=True, timeout=120)
    subprocess.run([run, "link", *flags, "-o", exe, obj], env=native_env, check=True, timeout=30)
    check_image(exe, {BRIDGE}, b"", b"Counter 4294967297 3 4 5 6 7 8 0.25\n")

    # With no bridge the linker must diagnose the original external and
    # preserve the previous executable. UCRT has no __mingw_fprintf export.
    kept = exe.read_bytes()
    p = subprocess.run([tools, "run", "link-objects", target, exe, "", obj],
                       capture_output=True, env=native_env, timeout=30)
    if (p.returncode != 1 or b"undefined COFF external __mingw_fprintf" not in p.stderr
            or exe.read_bytes() != kept):
        raise AssertionError((target, p.returncode, p.stderr))
    print(f"{target} passed 8 interface links, DLL imports, variadic caller and missing-provider check"
          f" (Windows execution {'passed' if execute else 'unavailable'})", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--zig", type=Path, required=True)
    parser.add_argument("--sdk-root", type=Path)
    parser.add_argument("--arm64-runner", help="optional Windows ARM64 executable runner")
    parser.add_argument("--x64-runner", help="optional Windows AMD64 executable runner")
    opts = parser.parse_args()
    opts.prefix = opts.prefix.resolve()
    opts.zig = opts.zig.resolve()
    if opts.sdk_root:
        opts.sdk_root = opts.sdk_root.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        for arch in MACHINES:
            check_target(opts, arch, Path(tmp) / arch)


if __name__ == "__main__":
    main()
