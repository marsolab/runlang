"""Exercise parser recovery through the installed compiler and formatter."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
RUN = Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run")).resolve()


class FrontendLimits(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.source = self.directory / "example.run"

    def program(self, body):
        self.source.write_text("package main\npub fun main() {\n" + body + "\n}\n")

    def invoke(self, *args, statuses=(0,)):
        result = subprocess.run(
            [RUN, *args], cwd=self.directory, capture_output=True, text=True, timeout=15
        )
        self.assertIn(result.returncode, statuses, result.stderr)
        return result

    def test_long_string_literal(self):
        # Each repetition decodes to four bytes. Preserve the exact length
        # and the final multibyte character in both frontend paths.
        repeats = 100_000
        text = r"\n问" * repeats
        self.source.write_text(
            'package main\nuse "fmt"\npub fun main() {\n'
            f'    s := "{text}"\n'
            '    fmt.println(len(s), s[0], s[len(s)-1])\n}\n',
            encoding="utf-8",
        )
        self.invoke("check", self.source)
        dump = self.invoke("ir", "--no-color", self.source)
        self.assertIn("const_string", dump.stdout)
        self.assertEqual(dump.stderr, "")
        executable = self.directory / "literal.exe"
        self.invoke("build", "-o", executable, self.source)
        ran = subprocess.run([executable], capture_output=True, timeout=10, check=True)
        self.assertEqual(ran.stdout.splitlines(), [f"{4 * repeats} 10 174".encode()])
        self.assertEqual(ran.stderr, b"")

    def test_radix_and_exponent(self):
        for literal in ("1e", "1.5E+", "0x", "0b2", "0o89", "0x12g"):
            with self.subTest(literal=literal):
                self.program("value := " + literal)
                tokens = self.invoke("tokens", self.source).stdout
                self.assertIn("invalid | " + literal + "\n", tokens)
                error = self.invoke("check", self.source, statuses=(1,)).stderr
                self.assertIn("expected expression, found invalid token", error)
        self.program("value := 0x0A_Bc + 0o7 + 0B10\nscale := 1.5e-2")
        self.invoke("check", self.source)

    def test_array_bounds(self):
        for bound, length in (("0", 0), ("1_024", 1024), ("0x10", 16),
                              ("0b101", 5), ("0o12", 10), ("0xffffffff", 4294967295)):
            with self.subTest(bound=bound):
                self.program(f"var values [{bound}]int")
                ast = self.invoke("ast", self.source)
                self.assertEqual(ast.stderr, "")
                array, = (line for line in ast.stdout.splitlines() if "type_array" in line)
                self.assertTrue(array.endswith(f"rhs={length}"), array)
        for bound in ("4294967296", "0x100000000"):
            with self.subTest(bound=bound):
                self.program(f"var values [{bound}]int")
                diagnostic = self.invoke("build", "--emit-c-only", "out.c",
                                         self.source, statuses=(1,)).stderr
                self.assertIn("array length", diagnostic)
                self.assertFalse((self.directory / "out.c").exists())

    def test_bindings_and_loop_body(self):
        for statement in ("true := 42", "for true in 0..2 {}", "for k, true in [1, 2] {}"):
            with self.subTest(statement=statement):
                self.program(statement)
                index = self.source.read_bytes().index(b"true")
                error = self.invoke("check", self.source, statuses=(1,)).stderr
                self.assertIn(f"parse error at byte {index}: expected identifier", error)
        for literal in ("[1]", "[1]int{2}", "[[1], [2]]"):
            with self.subTest(literal=literal):
                self.program(f"for key, value in {literal} {{}}")
                self.invoke("check", self.source)
                ast = self.invoke("ast", self.source)
                self.assertEqual(ast.stderr, "")
                self.assertIn("for_in_stmt", ast.stdout)

    def test_nested_and_wide_programs(self):
        self.program("value := " + "(" * 48 + "1" + ")" * 48 +
                     "\nitems := [" + ", ".join(["value"] * 256) + "]")
        self.invoke("check", self.source)
        self.assertEqual(self.invoke("ast", self.source).stderr, "")
        self.program("value := " + "(" * 48 + "1" + ")" * 47)
        self.assertIn("expected ')'", self.invoke("check", self.source, statuses=(1,)).stderr)

    def test_nesting_diagnostic_and_recovery(self):
        # Exercise the shared stack budget just beyond its supported depth.
        depth = 140
        forms = [
            "value := " + "(" * depth + "1" + ")" * depth,
            "value := " + "not " * depth + "true",
            "var values " + "[]" * depth + "int",
            "if true {" * depth + "return" + "}" * depth,
            "value := " + "[" * depth + "1" + "]" * (depth - 1),
        ]
        for form in forms:
            with self.subTest(start=form[:20]):
                self.program(form)
                self.assertIn("parser stack limit", self.invoke("check", self.source, statuses=(1,)).stderr)
                snapshot = self.invoke("tool-snapshot", self.source).stdout.splitlines()
                self.assertEqual([s for s in snapshot if s.startswith("N ")], ["N root 0 0 0"])
                self.assertEqual(sum(s.startswith("E ") for s in snapshot), 1)
        original = self.source.read_bytes()
        # The formatter reports parse failure on stderr and preserves the file.
        self.assertIn("could not parse", self.invoke("fmt", self.source, statuses=(1,)).stderr)
        self.assertEqual(self.source.read_bytes(), original)

    def test_iteratively_parsed_chains_are_bounded_before_lowering(self):
        for expression in ("1+" * 4096 + "0", "x" + ".field" * 4096,
                           "f" + "()" * 4096, "x" + "[0]" * 4096):
            self.program("value := " + expression)
            for command in (("check",), ("ir",), ("build", "--emit-c-only", "out.c")):
                with self.subTest(command=command[0], expression=expression[:10]):
                    result = self.invoke(*command, self.source, statuses=(1,))
                    self.assertIn("expression stack limit", result.stderr)
                    self.assertIn("parse error at byte", result.stderr)
                    self.assertFalse((self.directory / "out.c").exists())
        self.program("value := " + "1+" * 80 + "1")
        self.invoke("check", self.source)

    def test_fmt_propagates_failures(self):
        self.program("broken :=")
        data = self.source.read_bytes()
        other = self.directory / "valid.run"
        other.write_text("package main\npub fun valid() {}\n")
        for args in ((self.directory,), ("--check", self.directory), (other, self.source)):
            result = self.invoke("fmt", *args, statuses=(1,))
            self.assertIn("could not parse", result.stderr)
            self.assertEqual(self.source.read_bytes(), data)
        for flags in ((), ("--check",)):
            self.invoke("fmt", *flags, self.directory / "missing.run", statuses=(1,))

    def test_package_offset_on_depth_error(self):
        (self.directory / "a.run").write_text("package main\npub fun main() {}\n")
        part = self.directory / "b.run"
        part.write_text("package main\nfun f() int { return " + "(" * 140 + "1" + ")" * 140 + " }\n")
        standalone = self.invoke("check", part, statuses=(1,)).stderr
        package = self.invoke("check", self.directory, statuses=(1,)).stderr
        self.assertIn("parser stack limit", standalone)
        self.assertEqual(standalone, package)


if __name__ == "__main__":
    unittest.main()
