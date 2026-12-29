"""Compare the Zig Mach-O linker with the Apple SDK (zig build comparison-sdk)."""
import os
import platform
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUN = Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/comparison/bin/run")).resolve()
TARGETS = {
    "device": ("arm64-apple-ios17.0", "iphoneos", "aarch64", "IOS", 2),
    "arm-sim": ("arm64-apple-ios17.0-simulator", "iphonesimulator", "aarch64", "IOSSIMULATOR", 7),
    "intel-sim": ("x86_64-apple-ios17.0-simulator", "iphonesimulator", "x86_64", "IOSSIMULATOR", 7),
}
DRIVER = """
const std = @import("std");
pub fn main(init: std.process.Init) !void {
    const args = try init.minimal.args.toSlice(init.arena.allocator());
    const arch = std.meta.stringToEnum(std.Target.Cpu.Arch, args[1]).?;
    const platform = std.meta.stringToEnum(std.macho.PLATFORM, args[2]).?;
    try @import("macho").linkApple(init.io, init.gpa, args[4], args[5], args[6..],
        arch, platform, std.mem.eql(u8, args[3], "shared"));
}
"""
# Probe the runtime binding explicitly. On 64-bit targets the compiler can
# rely on page probes and omit run_stack_check from short functions.
PROBE = """
__attribute__((visibility("hidden"))) void probe_stack(void) {
    char local;
    run_stack_check(&local);
}
"""

RUNTIME = """
void run_stack_check(void *sp) {}
void run_gen_free(void *p) {}
int run_start_program(int argc, char **argv, void (*fn)(void)) { fn(); return 0; }
void run_link_ubsan_handle_add_overflow(void *a, long b, long c) {}
"""
RELOCS = """
extern void __ubsan_handle_add_overflow(void *, long, long);
static int number = 5;
int *value = &number;
__attribute__((visibility("hidden"))) void helper(void) {
    __ubsan_handle_add_overflow(0, 0, 0);
}
"""
CONSUMER = """
extern long run_main__twice(long);
extern long run_main__twicePlusOne(long);
extern int *value;
int main(void) {
    return run_main__twice(21) != 42 || run_main__twicePlusOne(21) != 43 || *value != 5;
}
"""


