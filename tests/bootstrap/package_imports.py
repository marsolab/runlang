"""Compare native package resolution and executable behavior with Stage 0."""

import argparse
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
PREFIX = ROOT / "zig-out"
STAGE0 = None
STAGE1 = PREFIX / "bin/run"


class NativePackages(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app = self.root / "app"
        self.app.mkdir()

    def source(self, path, text):
        p = self.app / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def invoke(self, args, **kwargs):
        return subprocess.run(args, cwd=self.root, capture_output=True, timeout=60, **kwargs)

    def test_crlf_package_catalog(self):
        stdlib = self.root / "sdk/share/run/stdlib"
        stdlib.mkdir(parents=True)
        catalog = (ROOT / "src/library/packages.txt").read_bytes().replace(b"\r\n", b"\n")
        (stdlib / "packages.txt").write_bytes(catalog.replace(b"\n", b"\r\n"))
        self.source("main.run", 'package main\nuse "fmt"\npub fun main() { fmt.println(42) }\n')
        generated = self.root / "main.c"
        result = self.invoke([STAGE1, "build", "--runtime-prefix", self.root / "sdk",
                              "--emit-c-only", generated, self.app / "main.run"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"run_main__main", generated.read_bytes())

    def compare(self, source, *, expected=None, error=None, location=None):
        for compiler in ([STAGE0] if STAGE0 else []) + [STAGE1]:
            binary = self.root / compiler.name
            generated = binary.with_suffix(".c")
            binary.unlink(missing_ok=True)
            generated.unlink(missing_ok=True)
            opts = ["--runtime-prefix", PREFIX] if compiler == STAGE1 else []
            result = self.invoke([compiler, "build", *opts, "--emit-c", generated, "-o", binary, source])
            with self.subTest(compiler=compiler.name, source=source):
                if expected is not None:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    run = self.invoke([binary])
                    self.assertEqual((run.returncode, run.stdout, run.stderr), (0, expected, b""))
                else:
                    self.assertGreater(result.returncode, 0)
                    self.assertIn(location.encode(), result.stderr)
                    self.assertIn(error.encode(), result.stderr)
                    self.assertFalse(generated.exists())
                    self.assertFalse(binary.exists())

    def test_field_defaults_in_declaring_package(self):
        self.source("model/options.run", """package model
let seed = 41
pub type Options struct { pub value int = seed + 1, pub label string = "model" }
""")
        self.source("main.run", """package main
use "model"
use "fmt"
pub fun main() {
    seed := 7
    a := model.Options{}
    b := model.Options{value: seed}
    fmt.println(a.value, a.label, b.value, b.label)
}
""")
        binary = self.root / "defaults"
        result = self.invoke([STAGE1, "build", "--runtime-prefix", PREFIX, "-o", binary, self.app])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.invoke([binary], check=True).stdout, b"42 model 7 model\n")

    def test_imported_named_conversion(self):
        self.source("lib/unit.run", "package lib\npub type Size int")
        self.source("main.run", 'package main\nuse "lib"\nuse "fmt"\npub fun main() { fmt.println(int(lib.Size(7))) }')
        self.compare(self.app, expected=b"7\n")

    def test_transitive_and_explicit_entry(self):
        shutil.copytree(ROOT / "tests/e2e/packages/frontend", self.app, dirs_exist_ok=True)
        self.source("scanner/z_test.run", "malformed test source")
        self.compare(self.app, expected=b"9\n")
        self.source("main.run", 'package main\nuse "scanner"\nuse "fmt"\npub fun main() { fmt.println(scanner.count("run")) }')
        self.source("lexer.run", "malformed unrelated file")
        self.compare(self.app / "main.run", expected=b"6\n")
        dep = self.app / "source/count.run"
        before = dep.read_bytes()
        for flag in ("--emit-c", "-o"):
            self.assertGreater(self.invoke([STAGE1, "build", "--runtime-prefix", PREFIX, flag, dep, self.app / "main.run"]).returncode, 0)
            self.assertEqual(dep.read_bytes(), before)

    def models(self):
        for directory, value in (("one", 2), ("two", 5)):
            self.source(f"{directory}/model/z.run", f"""package model
pub type Token struct {{ pub value int }}
pub fun read() Token {{ return Token{{value: hidden()}} }}
fun hidden() int {{ return {value} }}
""")
            self.source(f"{directory}.run", f"""package main
use "{directory}/model"
fun {directory}() int {{
    token := model.read()
    var extra model.Token = model.Token{{value: 1}}
    return token.value + extra.value
}}
""")
        self.source("main.run", 'package main\nuse "fmt"\npub fun main() { fmt.println(one(), two()) }')

    def test_package_identity_and_file_scope(self):
        self.models()
        self.compare(self.app, expected=b"3 6\n")
        self.source("bad.run", "package main\nfun bad() { model.read() }")
        self.compare(self.app, error="model", location="bad.run")
        self.source("bad.run", 'package main\nuse "one/model"\nfun bad() { model.hidden() }')
        self.compare(self.app, error="private", location="bad.run")
        self.source("bad.run", 'package main\nuse "one/model"\nuse "two/model"')
        self.compare(self.app, error="duplicate definition", location="bad.run")
        self.source("bad.run", 'package main\nuse "one/model"\nfun bad() { model.unknown() }')
        self.compare(self.app, error="no member", location="bad.run")

    def test_private_fields_and_shadowed_import(self):
        self.source("item/model.run", """package item
pub type Box struct { hidden int }
pub fun box() Box { return Box{hidden: 3} }
pub fun value(b Box) int { return b.hidden }
""")
        self.source("main.run", """package main
use "fmt"
use "item"
pub fun main() {
    item := item.box()
    fmt.println(item.hidden)
}""")
        self.compare(self.app, error="private", location="main.run")
        p = self.app / "item/model.run"
        self.source("item/model.run", p.read_text().replace("{ hidden int", "{ pub hidden int"))
        self.compare(self.app, expected=b"3\n")
        self.source("main.run", 'package main\nuse "item"\npub fun main() { item.Box{hidden: 3} }')
        self.source("item/model.run", p.read_text().replace("{ pub hidden int", "{ hidden int"))
        self.compare(self.app, error="private", location="main.run")

    def test_cycle_invalid_path_mismatched_name_and_sorted_errors(self):
        self.source("main.run", 'package main\nuse "a"\npub fun main() {}')
        self.source("a/z.run", 'package a\nuse "b"')
        self.source("b/b.run", 'package b\nuse "a"')
        self.compare(self.app, error="import cycle", location="b.run")
        self.source("b/b.run", 'package b\nuse "../c"')
        self.compare(self.app, error="invalid local import path", location="b.run")
        self.source("b/b.run", "package wrong")
        self.compare(self.app, error="expected", location="b.run")
        self.source("a/a.run", 'package a\nuse "missing"')
        self.compare(self.app, error="cannot resolve import", location="a.run")

    def test_public_globals_and_package_initializer_order(self):
        self.source("a.run", """package main
use "fmt"
let initialized = startup()
fun startup() int { fmt.println("main")
    return 10 }
""")
        self.source("z.run", """package main
use "fmt"
use "model"
pub fun main() {
    model.bump()
    fmt.println(initialized, model.state)
}
""")
        self.source("model/a.run", """package model
use "fmt"
use "base"
pub var state = base.value + startup()
fun startup() int { fmt.println("model")
    return 2 }
pub fun bump() { state = state + 1 }
""")
        self.source("base/a.run", """package base
use "fmt"
pub let value = startup()
fun startup() int { fmt.println("base")
    return 3 }
""")
        self.compare(self.app, expected=b"base\nmodel\nmain\n10 6\n")

    def test_interface_names_and_signatures(self):
        self.source("lib/type.run", """package lib
pub type Reader interface { read(buf []byte) int }
pub fun identity(r Reader) Reader { return r }
""")
        self.source("main.run", """package main
use "fmt"
use "lib"
fun forward(r lib.Reader) lib.Reader { return lib.identity(r) }
pub fun main() { fmt.println(4) }
""")
        self.compare(self.app, expected=b"4\n")
        for declaration, fragment in (
            ("type Reader interface {}", "duplicate"),
            ("type Bad interface { x(a Unknown) int }", "Unknown"),
            ("type Bad interface { x() Missing }", "Missing"),
            ("type Bad interface { x(a int) int\nx(b int) int }", "duplicate"),
            ("type Bad interface { x(a int, a int) int }", "duplicate"),
            ("type Bad interface { x(a ...int, b int) int }", "variadic"),
        ):
            with self.subTest(declaration=declaration):
                self.source("lib/bad.run", "package lib\n" + declaration)
                result = self.invoke([STAGE1, "build", "--runtime-prefix", PREFIX, "-o", self.root / "bad", self.app])
                self.assertGreater(result.returncode, 0)
                self.assertIn(fragment.encode(), result.stderr)
                self.assertFalse((self.root / "bad").exists())

    def test_interface_implementation_signatures(self):
        self.source("item.run", """package main
type Reader interface { read(values ...int) int }
Item struct { implements (Reader)
    number int }
pub fun main() {}
""")
        self.source("method.run", "package main\nfun (i Item) read(values ...int) int { return i.number }")
        self.compare(self.app, expected=b"")
        self.source("method.run", "package main\nfun (i Item) read(values []int) int { return i.number }")
        self.compare(self.app, error="wrong signature", location="item.run")
        self.source("method.run", "package main")
        self.compare(self.app, error="missing method", location="item.run")

    def test_contextual_globals_and_cycles_through_methods(self):
        fixtures = ROOT / "tests/e2e/packages"
        self.compare(fixtures / "variant_globals", expected=b"model\n42\n")
        self.compare(fixtures / "method_global_cycle", error="initialization cycle", location="main.run")

    def test_installed_layout_and_source_priority(self):
        # Copy the installation out of the checkout. PATH and --runtime-prefix
        # should both select its catalog. A cataloged source package can have
        # multiple files, and its local namesake must not override those files.
        install = self.root / "installed"
        (install / "bin").mkdir(parents=True)
        shutil.copy(STAGE1, install / "bin/runc1")
        for name in ("lib", "include", "share"):
            shutil.copytree(PREFIX / name, install / name)
        stdlib = install / "share/run/stdlib"
        library = ROOT / "src/library"
        self.assertEqual((stdlib / "packages.txt").read_bytes(), (library / "packages.txt").read_bytes())

        def sources(folder):
            return {file.name for file in folder.glob("*.run") if not file.name.endswith("_test.run")}

        for path in (stdlib / "packages.txt").read_text().splitlines():
            if path.startswith("+"):
                pkg = Path(path[1:])
                files = sources(library / pkg)
                self.assertTrue(files, pkg)
                self.assertEqual(sources(stdlib / pkg), files, pkg)
                for file in files:
                    self.assertEqual((stdlib / pkg / file).read_bytes(), (library / pkg / file).read_bytes(), pkg / file)
        with (stdlib / "packages.txt").open("a") as manifest:
            manifest.write("+demo/model\n")
        self.models()
        shutil.copytree(self.app / "one/model", stdlib / "demo/model")
        (stdlib / "demo/model/a.run").write_text("package model\npub fun extra() int { return hidden() + 4 }")
        self.source("demo/model/a.run", "package model\npub fun extra() int { return 0 }")
        self.source("main.run", 'package main\nuse "fmt"\nuse "demo/model"\npub fun main() { fmt.println(model.extra()) }')
        env = dict(os.environ, PATH=str(install / "bin") + os.pathsep + os.environ["PATH"])
        for compiler, opts in (("runc1", []), (STAGE1, ["--runtime-prefix", install])):
            binary = self.root / "installed-program"
            result = self.invoke([compiler, "build", *opts, "-o", binary, self.app / "main.run"], env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.invoke([binary], check=True).stdout, b"6\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--stage1", type=Path, default=STAGE1)
    parser.add_argument("--stage0", type=Path, default=STAGE0)
    parser.add_argument("--runtime-prefix", type=Path, default=PREFIX)
    args, remaining = parser.parse_known_args()
    STAGE1 = args.stage1.resolve()
    STAGE0 = args.stage0.resolve() if args.stage0 else None
    PREFIX = args.runtime_prefix.resolve()
    unittest.main(argv=[sys.argv[0], *remaining])
