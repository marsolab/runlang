"""Check calls against SDK contracts in executable packages before lowering."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
RUN = Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run")).resolve()
PREFIX = Path(os.environ.get("RUN_RUNTIME_PREFIX", RUN.parent.parent)).resolve()


class NativeContractChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "main.run"
        self.obj = self.root / "program.o"
        self.prefix = PREFIX

    def use_contract_fixture(self):
        # Keep these negative cases independent of progress on real SDK APIs.
        self.prefix = self.root / "sdk"
        library = self.prefix / "share/run/stdlib"
        package = library / "probe"
        package.mkdir(parents=True)
        (library / "packages.txt").write_text("probe\n")
        (package / "probe.run").write_text("""package probe
pub Flags struct { count int }
pub fun newWithDescription(name string, description string) Flags { return Flags{count:0} }
pub fun (f @Flags) nArg() int { return f.count }
pub fun usage() {}
""")

    def cli(self, *args, error=None):
        result = subprocess.run(
            [RUN, *args, "--runtime-prefix", self.prefix, self.source],
            cwd=self.root, capture_output=True, text=True, timeout=90,
            env=dict(os.environ, PATH=""),
        )
        self.assertEqual(result.returncode, int(error is not None), (args, result.stderr))
        if error:
            self.assertIn(error, result.stderr)
            self.assertFalse(self.obj.exists())
        return result.stderr

    def rejected(self, line, member, reason=None):
        error = "unsupported external function in native code"
        for options in (("check", "--no-color"), ("build", "-c", "-o", self.obj)):
            text = self.cli(*options, error=error)
            self.assertIn(line, text)
            self.assertIn(member, text)
            if reason:
                self.assertIn(reason, text)

    def test_protected_call_scopes(self):
        self.source.write_text((ROOT / "tests/e2e/stdlib/protected_calls.run").read_text())
        binary = self.root / "protected"
        self.cli("build", "-o", binary)
        result = subprocess.run([binary], capture_output=True, text=True, timeout=15)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        frame = ["start", "inner", "outer", "last"]
        self.assertEqual(result.stdout.splitlines(), [
            *frame, "true 1", "first", "final", "false", "success", "true", *frame, "false"])
        unhandled = subprocess.run([binary, "unhandled"], capture_output=True, text=True, timeout=15)
        self.assertNotEqual(unhandled.returncode, 0)
        self.assertIn("outside", unhandled.stderr)
        for arg in ["1", "fun() int { return 1 }", "fun(arg int) {}"]:
            self.source.write_text("package main\npub fun main() { __builtin_runtime_protect(" + arg + ") }\n")
            self.cli("check", "--no-color", error="protect expects a fun() callback")

    def test_function_and_method(self):
        self.use_contract_fixture()
        # Each pair has the same function type. A shared signature does not
        # identify which declaration has a native body.
        self.source.write_text('''package main
use "probe"
fun same(a string, b string) probe.Flags { var value probe.Flags
    return value }
pub fun main() {
    same("app", "desc")
    probe.newWithDescription("app", "desc")
}
''')
        self.rejected("main.run:7:", "newWithDescription")
        self.source.write_text('''package main
use "probe"
fun zero() int { return 0 }
pub fun main() {
    var flags probe.Flags
    zero()
    flags.nArg()
}
''')
        self.rejected("main.run:7:", "nArg")

    def test_dynamic_view_ignores_unavailable_contract_methods(self):
        # Projects any to an interface shared with an unrelated SDK type.
        # Lowering its unchecked method bodies would reject a valid caller.
        self.use_contract_fixture()
        library = self.prefix / "share/run/stdlib"
        (library / "packages.txt").write_text("+view\nprobe\n")
        (library / "view").mkdir()
        (library / "view/view.run").write_text("""package view
pub type Closer interface { close() !void }
""")
        (library / "probe/probe.run").write_text("""package probe
use "view"
pub Handle struct { implements { view.Closer } }
fun unchecked() int { return 1 }
pub fun (h &Handle) close() !void { let n = unchecked() }
""")
        self.source.write_text("""package main