@unittest.skipUnless(platform.system() == "Darwin", "requires Apple SDKs")
class AppleMobileLink(unittest.TestCase):
    @classmethod
    def invoke(cls, *args, **options):
        return subprocess.check_output(args, cwd=cls.work, env=cls.env, text=True, **options)

    @classmethod
    def compile(cls, name, *args):
        target, sdk, *_ = cls.targets[name]
        return cls.invoke("xcrun", "clang", "-target", target, "-isysroot", cls.sdks[sdk], *args)

    @classmethod
    def setUpClass(cls):
        cache = ROOT / ".zig-cache"
        cache.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=cache)
        cls.addClassCleanup(tmp.cleanup)
        cls.work = Path(tmp.name)
        cls.env = dict(os.environ, TMPDIR=str(cls.work))
        if Path("/Applications/Xcode.app").is_dir():
            cls.env.setdefault("DEVELOPER_DIR", "/Applications/Xcode.app/Contents/Developer")
        cls.targets = dict(TARGETS)
        native_arch = platform.machine()
        cls.targets["mac"] = (native_arch + "-apple-macos" + platform.mac_ver()[0], "macosx",
                              "aarch64" if native_arch == "arm64" else "x86_64", "MACOS", 1)
        try:
            cls.sdks = {sdk: cls.invoke("xcrun", "--sdk", sdk, "--show-sdk-path",
                                        stderr=subprocess.PIPE).strip()
                        for sdk in ("iphoneos", "iphonesimulator", "macosx")}
        except subprocess.CalledProcessError as exc:
            raise unittest.SkipTest("iOS SDK unavailable: " + exc.stderr) from exc
        (cls.work / "driver.zig").write_text(DRIVER)
        cls.invoke("zig", "build-exe", "--dep", "macho", "-Mroot=driver.zig",
                   f"-Mmacho={ROOT / 'stage0/reference/macho_link.zig'}", "-lc", "-femit-bin=link")
        (cls.work / "math.run").write_text("package math\n"
                "pub fun twice(x int) int { return x * 2 }\n"
                "pub fun twicePlusOne(x int) int { return twice(x) + 1 }\n")
        cls.invoke(RUN, "build", "-c", "--emit-c", "math.c", "-o", "host.o", "math.run")
        with (cls.work / "math.c").open("a") as math:
            math.write(PROBE)
        (cls.work / "runtime.c").write_text(RUNTIME)
        (cls.work / "relocs.c").write_text(RELOCS)
        (cls.work / "consumer.c").write_text(CONSUMER)
        (cls.work / "entry.c").write_text("void run_main__main(void) {}\n")
        for name in cls.targets:
            (cls.work / name).mkdir()
            runtime = f"{name}/librunrt-link.dylib"
            if name == "mac":
                shutil.copyfile(RUN.parent.parent / "lib/librunrt-link.dylib", cls.work / runtime)
            else:
                cls.compile(name, "-dynamiclib", "runtime.c", "-Wl,-install_name,@rpath/librunrt-link.dylib",
                            "-Wl,-no_adhoc_codesign", "-o", runtime)
            for source in ("math", "relocs", "entry"):
                cls.compile(name, "-O1", "-I", ROOT / "stage0/runtime", "-c", source + ".c", "-o",
                            f"{name}/{source}.o")

    def link(self, name, shared, output, runtime, *inputs, error=None):
        _, _, arch, platform_name, _ = self.targets[name]
        result = subprocess.run([self.work / "link", arch, platform_name, "shared" if shared else "exe",
                                 output, runtime, *inputs], cwd=self.work,
                                env=dict(self.env, PATH="/nonexistent"), capture_output=True, text=True)
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        report = self.invoke("dyld_info", "-validate_only", output).splitlines()
        self.assertEqual(len(report), 1, report)

    def test_exports_and_independent_app_consumer(self):
        for name, (_, _, arch, _, platform_id) in self.targets.items():
            with self.subTest(target=name):
                lib = f"{name}/libmath.dylib"
                runtime = f"{name}/librunrt-link.dylib"
                self.link(name, True, lib, runtime, f"{name}/math.o", f"{name}/relocs.o")
                blob = (self.work / lib).read_bytes()
                self.assertEqual(struct.unpack_from("<I", blob, 4)[0],
                                 0x100000c if arch == "aarch64" else 0x1000007)
                self.assertEqual(struct.unpack_from("<I", blob, 12)[0], 6)
                export_text = self.invoke("dyld_info", "-exports", lib)
                exports = re.findall(r"^\s*0x[\da-fA-F]+\s+(\S+)", export_text, re.M)
                self.assertCountEqual(exports, ["_run_main__twice", "_run_main__twicePlusOne", "_value"])
                cmds = self.invoke("otool", "-l", lib)
                self.assertIn("LC_ID_DYLIB", cmds)
                self.assertIn("@rpath/libmath.dylib", cmds)
                self.assertNotIn("LC_MAIN", cmds)
                self.assertNotIn("LC_LOAD_DYLINKER", cmds)
                if name != "mac":
                    self.assertRegex(cmds, rf"platform {platform_id}\b")
                    self.assertNotIn("LC_CODE_SIGNATURE", cmds)
                    self.assertIn("@rpath/librunrt-link.dylib", cmds)
                    self.assertIn("@loader_path", cmds)
                fixups = self.invoke("dyld_info", "-fixups", lib)
                self.assertIn("rebase", fixups)
                self.assertIn("librunrt-link/_run_link_ubsan_handle_add_overflow", fixups)
                app = f"{name}/consumer"
                flags = ["-Wl,-rpath,@executable_path"]
                if name != "mac":
                    flags.append("-Wl,-no_adhoc_codesign")
                self.compile(name, "consumer.c", lib, *flags, "-o", app)
                imports = self.invoke("dyld_info", "-imports", app)
                self.assertIn("_run_main__twicePlusOne", imports)
                if name == "mac":
                    self.invoke(self.work / app)

    def test_standalone_without_run_runtime(self):
        (self.work / "plain.c").write_text("extern int puts(const char *); int hello(void){return puts(\"hello\");}")
        for name in TARGETS:
            with self.subTest(target=name):
                obj, out = f"{name}/plain.o", f"{name}/libplain.dylib"
                self.compile(name, "-c", "plain.c", "-o", obj)
                for runtime in ("", f"{name}/librunrt-link.dylib"):
                    self.link(name, True, out, runtime, obj)
                    deps = self.invoke("otool", "-L", out)
                    self.assertIn("/usr/lib/libSystem.B.dylib", deps)
                    self.assertNotIn("librunrt-link", deps)
                    self.assertIn("libSystem/_puts", self.invoke("dyld_info", "-fixups", out))
                    self.assertIn("_hello", self.invoke("dyld_info", "-exports", out))
                previous = (self.work / out).read_bytes()
                self.link(name, True, out, "", f"{name}/math.o", error="UndefinedSymbol")
                self.assertEqual(previous, (self.work / out).read_bytes())

    def test_embedded_framework_names(self):
        framework = self.work / "Math.framework"
        framework.mkdir()
        self.compile("device", "-dynamiclib", "runtime.c",
                     "-Wl,-install_name,@rpath/RunRuntime.framework/RunRuntime",
                     "-Wl,-no_adhoc_codesign", "-o", "staged-runtime")
        self.link("device", True, framework / "Math", "staged-runtime", "device/math.o")
        cmds = self.invoke("otool", "-l", framework / "Math")
        self.assertIn("@rpath/Math.framework/Math", cmds)
        self.assertIn("@rpath/RunRuntime.framework/RunRuntime", cmds)
        self.assertIn("@loader_path/..", cmds)

    def test_mobile_executables(self):
        for name in TARGETS:
            with self.subTest(target=name):
                path = f"{name}/app"
                self.link(name, False, path, f"{name}/librunrt-link.dylib", f"{name}/entry.o")
                cmds = self.invoke("otool", "-l", path)
                self.assertIn("LC_MAIN", cmds)
                self.assertIn("LC_LOAD_DYLINKER", cmds)
                self.assertIn("@executable_path/Frameworks", cmds)
                self.assertIn("librunrt-link/_run_start_program", self.invoke("dyld_info", "-fixups", path))

    def test_universal_simulator_slices(self):
        self.invoke("lipo", "-create", "arm-sim/math.o", "intel-sim/math.o", "-output", "simulator.o")
        self.invoke("lipo", "-create", "arm-sim/librunrt-link.dylib", "intel-sim/librunrt-link.dylib",
                    "-output", "simulator-runtime")
        for name in ("arm-sim", "intel-sim"):
            with self.subTest(target=name):
                path = f"{name}/from-universal.dylib"
                self.link(name, True, path, "simulator-runtime", "simulator.o")
                self.assertIn("_run_main__twice", self.invoke("dyld_info", "-exports", path))
                self.assertIn("@rpath/librunrt-link.dylib", self.invoke("otool", "-L", path))
        self.link("device", True, "libbad.dylib", "simulator-runtime", "simulator.o",
                  error="MachOPlatformMismatch")
        self.assertFalse((self.work / "libbad.dylib").exists())

    def test_platform_mismatch_preserves_output(self):
        path = self.work / "previous.dylib"
        path.write_bytes(b"previous")
        for target, lib, obj, reason in (
            ("device", "device", "arm-sim", "MachOPlatformMismatch"),
            ("arm-sim", "arm-sim", "device", "MachOPlatformMismatch"),
            ("arm-sim", "device", "arm-sim", "MachOPlatformMismatch"),
            ("arm-sim", "arm-sim", "intel-sim", "MixedMachOArchitectures"),
        ):
            with self.subTest(target=target, lib=lib, obj=obj):
                self.link(target, True, path, f"{lib}/librunrt-link.dylib", f"{obj}/math.o", error=reason)
                self.assertEqual(path.read_bytes(), b"previous")


if __name__ == "__main__":
    unittest.main()
