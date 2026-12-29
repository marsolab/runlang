"""Cross-link real COFF inputs and inspect them. Run with Zig 0.16 on PATH."""
import argparse
import os
import platform
import shutil
import subprocess
import struct
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MACHINES = {"x86_64": "IMAGE_FILE_MACHINE_AMD64", "aarch64": "IMAGE_FILE_MACHINE_ARM64"}


def invoke(args, *, env=None, expected=0):
    p = subprocess.run(args, capture_output=True, env=env)
    assert p.returncode == expected, (args, p.returncode, p.stdout, p.stderr)
    return p.stdout.decode()


def check(args, arch, tmp, driver):
    here = tmp / arch
    here.mkdir()
    cc = [args.zig, "cc", "-target", arch + "-windows-gnu", "-O1", "-g0",
          "-fno-stack-protector"]
    output = here / "program.exe"

    def compile(stem, code, *flags):
        source = here / (stem + ".c")
        source.write_text(code)
        obj = source.with_suffix(".obj")
        invoke([*cc, *flags, "-c", source, "-o", obj])
        return obj

    lib = here / "helpers.lib"
    helper = compile("helper", "extern int sum(int,int); int add(int i){ return sum(i,1); }")
    total = compile("sum", "int sum(int i,int j){return i+j;}")
    unused = compile("unused", "extern void missing(void); void unused(void){missing();}")
    invoke([args.zig, "ar", "rcs", lib, unused, total, helper])

    # The DLL uses its own entry point to keep the fixture independent of the
    # MinGW startup libraries. Test both DATA exports and ordinary functions.
    dll = here / "runrt-link.dll"
    implib = here / "runtime.lib"
    runtime_source = here / "runtime.c"
    runtime_source.write_text("""
        int dll_start(void *h,unsigned reason,void *reserved){return 1;}
        __declspec(dllexport) int run_seed=39;
        __declspec(dllexport) int run_more=2;
        __declspec(dllexport) void run_link_ubsan_handle_add_overflow(void*a,void*b,void*c){}
        __declspec(dllexport) int run_start_program(int argc,char **argv,void (*cb)(void)){
            cb();return (argc==2 && argv[1][0]=='a' && run_seed==42) ? 47 : 1;
        }
    """)
    invoke([*cc, "-shared", "-nostdlib", "-Wl,--entry,dll_start",
            "-Wl,--out-implib," + str(implib), runtime_source, "-o", dll])
    main = compile("main", """
        __declspec(dllimport) unsigned long GetCurrentProcessId(void);
        extern int add(int);
        static int value=40;
        int *volatile p=&value;
        int main(int argc,char **argv){
            return argc==2 && argv[1][0]=='a' && GetCurrentProcessId() ? add(*p) : 1;
        }
    """)
    run_source = """
        extern int add(int);
        __declspec(dllimport) extern int run_more;
        extern int run_seed;
        void ENTRY(void){ run_seed=add(run_seed)+run_more; }
    """
    app = compile("app", run_source.replace("ENTRY", "run_main__main"), "-fsanitize=signed-integer-overflow")
    other = compile("callback", run_source.replace("ENTRY", "run_program_main"))
    # Disable all external command discovery for the actual link step.
    env = dict(os.environ, PATH="")
    def link(runtime, *inputs):
        invoke([driver, arch, output, runtime, *inputs], env=env)

    def inspect():
        data = invoke([args.readobj, "--file-headers", "--sections", "--coff-imports",
                       "--coff-basereloc", "--unwind", output])
        for fragment in (MACHINES[arch], "Magic: 0x20B", "IMAGE_SUBSYSTEM_WINDOWS_CUI",
                         "RuntimeFunction", "Name: ucrtbase.dll", "Symbol: __p___argv"):
            assert fragment in data, (fragment, data)
        return data

    def execute(status):
        runner = args.x64_runner if arch == "x86_64" else args.arm64_runner
        native = platform.system() == "Windows" and platform.machine().lower() in (
            ("amd64", "x86_64") if arch == "x86_64" else ("arm64", "aarch64"))
        if runner or native:
            invoke([*([runner] if runner else []), output, "argument"], expected=status)
            return True
        return False

    link("", main, lib)
    data = inspect()
    assert "Symbol: GetCurrentProcessId" in data and "Type: DIR64" in data
    assert "runrt-link.dll" not in data
    native = execute(41)
    first = output.read_bytes()
    link("", main, lib)
    assert output.read_bytes() == first
    archived = here / "entry.lib"
    invoke([args.zig, "ar", "rcs", archived, main])
    link("", lib, archived)
    execute(41)
    link(dll, app, lib)
    data = inspect()
    for sym in ("run_start_program", "run_seed", "run_more", "run_link_ubsan_handle_add_overflow"):
        assert "Symbol: " + sym in data
    execute(47)
    link("", other, implib, lib)
    assert "Name: runrt-link.dll" in inspect()
    execute(47)

    stdio = compile("stdio", r'''
        #include <stdio.h>
        int main(void) {
            return fprintf(stderr,"stderr %%") == 8 && printf("stdout %%") == 8 ? 43 : 1;
        }
    ''', "-fno-builtin")
    link("", stdio)
    assert "Symbol: __stdio_common_vfprintf" in inspect()
    execute(43)

    kept = output.read_bytes()
    def rejected(machine, runtime, objs, reason):
        p = subprocess.run([driver, machine, output, runtime, *objs], env=env, capture_output=True)
        assert p.returncode != 0 and reason.encode() in p.stderr, (reason, p.stderr)
        assert output.read_bytes() == kept

    other_arch = next(a for a in MACHINES if a != arch)
    rejected(other_arch, "", [main, lib], "TargetMachineMismatch")
    rejected(arch, "", [main], "UndefinedSymbol")
    rejected(arch, "", [main, main], "DuplicateSymbol")
    rejected(arch, "", [other, lib], "UndefinedSymbol")
    bad = compile("tls", "_Thread_local int data; int main(void){return ++data;}")
    rejected(arch, "", [bad], "UnsupportedCoffSection")
    altered = bytearray(main.read_bytes())
    assert altered[20:25] == b".text"
    reloc_start = struct.unpack_from("<I", altered, 20 + 24)[0]
    struct.pack_into("<H", altered, reloc_start + 8, 0x7fff)
    unsupported = here / "unsupported.obj"
    unsupported.write_bytes(altered)
    rejected(arch, "", [unsupported, lib], "UnsupportedAmd64Relocation" if arch == "x86_64"
             else "UnsupportedArm64Relocation")
    truncated = here / "truncated.obj"
    truncated.write_bytes(main.read_bytes()[:30])
    rejected(arch, "", [truncated], "TruncatedInput")
    print(f"{arch}: main, runtime DLL, import library, unwind, fixups and failure checks passed"
          f" (Windows execution {'passed' if native else 'unavailable'})")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--zig", default="zig")
    ap.add_argument("--readobj", default=shutil.which("llvm-readobj") or "llvm-readobj")
    ap.add_argument("--x64-runner", help="optional Windows executable runner for AMD64")
    ap.add_argument("--arm64-runner", help="optional Windows executable runner for ARM64")
    args = ap.parse_args()
    cache = ROOT / ".zig-cache"
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pe-link-", dir=cache) as d:
        tmp = Path(d)
        driver = tmp / ("link.exe" if os.name == "nt" else "link")
        invoke([args.zig, "build-exe", "--dep", "pe", "-Mroot=" + str(ROOT / "tests/linker/pe_driver.zig"),
                "-Mpe=" + str(ROOT / "stage0/reference/pe_link.zig"), "-femit-bin=" + str(driver)])
        for arch in MACHINES:
            check(args, arch, tmp, driver)
        for arch, other in (("aarch64", "x86_64"), ("x86_64", "aarch64")):
            here = tmp / arch
            output = here / "program.exe"
            kept = output.read_bytes()
            for runtime, lib, reason in (
                (tmp / other / "runrt-link.dll", here / "helpers.lib", b"InvalidRuntimeDll"),
                ("", tmp / other / "helpers.lib", b"TargetMachineMismatch"),
            ):
                result = subprocess.run([driver, arch, output, runtime, here / "main.obj", lib],
                                        capture_output=True)
                assert result.returncode != 0 and reason in result.stderr, result.stderr
                assert output.read_bytes() == kept


if __name__ == "__main__":
    main()