use "view"
use "probe"
Local struct { implements { view.Closer } }
fun (l &Local) close() !void {}
fun project(x any) view.Closer? { return x }
pub fun main() {
    var local Local
    switch project(&local) {
        .some(c) :: { c.close() },
        .null :: { panic("not a closer") },
    }
}
""")
        self.cli("build", "-c", "-o", self.obj)
        self.assertTrue(self.obj.is_file())

    def test_local_package_and_library_contract(self):
        self.use_contract_fixture()
        module = self.root / "utils"
        module.mkdir()
        source = module / "setup.run"
        source.write_text('''package utils
use "probe"
pub fun setup() {
    probe.usage()
}
''')
        self.source = source
        self.cli("check", "--no-color")
        self.source = self.root / "main.run"
        self.source.write_text('package main\nuse "utils"\npub fun main() { utils.setup() }\n')
        self.rejected("setup.run:4:", "usage")

    def test_argument_type_checked_first(self):
        self.use_contract_fixture()
        self.source.write_text('''package main
use "probe"
pub fun main() { probe.newWithDescription("app", 1) }
''')
        text = self.cli("check", "--no-color", error="argument 2 type mismatch")
        self.assertNotIn("unsupported external function", text)

    def test_sdk_calls_requiring_context(self):
        for package, expression, member, reason in (
            ("", 'errors.new("oops")', "new", "error union"),
        ):
            with self.subTest(package=package, expression=expression):
                use = f'use "{package}"' if package else ""
                self.source.write_text(f'''package main
{use}
pub fun main() {{
    var a = {expression}
}}
''')
                self.rejected("main.run:4:", member, reason)

    def test_unsafe_type_arguments(self):
        for expression, reason in (
            ("unsafe.alignof(0)", "expected a type name"),
            ("unsafe.sizeof(unknown)", "expected a type name"),
            ("unsafe.sizeof()", "wrong argument count"),
            ('unsafe.offsetof(Demo, "bad")', "has no field 'bad'"),
            ("unsafe.offsetof(Demo, name)", "requires a string literal"),
            ('unsafe.offsetof(int, "n")', "has no field"),
            ("unsafe.cast(&Demo, p)", "requires a scalar pointee"),
            ("unsafe.cast(false, p)", "expected a type name"),
            ("unsafe.ptr(@x)", "requires a mutable scalar"),
            ("unsafe.ptr(1)", "requires a mutable scalar"),
            ("unsafe.cast(@int, p)\n    a.* = 2", "cannot assign through read-only"),
            ("unsafe.slice(1, 5)", "expected unsafe.Pointer"),
            ("unsafe.cast(int, 5)", "expected unsafe.Pointer"),
        ):
            with self.subTest(expression=expression):
                self.source.write_text(f'''package main
use "unsafe"
Demo struct {{ n int }}
pub fun main() {{
    var x = 1
    let p = unsafe.ptr(&x)
    let name = "n"
    let a = {expression}
}}
''')
                self.cli("check", "--no-color", error=reason)
                self.cli("build", "-c", "-o", self.obj, error=reason)

    def test_result_context_and_simd(self):
        for use in ('use "errors"', ""):
            with self.subTest(import_errors=bool(use)):
                self.source.write_text(f'''package main
{use}
use "unsafe"
fun keep(x !int) !int {{ return x }}
fun fail(n int) !int {{
    var out !int = errors.new("init")
    if n == 0 {{ return .err(errors.new("explicit")) }}
    if n == 1 {{ return keep(errors.new("argument")) }}
    out = if n == 2 :: errors.new("conditional") else n
    return out
}}
pub fun main() {{
    fail(unsafe.alignof(v4f32))
    fail(unsafe.alignof(v8bool))
    fail(unsafe.alignof(int))
}}
''')
                self.cli("check", "--no-color")
                self.cli("build", "-c", "-o", self.obj)
                self.obj.unlink()

    def test_supported_calls_and_error_constructor(self):
        self.source.write_text('''package main
use "flag"
use "errors"
use "fmt"
use "os"
fun fail() !int { return errors.new("bad") }
pub fun main() {
    flags := flag.new("app")
    problem := errors.new("bad")
    fmt.println(len(flags.args()), os.hostTarget(), problem.message())
    switch fail() {
        .err(message) :: { fmt.println(message) },
        .ok(value) :: { fmt.println(value) },
    }
}
''')
        self.cli("check", "--no-color")
        self.cli("build", "-c", "-o", self.obj)
        self.assertTrue(self.obj.is_file())


if __name__ == "__main__":
    unittest.main()
