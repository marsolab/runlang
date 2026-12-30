"""Run after zig build with Zig on PATH."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
COMPILER = Path(os.environ.get("RUN_COMPILER", HERE.parents[1] / "zig-out/bin/run"))


class LocalPackages(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pkg = self.root / "stage1"
        shutil.copytree(HERE / "packages/frontend", self.pkg)

    def cli(self, *args, success=True):
        result = subprocess.run(
            [COMPILER, *args], cwd=self.root, capture_output=True, text=True
        )
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        return result

    def error(self, message, location):
        result = self.cli("check", "--no-color", "stage1", success=False)
        self.assertIn(message, result.stderr)
        self.assertIn(location, result.stderr)
        return result.stderr

    def test_directory_and_debug_build(self):
        (self.pkg / "broken_test.run").write_text("skip this test file")
        self.cli("check", "stage1")
        self.cli("build", "-g", "--emit-c", "out.c", "-o", "runc1", "stage1")
        self.assertEqual(subprocess.check_output([self.root / "runc1"]), b"9\n")
        self.assertIn('#line 4 "stage1/scanner/count.run"', (self.root / "out.c").read_text())
        self.assertEqual(self.cli("run", "stage1").stdout, "9\n")

    def test_private_sibling_type_and_shadowed_import(self):
        (self.pkg / "token.run").write_text(
            "package main\ntype Token struct { count int }\n"
            "fun token(n int) Token { return Token{count: n} }\n"
        )
        (self.pkg / "main.run").write_text(
            'package main\nuse "scanner"\nuse "fmt"\npub fun main() {\n'
            '    scanner := token(score("run"))\n'
            '    fmt.println("scanner.count", scanner.count)\n}\n'
        )
        self.assertEqual(self.cli("run", "stage1").stdout, "scanner.count 9\n")

    def test_file_selects_only_entry_and_imports(self):
        (self.pkg / "main.run").write_text(
            'package main\nuse "scanner"\nuse "fmt"\npub fun main() { fmt.println(scanner.count("run")) }'
        )
        (self.pkg / "lexer.run").write_text("an unrelated program")
        self.assertEqual(self.cli("run", "stage1/main.run").stdout, "6\n")

    def test_package_boundaries(self):
        lexer = self.pkg / "lexer.run"
        source = lexer.read_text()
        for replacement, message in [
            ("scanner.twice(input)", "'scanner.twice' is private"),
            ("scanner.missing(input)", "package 'scanner' has no member 'missing'"),
            ("scanner.count(1)", "argument 1 type mismatch"),
            ("twice(input)", "undefined reference to 'twice'"),
            ("scanner.count()", "function expects 1 argument(s)"),
        ]:
            with self.subTest(replacement=replacement):
                lexer.write_text(source.replace("scanner.count(input)", replacement))
                self.error(message, "stage1/lexer.run:7:")
        lexer.write_text(source.replace('use "scanner"', 'use "missing/scanner"'))
        self.error("cannot resolve import 'missing/scanner'", "stage1/lexer.run:3:5")

    def test_module_globals_across_packages(self):
        for package, value in [("scanner", 20), ("source", 30)]:
            (self.pkg / package / "state.run").write_text(
                f"package {package}\npub var state = seed\nlet seed = {value}\n"
                "pub fun increment() { state = state + 1 }\n"
            )
        (self.pkg / "main.run").write_text(
            'package main\nuse "scanner"\nuse "source"\nuse "fmt"\n'
            'let state = scanner.state + source.state\n'
            'pub fun main() {\n    source.state = 1\n    scanner.increment()\n'
            '    fmt.println(state, scanner.state, source.state)\n}\n'
        )
        self.assertEqual(self.cli("run", "stage1").stdout, "50 21 1\n")

    def test_initializer_order_across_files_and_methods(self):
        (self.pkg / "scanner/startup.run").write_text(
            'package scanner\nuse "fmt"\nlet initialized = startup()\n'
            'fun startup() int { fmt.println("scanner")\n    return 1 }\n'
        )
        (self.pkg / "main.run").write_text(
            'package main\nuse "fmt"\nuse "scanner"\n'
            'type Settings struct { offset int }\n'
            'let result = settings.value()\nlet settings = Settings{offset: 2}\n'
            'fun (s @Settings) value() int { return s.offset + base }\n'
            'pub fun main() { fmt.println(result) }\n'
        )
        (self.pkg / "vars.run").write_text(
            'package main\nuse "fmt"\nlet base = startup()\n'
            'fun startup() int { fmt.println("main")\n    return 40 }\n'
        )
        self.assertEqual(self.cli("run", "stage1").stdout, "scanner\nmain\n42\n")

    def test_module_global_errors(self):
        path = self.pkg / "main.run"
        (self.pkg / "scanner/state.run").write_text(
            "package scanner\npub let limit = 7\nlet hidden = 3\n"
        )
        for declaration, body, message in [
            ("let n = read()\nfun read() int { return n }", "", "initialization cycle"),
            ("let n = m\nlet m = n", "", "initialization cycle"),
            ("let n = missing", "", "undefined reference to 'missing'"),
            ("var n int = true", "", "type mismatch"),
            ("var n", "", "requires a value type"),
            ("var n int = initialize()\nfun initialize() {}", "", "requires a value type"),
            ("", "scanner.limit()", "module variable is not callable"),
            ("", "let ptr = &scanner.limit", "cannot take mutable address"),
            ("", "scanner.limit = 3", "cannot assign to immutable variable 'limit'"),
            ("let n = scanner.hidden", "", "'scanner.hidden' is private"),
        ]:
            with self.subTest(message=message, declaration=declaration):
                path.write_text(f'package main\nuse "scanner"\n{declaration}\npub fun main() {{ {body} }}\n')
                self.error(message, "stage1/main.run:")

    def test_utf8_module_globals(self):
        # Exercise the shipped source through the local-package loader.
        codec = self.pkg / "text/utf8"
        codec.mkdir(parents=True)
        shutil.copy(HERE.parents[1] / "src/library/unicode/utf8/utf8.run", codec)
        (self.pkg / "main.run").write_text(
            'package main\nuse "text/utf8"\nuse "fmt"\npub fun main() {\n'
            '    fmt.println(utf8.runeError, utf8.runeSelf, utf8.utfMax)\n'
            '    let decoded = utf8.decodeString("😀")\n'
            '    fmt.println(decoded.rune, decoded.size, utf8.runeCountString("é😀"))\n'
            '    var invalid []byte = "abc"\n'
            '    invalid[0] = 224\n    invalid[1] = 128\n    invalid[2] = 128\n'
            '    fmt.println(utf8.runeCount(invalid))\n}\n'
        )
        self.cli("build", "--no-dce", "--emit-c", "utf8.c", "-o", "utf8", "stage1")
        self.assertEqual(subprocess.check_output([self.root / "utf8"]), b"65533 128 4\n128512 4 2\n3\n")

    def test_large_invalid_call_reports_arity(self):
        args = ", ".join("0" for _ in range(65))
        (self.pkg / "main.run").write_text(
            f'package main\nuse "scanner"\npub fun main() {{ scanner.count({args}) }}'
        )
        self.error("function expects 1 argument(s), got 65", "stage1/main.run:3:")

    def test_switch_pattern_checks_visibility(self):
        (self.pkg / "main.run").write_text(
            'package main\nuse "scanner"\npub fun main() {\n    switch 4 {\n'
            '        scanner.twice("hi") :: {}\n    }\n}\n'
        )
        self.error("'scanner.twice' is private", "stage1/main.run:5:")

    def test_switch_pattern_from_package_constant(self):
        (self.pkg / "scanner/kinds.run").write_text(
            "package scanner\npub let digit = 4\nlet secret = 5\n"
        )
        entry = self.pkg / "main.run"
        entry.write_text(
            'package main\nuse "scanner"\nuse "fmt"\n'
            'pub fun main() {\n    switch 4 {\n'
            '        scanner.digit :: { fmt.println(42) }\n'
            '        _ :: { fmt.println(0) }\n    }\n}\n'
        )
        for flags in ([], ["--backend=native"]):
            self.cli("build", *flags, "-o", "pattern", "stage1")
            self.assertEqual(subprocess.check_output([self.root / "pattern"]), b"42\n")
        entry.write_text(entry.read_text().replace("scanner.digit", "scanner.secret"))
        self.error("'scanner.secret' is private", "stage1/main.run:6:")

    def test_switch_selector_diagnostics_across_commands(self):
        for subject, pattern, reason in [
            ("4", '1, scanner.twice("hi")', "'scanner.twice' is private"),
            ("4", "scanner.missing", "package 'scanner' has no member 'missing'"),
            ("4", 'scanner.count("hi")', "expected literal switch pattern"),
            ("value", 'scanner.twice("hi")', "'scanner.twice' is private"),
        ]:
            (self.pkg / "main.run").write_text(
                'package main\nuse "scanner"\npub fun main() {\n    var value int? = 4\n'
                f'    switch {subject} {{ {pattern} :: {{}}, _ :: {{}} }}\n}}\n'
            )
            for args in (("check",), ("ir",), ("build", "--emit-c-only", "out.c")):
                with self.subTest(subject=subject, pattern=pattern, command=args[0]):
                    result = self.cli(*args, "--no-color", "stage1", success=False)
                    self.assertIn(reason, result.stderr)
                    self.assertFalse((self.root / "out.c").exists())

    def test_file_scoped_imports_and_cycles(self):
        lexer = self.pkg / "lexer.run"
        lexer.write_text(lexer.read_text().replace('use "source"', ''))
        self.error("undefined reference to 'source'", "stage1/lexer.run:7:")
        source = self.pkg / "source/count.run"
        source.write_text(source.read_text().replace("package source", 'package source\nuse "scanner"'))
        self.error("import cycle", "stage1/source/count.run:2:5")

    def test_duplicate_and_mismatched_packages(self):
        path = self.pkg / "other.run"
        path.write_text("package main\nfun score() {}\n")
        err = self.error("duplicate definition of 'score'", "stage1/other.run:2:5")
        self.assertIn("stage1/lexer.run:6:", err)
        path.write_text("package wrong\n")
        self.error("expected package 'main', found 'wrong'", "stage1/other.run:1:9")

    def test_imported_source_errors(self):
        path = self.pkg / "scanner/twice.run"
        path.write_text("package scanner\nfun twice(input string) int { return missing() }")
        self.error("undefined reference to 'missing'", "stage1/scanner/twice.run:2:")
        path.write_text("package scanner\nfun twice(\n")
        self.error("expected", "stage1/scanner/twice.run:")

    def test_unknown_types_in_signatures(self):
        path = self.pkg / "scanner/count.run"
        path.write_text("package scanner\npub fun count(input Unknown) int { return 1 }\n")
        self.error("undefined type 'Unknown'", "stage1/scanner/count.run:2:")
        path.write_text("package scanner\npub fun count(input string) int { return 1 }\n")
        (self.pkg / "main.run").write_text(
            'package main\nuse "scanner"\nfun read(value scanner.Token) {}\npub fun main() {}'
        )
        self.error("package 'scanner' has no member 'Token'", "stage1/main.run:3:")

    def test_stdlib_variadic_sources(self):
        stdlib = HERE.parents[1] / "src/library"
        self.cli("check", stdlib / "io/io.run")
        self.cli("build", "-c", "-o", "path.o", stdlib / "path/path.run")
        self.assertGreater((self.root / "path.o").stat().st_size, 0)

    def test_imported_nominal_types(self):
        shutil.copytree(HERE / "packages/types", self.root / "types")
        self.assertEqual(self.cli("run", "types").stdout, "9 14 9 11\n3\n")

    def test_imported_callbacks(self):
        shutil.copytree(HERE / "packages/types", self.root / "types")
        (self.root / "types/right/model/callback.run").write_text(
            "package model\npub type Make = fun() Token\n"
        )
        main = self.root / "types/main.run"
        main.write_text(
            'package main\nuse "right/model"\nuse "fmt"\n'
            'let factory model.Make = other\n'
            'pub fun main() { fmt.println(factory().score()) }\n'
        )
        self.assertEqual(self.cli("run", "types").stdout, "14\n")

    def test_imported_sort_source_and_sibling_interface(self):
        # A nested path selects the real Run source via the local loader.
        directory = self.root / "app/vendor/sort"
        directory.mkdir(parents=True)
        shutil.copy(HERE.parents[1] / "src/library/sort/sort.run", directory)
        (directory / "identity.run").write_text(
            "package sort\npub fun identity(value Less) Less { return value }\n"
        )
        (self.root / "app/main.run").write_text(
            'package main\nuse "vendor/sort"\nuse "fmt"\n'
            'fun compare(value sort.Less) sort.Less { return sort.identity(value) }\n'
            'pub fun main() {\n    data := alloc([]int, 0)\n'
            '    data = append(data, 8)\n    data = append(data, 2)\n'
            '    sort.ints(data)\n    fmt.println(data[0], data[1])\n}\n'
        )
        self.assertEqual(self.cli("run", "app").stdout, "2 8\n")

    def test_csv_nullable_records(self):
        # Exercise a local reader returning one byte per call. Blank lines are
        # skipped, while an explicitly quoted empty field is a real record.
        app = self.root / "app"
        (app / "csv").mkdir(parents=True)
        (app / "stream/io").mkdir(parents=True)
        csv = (HERE.parents[1] / "src/library/encoding/csv/csv.run").read_text()
        (app / "csv/csv.run").write_text(csv.replace('use "io"', 'use "stream/io"'))
        (app / "stream/io/io.run").write_text("""package io
