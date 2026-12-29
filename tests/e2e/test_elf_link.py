"""Cross-link real ELF64 objects with the Zig linker. Run from any directory.

mise exec zig@0.16.0 -- python3 tests/e2e/test_elf_link.py [--docker]
--docker executes every positive binary in both architectures' glibc loaders.
--runtime-root DIR additionally links and runs the actual bootstrap/run.c using
DIR/{x86_64,aarch64}-linux-gnu/lib/librunrt-link.so.
"""
import argparse
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / ".zig-cache"
DRIVER = """const std = @import("std");
pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const args = try init.minimal.args.toSlice(a);
    try @import("elf").linkArch(init.io, a, args[2], args[3], args[4..],
                                std.meta.stringToEnum(std.Target.Cpu.Arch, args[1]).?);
}
"""
RUNTIME = """
int shared_data = 21;
int argc_seen;
void run_link_ubsan_handle_add_overflow(void *a, unsigned long b, unsigned long c) {}
int run_start_program(int argc, char **argv, void (*entry)(void)) {
    argc_seen = argc;
    entry();
    return 41;
}
"""
MAIN = """
#include <stdio.h>
#include <stdarg.h>
extern int __vfprintf_chk(FILE *, int, const char *, va_list);
static void report(const char *format, ...) {
    va_list args;
    va_start(args, format);
    __vfprintf_chk(stdout, 1, format, args);
    va_end(args);
}
extern int selected(void), shared_data;
extern int weak_undefined(void) __attribute__((weak));
static int initialized;
__attribute__((constructor)) static void init(void) { initialized = 7; }
static int (*volatile local_pointer)(void) = selected;
static int *volatile import_pointer = &shared_data;
int main(int argc, char **argv) {
    report("%s %d %d %d %d\\n", argv[1], initialized, local_pointer(),
           *import_pointer, weak_undefined != 0);
    return argc;
}
"""


