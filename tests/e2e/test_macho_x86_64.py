"""Build and inspect Intel Mach-O executables on either macOS architecture."""
import os
import platform
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = 0x100000000

DRIVER = """
const std = @import("std");
const macho = @import("macho");
pub fn main(init: std.process.Init) !void {
    const args = try init.minimal.args.toSlice(init.arena.allocator());
    if (std.mem.eql(u8, args[1], "auto"))
        return macho.link(init.io, init.gpa, args[2], args[3], args[4..]);
    const arch = std.meta.stringToEnum(std.Target.Cpu.Arch, args[1]) orelse return error.InvalidArch;
    return macho.linkArch(init.io, init.gpa, args[2], args[3], args[4..], arch);
}
"""

# Force all three trailing immediate widths and both GOT instruction forms.
REFS = """
.text
.globl _run_main__main, _refs
_run_main__main: ret
_refs:
    cmpb $3, _number(%rip)
    cmpw $300, _number(%rip)
    cmpl $70000, _number(%rip)
    leaq Lstr(%rip), %rax
    movq _external_data@GOTPCREL(%rip), %rax
    leaq _external_fun@GOTPCREL(%rip), %rax
    call _external_fun
    call _internal
    ret
.section __TEXT,__cstring,cstring_literals
Lstr: .asciz "Intel-local"
.data
.globl _pointer, _difference
_pointer: .quad _internal
_difference: .quad _refs - _difference + 2
"""

RUNTIME = """
#if defined(__x86_64__)
int external_data;
void external_fun(void) {}
#else
void arm_only(void) {}
#endif
int run_start_program(int argc, char **argv, void (*entry)(void)) {
    if (argc != 2 || argv[1][0] != 'x') return 1;
    entry();
    return 42;
}
"""


