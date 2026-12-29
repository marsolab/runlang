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

    def cli(self, *args, error=None):
        result = subprocess.run(
            [RUN, *args, "--runtime-prefix", PREFIX, self.source],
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

    def test_function_and_method(self):
        # Each pair has the same function type. A shared signature does not
        # identify which declaration has a native body.
        self.source.write_text('''package main
use "flag"
fun same(a string, b string) flag.FlagSet { return flag.new(a) }
pub fun main() {
    same("app", "desc")
    flag.newWithDescription("app", "desc")
}
''')
        self.rejected("main.run:6:", "newWithDescription")
        self.source.write_text('''package main
use "flag"
fun zero() int { return 0 }
pub fun main() {
    flags := flag.new("app")
    zero()
    flags.nArg()
}
''')
        self.rejected("main.run:7:", "nArg")

    def test_local_package_and_library_contract(self):
        module = self.root / "utils"
        module.mkdir()
        source = module / "setup.run"
        source.write_text('''package utils
use "flag"
pub fun setup() {
    flag.usage()
}
''')
        self.source = source
        self.cli("check", "--no-color")
        self.source = self.root / "main.run"
        self.source.write_text('package main\nuse "utils"\npub fun main() { utils.setup() }\n')
        self.rejected("setup.run:4:", "usage")

    def test_argument_type_checked_first(self):
        self.source.write_text('''package main
use "flag"
pub fun main() { flag.newWithDescription("app", 1) }
''')
        text = self.cli("check", "--no-color", error="argument 2 type mismatch")
        self.assertNotIn("unsupported external function", text)

    def test_sdk_calls_requiring_context(self):
        for package, expression, member, reason in (
            ("errors", 'errors.new("oops")', "new", "error union"),
            ("", 'errors.new("oops")', "new", "error union"),
            ("unsafe", "unsafe.alignof(int)", "alignof", "SIMD type"),
            ("unsafe", "unsafe.alignof(0)", "alignof", "SIMD type"),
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
    fmt.println(len(flags.args()), os.hostTarget())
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