class Regression:
    def __init__(self, directory, args):
        self.directory = directory
        self.args = args
        self.zig = shutil.which("zig")
        self.env = dict(os.environ, ZIG_GLOBAL_CACHE_DIR=str(CACHE / "elf-global"),
                        ZIG_LOCAL_CACHE_DIR=str(CACHE / "elf-local"))
        self.driver = directory / "elf-link"
        source = directory / "driver.zig"
        source.write_text(DRIVER)
        self.command([self.zig, "build-exe", "--dep", "elf", f"-Mroot={source}",
                      f"-Melf={ROOT / 'stage0/reference/elf_link.zig'}", f"-femit-bin={self.driver}"])

    def command(self, argv, *, cwd=None, env=None, check=True):
        result = subprocess.run(argv, cwd=cwd or self.directory, env=env or self.env,
                                capture_output=True, text=True, timeout=180)
        if check and result.returncode:
            raise AssertionError(f"{argv}: {result.returncode}\n{result.stdout}{result.stderr}")
        return result

    def target(self, arch, platform):
        work = self.directory / arch
        work.mkdir()
        runtime = work / "librunrt-link.so"
        output = work / "app"
        cc = [self.zig, "cc", "-target", arch + "-linux-gnu", "-O1", "-fPIC",
              "-fno-stack-protector", "-fno-sanitize=all"]

        def compile_c(filename, code, *flags):
            path = work / filename
            path.write_text(code)
            self.command([*cc, *flags, "-c", path.name, "-o", path.with_suffix(".o").name], cwd=work)

        def link(*inputs, target=arch, bad=""):
            before = output.read_bytes() if output.exists() else None
            result = self.command([self.driver, target, output, runtime, *inputs], cwd=work,
                                  env=dict(self.env, PATH=""), check=False)
            if bad:
                assert result.returncode and bad in result.stderr, result.stderr
                assert before == output.read_bytes(), "failed link replaced previous output"
            else:
                assert result.returncode == 0, result.stderr
                data = output.read_bytes()
                assert data[:7] == b"\x7fELF\x02\x01\x01"
                assert struct.unpack_from("<HH", data, 16) == (2, 62 if arch == "x86_64" else 183)
                assert b"librunrt-link.so\0" in data and b"libc.so.6\0" in data
                assert os.access(output, os.X_OK)
                return data

        def run(arg, status, stdout):
            if not self.args.docker:
                return
            # Mount at the path in DT_RUNPATH to exercise the configured loader
            # search without setting LD_LIBRARY_PATH. cd after the mount.
            result = self.command(["docker", "run", "--rm", "--pull=never", "--network=none",
                                   "--platform", f"linux/{platform}", "-v", f"{work}:{work}:ro",
                                   self.args.image, str(output), arg], check=False)
            assert (result.returncode, result.stdout, result.stderr) == (status, stdout, ""), result

        (work / "rt.c").write_text(RUNTIME)
        self.command([*cc, "-shared", "-nostdlib", "rt.c", "-o", runtime], cwd=work)
        compile_c("entry.c", MAIN)
        compile_c("selected.c", "extern int leaf(void); int selected(void) {return leaf();}")
        compile_c("leaf.c", "extern int shared_data; int leaf(void) {return 2*shared_data;}")
        compile_c("unused.c", "extern int missing(void); int unused(void) {return missing();}")
        self.command([self.zig, "ar", "rcs", "libparts.a", "leaf.o", "unused.o", "selected.o"], cwd=work)
        image = link("libparts.a", "entry.o")
        assert link("libparts.a", "entry.o") == image
        run("arg", 2, "arg 7 42 21 0\n")

        link("entry.o", bad="UndefinedSymbol")
        link("entry.o", "entry.o", bad="DuplicateDefinition")
        link("entry.o", target="aarch64" if arch == "x86_64" else "x86_64", bad="ElfMachineMismatch")
        foreign = bytearray((work / "entry.o").read_bytes())
        struct.pack_into("<H", foreign, 18, 62 if arch == "aarch64" else 183)
        (work / "foreign.o").write_bytes(foreign)
        link("foreign.o", bad="ElfMachineMismatch")

        # Use a real allocation and change only its absolute pointer relocation.
        compile_c("pointer.c", "static int x; int *volatile p = &x; int main(void) {return *p;}")
        pointer = bytearray((work / "pointer.o").read_bytes())
        shoff = struct.unpack_from("<Q", pointer, 40)[0]
        shentsize, shnum = struct.unpack_from("<HH", pointer, 58)
        abs_reloc = 1 if arch == "x86_64" else 257
        for section in range(shnum):
            sh = struct.unpack_from("<IIQQQQIIQQ", pointer, shoff + section * shentsize)
            if sh[1] != 4:
                continue
            patch = next((off for off in range(sh[4], sh[4] + sh[5], 24)
                          if struct.unpack_from("<I", pointer, off + 8)[0] == abs_reloc), None)
            if patch is not None:
                struct.pack_into("<I", pointer, patch + 8, 0xffffffff)
                (work / "bad-reloc.o").write_bytes(pointer)
                diagnostic = "UnsupportedX86Relocation" if arch == "x86_64" else "UnsupportedArmRelocation"
                link("bad-reloc.o", bad=diagnostic)
                break
        else:
            raise AssertionError("pointer fixture did not contain an absolute relocation")
        (work / "bad.o").write_bytes(b"truncated ELF")
        link("bad.o", bad="TruncatedElf")
        compile_c("tls.c", "_Thread_local int tls; int main(void) {return tls;}")
        link("tls.o", bad="UnsupportedSectionFlags")

        for entry in ("run_main__main", "run_program_main"):
            compile_c("entry.c", f"""extern int printf(const char *, ...), argc_seen;
                        void {entry}(void) {{printf("run %d\\n",argc_seen);}}""")
            link("entry.o")
            run("arg", 41, "run 2\n")

        if self.args.docker:
            # This symbol is outside the freestanding ABI list. Import it
            # through a real target libc and check the result in that loader.
            libc = work / "libc.so.6"
            with libc.open("wb") as stream:
                subprocess.run(["docker", "run", "--rm", "--pull=never", "--network=none",
                                "--platform", f"linux/{platform}", self.args.image,
                                "cat", f"/lib/{arch}-linux-gnu/libc.so.6"], check=True, stdout=stream)
            compile_c("widestr.c", """#include <wchar.h>
                       int main(void) {return (int)wcslen(L"ELF");}""", "-fno-builtin")
            link("widestr.o")
            run("arg", 3, "")
            link("unused.o", "widestr.o", bad="UndefinedSymbol")
            libc.unlink()

        if self.args.runtime_root:
            shutil.copyfile(self.args.runtime_root / (arch + "-linux-gnu") / "lib/librunrt-link.so", runtime)
            self.command([*cc, "-fsanitize=undefined", "-fsanitize-trap=function", "-fno-inline-functions",
                          "-fno-unwind-tables", "-fno-asynchronous-unwind-tables", "-D_GNU_SOURCE",
                          "-DRUN_SEED_EXTERNAL_RUNTIME", "-c", ROOT / "bootstrap/run.c", "-o", "compiler.o"], cwd=work)
            link("compiler.o")
            run("--version", 0, "run 0.1.0-alpha.1\n")
        print(f"{arch}: cross-link and rejection checks passed" +
              ("; Docker execution passed" if self.args.docker else ""))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docker", action="store_true")
    parser.add_argument("--image", default="debian:bookworm-slim")
    parser.add_argument("--runtime-root", type=Path)
    args = parser.parse_args()
    CACHE.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE, prefix="elf-link-") as temp:
        suite = Regression(Path(temp), args)
        suite.target("aarch64", "arm64")
        suite.target("x86_64", "amd64")