pub type Reader struct { pub data string, offset int = 0 }
pub type Writer struct {}
pub fun (r &Reader) read(buf []byte) !int {
    if r.offset == len(r.data) { return 0 }
    buf[0] = r.data[r.offset]
    r.offset = r.offset + 1
    return 1
}
pub fun (w &Writer) write(buf []byte) !int { return len(buf) }
""")
        (app / "main.run").write_text(r'''package main
use "csv"
use "stream/io"
use "fmt"

fun read() !void {
    var reader = csv.newReader(io.Reader{data: "\n\"\"\nfirst,second\r\nlast"})
    for row in try reader.readAll() {
        fmt.println(len(row))
        for field in row { fmt.println(field) }
    }
    switch try reader.read() {
        .some(fields) :: fmt.println("unexpected record"),
        .null :: fmt.println("eof"),
    }
}
pub fun main() {
    switch read() {
        .ok :: {},
        .err(e) :: fmt.println(e),
    }
}
''')
        expected = "1\n\n2\nfirst\nsecond\n1\nlast\neof\n"
        self.assertEqual(self.cli("run", "app").stdout, expected)
        native = self.root / ("csv-native.exe" if os.name == "nt" else "csv-native")
        self.cli("build", "--backend=native", "-o", native, "app")
        self.assertEqual(subprocess.check_output([native]).decode(), expected)

    def test_time_duration_conversions(self):
        directory = self.root / "app/vendor/time"
        directory.mkdir(parents=True)
        shutil.copy(HERE.parents[1] / "src/library/time/time.run", directory)
        (self.root / "app/main.run").write_text(
            'package main\nuse "vendor/time"\nuse "fmt"\n'
            'pub fun main() {\n'
            '    a := time.unix(1, 10)\n    b := time.unix(2, 15)\n'
            '    elapsed := a.sub(b)\n    fmt.println(int(elapsed))\n'
            '    fmt.println(int(time.Duration(42)))\n}\n'
        )
        self.assertEqual(self.cli("run", "app").stdout, "-1000000005\n42\n")

    def test_imported_type_boundaries(self):
        directory = self.root / "types"
        shutil.copytree(HERE / "packages/types", directory)
        for package, source, message in [
            ("left/model", "fun bad(value model.Secret) {}", "'model.Secret' is private"),
            ("left/model", "fun bad() { model.Secret{value: 0} }", "'model.Secret' is private"),
            ("left/model", "fun bad(value model.Token) { value.internal() }", "'Token.internal' is private"),
            ("left/model", "fun bad() { envelope(other()) }", "expected 'left/model.Token', got 'right/model.Token'"),
            ("left/model", "fun bad() fun() model.Token { return other }", "return type mismatch"),
            ("left/model", "fun bad() { other().detail }", "'Token.detail' is private"),
            ("right/model", "fun bad() model.Token { return .{detail: 0} }", "'Token.detail' is private"),
            ("right/model", "fun bad() { model.Token{detail: 0} }", "'Token.detail' is private"),
            ("left/model", "fun bad(list []model.Token) { for t in list { t.internal() } }", "'Token.internal' is private"),
            ("left/model", "fun bad(value model.Token.Missing) {}", "unexpected selector after qualified type"),
            ("left/model", "fun bad() { model.Token() }", "type conversion expects exactly one argument"),
            ("right/model", "fun bad(value model.make) {}", "'model.make' is not a type"),
            ("left/model", "fun (value model.Token) bad() {}", "receiver must name a type in the declaring package"),
            ("left/model", "type Bad struct { field Bad }", "recursive by-value type 'Bad'"),
        ]:
            with self.subTest(source=source):
                (directory / "bad.run").write_text(f'package main\nuse "{package}"\n{source}\n')
                result = self.cli("check", "--no-color", "types", success=False)
                self.assertIn(message, result.stderr)
                self.assertIn("types/bad.run:3:", result.stderr)

    def test_outputs_cannot_overwrite_dependencies(self):
        path = self.pkg / "source/count.run"
        before = path.read_bytes()
        for flag in ("--emit-c", "-o"):
            with self.subTest(flag=flag):
                result = self.cli("build", flag, path, "stage1", success=False)
                self.assertIn("collides", result.stderr)
                self.assertEqual(path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