@unittest.skipUnless(platform.system() == "Darwin", "requires the Apple Mach-O inspection tools")
class IntelMachO(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cache = ROOT / ".zig-cache"
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=cache)
        cls.addClassCleanup(tmp.cleanup)
        cls.work = Path(tmp.name)
        cls.env = dict(os.environ, TMPDIR=str(cls.work))
        (cls.work / "driver.zig").write_text(DRIVER)
        cls.run_tool("zig", "build-exe", "--dep", "macho", "-Mroot=driver.zig",
                     f"-Mmacho={ROOT / 'stage0/reference/macho_link.zig'}", "-lc", "-femit-bin=link")
        (cls.work / "runtime.c").write_text(RUNTIME)
        for arch in ("x86_64", "arm64"):
            cls.run_tool("clang", "-arch", arch, "-dynamiclib", "runtime.c", "-o", arch + ".dylib")
        cls.run_tool("lipo", "-create", "arm64.dylib", "x86_64.dylib", "-output", "universal.dylib")

    @classmethod
    def run_tool(cls, *cmd):
        return subprocess.check_output(cmd, cwd=cls.work, env=cls.env, text=True)

    def object(self, name, code, arch="x86_64"):
        (self.work / name).write_text(code)
        self.run_tool("clang", "-arch", arch, "-c", name, "-o", name + ".o")
        return name + ".o"

    def link(self, arch, runtime, *inputs, error=None):
        result = subprocess.run([self.work / "link", arch, "app", runtime, *inputs],
                                env=dict(self.env, PATH="/nonexistent"), cwd=self.work,
                                capture_output=True, text=True)
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        self.run_tool("codesign", "--verify", "--strict", "app")
        # dyld_info can print a validation failure and still exit successfully.
        report = self.run_tool("dyld_info", "-validate_only", "app").strip().splitlines()
        self.assertEqual(len(report), 1, report)
        return (self.work / "app").read_bytes()

    def test_relocations_entry_and_fat_runtime(self):
        refs = self.object("refs.s", REFS)
        member = self.object("internal.c", "int number = 7; void internal(void) {}")
        self.run_tool("ar", "rcs", "internal.a", member)
        image = self.link("auto", "universal.dylib", refs, "internal.a")
        self.assertEqual(image, self.link("x86_64", "universal.dylib", refs, "internal.a"))
        self.assertEqual(struct.unpack_from("<4I", image), (0xfeedfacf, 0x1000007, 3, 2))
        syms = {n: int(addr, 16) - BASE for addr, _, n in
                (line.split() for line in self.run_tool("nm", "-n", "app").splitlines())}
        binds = {int(cols[2], 16) - BASE: cols[-1] for cols in
                 (line.split() for line in self.run_tool("dyld_info", "-fixups", "app").splitlines())
                 if len(cols) == 5 and cols[3] == "bind"}

        def rip(at, opcode, tail=0):
            self.assertEqual(image[at:at + len(opcode)], opcode)
            disp = at + len(opcode)
            end = disp + 4 + tail
            return end, end + struct.unpack_from("<i", image, disp)[0]

        at = syms["_refs"]
        for prefix, trailing in ((b"\x80\x3d", 1), (b"\x66\x81\x3d", 2), (b"\x81\x3d", 4)):
            at, dest = rip(at, prefix, trailing)
            self.assertEqual(dest, syms["_number"])
        at, dest = rip(at, b"\x48\x8d\x05")
        self.assertTrue(image.startswith(b"Intel-local\0", dest))
        for op, name in ((b"\x48\x8b\x05", "_external_data"), (b"\x48\x8d\x05", "_external_fun")):
            at, dest = rip(at, op)
            self.assertEqual(binds[dest], "universal/" + name)
        at, stub = rip(at, b"\xe8")
        _, slot = rip(stub, b"\xff\x25")
        self.assertEqual(binds[slot], "universal/_external_fun")
        _, internal = rip(at, b"\xe8")
        self.assertEqual(internal, syms["_internal"])
        self.assertEqual(struct.unpack_from("<Q", image, syms["_pointer"])[0], BASE + internal)
        self.assertEqual(struct.unpack_from("<q", image, syms["_difference"])[0],
                         syms["_refs"] - syms["_difference"] + 2)
        pos = 32
        for _ in range(struct.unpack_from("<I", image, 16)[0]):
            cmd, size = struct.unpack_from("<II", image, pos)
            if cmd == 0x80000028:  # LC_MAIN
                entry = struct.unpack_from("<Q", image, pos + 8)[0]
                break
            pos += size
        else:
            self.fail("missing LC_MAIN")
        stub, target = rip(entry, b"\x48\x8d\x15")
        self.assertEqual(target, syms["_run_main__main"])
        _, slot = rip(stub, b"\xff\x25")
        self.assertEqual(binds[slot], "universal/_run_start_program")
        if subprocess.run(["arch", "-x86_64", "/usr/bin/true"], capture_output=True).returncode == 0:
            self.assertEqual(subprocess.run([self.work / "app", "x"]).returncode, 42)

    def test_fat64_bounds_and_cpu_subtypes(self):
        obj = self.object("entry.c", "int main(void) {return 0;}")
        lib = (self.work / "x86_64.dylib").read_bytes()
        header = struct.pack(">IIIIQQII", 0xcafebabf, 1, 0x1000007, 3, 4096, len(lib), 12, 0)
        fat = self.work / "wide.dylib"
        fat.write_bytes(header.ljust(4096, b"\0") + lib)
        image = self.link("x86_64", fat.name, obj)
        fat.write_bytes(fat.read_bytes()[:-1])
        self.link("x86_64", fat.name, obj, error="TruncatedMachO")
        self.assertEqual(image, (self.work / "app").read_bytes())
        arm = self.object("other.c", "int main(void) {return 0;}", "arm64")
        self.link("aarch64", fat.name, arm, error="MissingArchitectureSlice")
        entry = bytearray((self.work / obj).read_bytes())
        struct.pack_into("<I", entry, 8, 8)  # CPU_SUBTYPE_X86_64_H
        (self.work / "unsupported.o").write_bytes(entry)
        self.link("x86_64", "universal.dylib", "unsupported.o", error="UnsupportedMachOCpuSubtype")
        self.assertEqual(image, (self.work / "app").read_bytes())

    def test_architecture_and_rejections(self):
        code = "int main(int argc, char **argv){return argc == 2 && argv[1][0]=='x' ? 37 : 1;}"
        x86 = self.object("intel.c", code)
        arm = self.object("arm.c", code, "arm64")
        self.run_tool("lipo", "-create", x86, arm, "-output", "both.o")
        host = "aarch64" if platform.machine() == "arm64" else "x86_64"
        self.link(host, "universal.dylib", "both.o")
        self.assertEqual(subprocess.run([self.work / "app", "x"]).returncode, 37)
        arm_only = self.object("bad.c", "extern void arm_only(void); int main(void){arm_only();}")
        tls = self.object("tls.c", "_Thread_local int var; int main(void){return var;}")
        data_entry = self.object("data.s", ".data\n.globl _main\n_main: .quad 0\n")
        previous = (self.work / "app").read_bytes()
        for arch, runtime, inputs, err in (
            ("x86_64", "arm64.dylib", [arm], "MixedMachOArchitectures"),
            ("auto", "universal.dylib", [arm, x86], "MixedMachOArchitectures"),
            ("x86_64", "arm64.dylib", [x86], "RuntimeArchitectureMismatch"),
            ("x86_64", "universal.dylib", [arm_only], "UndefinedSymbol"),
            ("x86_64", "universal.dylib", [tls], "UnsupportedSectionType"),
            ("x86_64", "universal.dylib", [data_entry], "InvalidMain"),
            ("riscv64", "universal.dylib", [x86], "UnsupportedMachOCpu"),
        ):
            with self.subTest(err=err):
                self.link(arch, runtime, *inputs, error=err)
                self.assertEqual((self.work / "app").read_bytes(), previous)


if __name__ == "__main__":
    unittest.main()
