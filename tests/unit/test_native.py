"""Observable code generation, optimization and first-party CLI behavior."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
COMPILER = Path(os.environ.get("RUN_COMPILER", HERE.parents[1] / "zig-out/bin/run")).resolve()


class CompilerBehavior(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)

    def cli(self, *args, code=0):
        result = subprocess.run([COMPILER, *args], cwd=self.work, capture_output=True, timeout=120)
        self.assertEqual(result.returncode, code, result.stderr)
        return result

    def executable(self, source, expected):
        self.cli("build", "-o", "program", "--emit-c", "output.c", HERE / source)
        result = subprocess.run([self.work / "program"], cwd=self.work, capture_output=True, timeout=30)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, b""))
        return (self.work / "output.c").read_text()

    def test_sdk_initialization_and_variant_comparisons(self):
        source = self.work / "main.run"
        source.write_text("""package main
use "fmt"
use "hash/fnv"
use "math/rand"
use "encoding/proto"
type Pair struct {
    left int
    right int = 42
}
pub fun main() {
    pair := Pair{}
    digest := fnv.new128a()
    kind := proto.WireType.fixed64
    fmt.println(pair.left, pair.right, kind == .fixed64, kind != .varint)
    fmt.println(digest.size(), len(digest.sum([]byte{})), rand.int_n(1))
}
""")
        self.executable(source, b"0 42 true true\n16 16 0\n")
        source.write_text(source.read_text().replace("Pair{}", "Pair{right: 11}"))
        self.cli("build", "--emit-c-only", "bad.c", source, code=1)
        self.assertFalse((self.work / "bad.c").exists())

    def test_switch_coverage_and_qualified_variants(self):
        model = self.work / "model"
        model.mkdir()
        (model / "state.run").write_text("package model\npub type State = .empty | .value(int)\n")
        source = self.work / "main.run"
        source.write_text("""package main
use "model"
use "fmt"
fun display(s @model.State) int {
    switch s {
        model.State.empty :: { return 10 },
        model.State.value(v) :: { return v + 1 },
    }
}
fun ignored(s model.State) int {
    switch s {
        .empty :: { return 0 },
        .value(_) :: { return 8 },
    }
}
pub fun main() {
    a := model.State.empty
    b := model.State.value(31)
    fmt.println(display(@a), display(@b), ignored(b))
}
""")
        self.cli("check", source)
        ir = self.cli("ir", "--no-color", source)
        self.assertIn(b"gen_ref_deref", ir.stdout)
        self.assertIn(b"local_field_get", ir.stdout)
        result = self.cli("run", source)
        self.assertEqual((result.stdout, result.stderr), (b"10 32 8\n", b""))

    def test_qualified_type_diagnostics(self):
        source = self.work / "types.run"
        output = self.work / "types.c"
        prefix = self.work / "sdk"
        library = prefix / "share" / "run" / "stdlib"
        (library / "clock").mkdir(parents=True)
        (library / "packages.txt").write_text("clock\n")
        (library / "clock" / "types.run").write_text(
            "package clock\npub type Instant struct { pub sec int }\ntype Local = int\n"
        )
        (library / "clock" / "api.run").write_text("package clock\npub fun now() int { return 0 }\n")
        for name, reason in [
            ("clock.Instant", "unsupported native type 'clock.Instant'"),
            ("clock.Local", "'clock.Local' is private"),
            ("clock.now", "'clock.now' is not a type"),
            ("clock.Absent", "package 'clock' has no member 'Absent'"),
            ("phantom.Nothing", "undefined type 'phantom.Nothing'"),
        ]:
            source.write_text('package main\nuse "clock"\n'
                              f'pub fun main() {{ var instant {name} }}\n')
            for command in (("check", "--no-color"), ("build", "--emit-c-only", output), ("ir", "--no-color")):
                with self.subTest(command=command[0], name=name):
                    if command[0] == "check" and name == "clock.Instant":
                        self.cli(*command, "--runtime-prefix", prefix, source)
                        continue
                    result = self.cli(*command, "--runtime-prefix", prefix, source, code=1)
                    self.assertIn(reason.encode(), result.stderr)
                    self.assertEqual(result.stdout, b"")
                    self.assertFalse(output.exists())

    def test_collection_diagnostics_before_lowering(self):
        source = self.work / "collections.run"
        for statement, token, reason in [
            ("m := alloc(map[bool]int)", "bool", "unsupported map key type 'bool'"),
            ("var m map[string]map[f64]int", "f64", "unsupported map key type 'f64'"),
            ("m := alloc(map[int]&int)", "&int", "unsupported map value type '&int'"),
            ("var m []map[any]@int", "@int", "unsupported map value type '@int'"),
            ("m := alloc(map[int]int, allocator: \"hello\")", '"hello"', "unsupported allocator"),
            ("c := alloc(chan[int], 2, allocator: 123)", "123", "unsupported allocator"),
            ("s := alloc([]byte, allocator: false)", "false", "unsupported allocator"),
            ("a := alloc([3]int, allocator: 7)", "7", "unsupported allocator"),
            ("a := alloc([3]int, 8)", "8", "fixed array allocation has a declared length"),
        ]:
            source.write_text(f"package main\npub fun main() {{\n    {statement}\n}}\n")
            with self.subTest(statement=statement):
                result = self.cli("check", "--no-color", source, code=1)
                self.assertIn(reason.encode(), result.stderr)
                self.assertIn(f"collections.run:3:{5 + statement.index(token)}\n".encode(), result.stderr)
                self.assertEqual(result.stdout, b"")
                result = self.cli("build", "-c", "-o", "invalid.o", source, code=1)
                self.assertIn(reason.encode(), result.stderr)
                self.assertFalse((self.work / "invalid.o").exists())

    def test_map_declarations_and_allocation_arguments(self):
        source = self.work / "types.run"
        for declaration, reason in [
            ("type Item struct { table map[bool]int }", "unsupported map key type 'bool'"),
            ("fun read(m map[int]@int) {}", "unsupported map value type '@int'"),
            ("type Ref &int\ntype Link Ref\nvar m map[int]Link", "unsupported map value type 'Link'"),
            ("var m = alloc(map[Missing]int)", "undefined type 'Missing'"),
            ("var s = alloc([]byte, allocator: absent)", "undefined reference to 'absent'"),
            ('var c = alloc(chan[int], "oops")', "allocation capacity must be an integer"),
        ]:
            source.write_text(f"package main\n{declaration}\npub fun main() {{}}\n")
            with self.subTest(declaration=declaration):
                result = self.cli("check", "--no-color", source, code=1)
                self.assertIn(reason.encode(), result.stderr)

        source.write_text("""package main
pub fun main() {
    counts := alloc(map[string]int, 4)
    counts["key"] = 42
    nested := alloc(map[int]map[any][]int)
    buffer := alloc([3]int)
    queue := alloc(chan[int], 2)
}
""")
        self.cli("check", "--no-color", source)
        self.cli("build", "-c", "-o", "valid.o", source)
        self.assertTrue((self.work / "valid.o").is_file())

    def test_format_dispatch_round_trip(self):
        src = self.work / "operations.run"
        src.write_text("""package main
use "fmt"
type Op interface { eval(n int) int }
type Add struct { implements(Op)
    delta int }
type Scale int { implements(Op) }
fun (a Add) eval(n int) int { return n + a.delta }
fun (s @Scale) eval(n int) int { return n * int(s) }
fun useOp(op Op,n int) int { return op.eval(n) }
pub fun main() { fmt.println(useOp(Add{delta:2},40),useOp(Scale(2),21)) }
""")
        self.cli("fmt", src)
        self.cli("fmt", "--check", src)
        self.cli("check", "--no-color", src)
        self.assertEqual(self.cli("run", src).stdout, b"42 42\n")

    def test_interface_boundaries(self):
        src = self.work / "packet.run"
        output = self.work / "packet.c"
        prelude = """package main
use "io"
type Packet struct { reader io.Reader }
type Local interface { count() int }
fun consume(p Packet) {}
pub fun main() {
    var p Packet
"""
        for stmt, reason, valid in [
            ("var c = alloc(chan[Packet], 1)\n c <- p", "sending a value without a safe cross-task copy", False),
            ("run consume(p)", "spawning with a value without a safe cross-task copy", False),
            ("p.reader.unknown()", "type 'io.Reader' has no field 'unknown'", False),
            ("p.reader.read(alloc([]byte, 4))", None, True),
            ("var x Local\n x.count()", None, True),
        ]:
            src.write_text(prelude + stmt + "\n}\n")
            for command in (("check", "--no-color"), ("build", "--emit-c-only", output), ("ir", "--no-color")):
                with self.subTest(command=command[0], statement=stmt):
                    output.unlink(missing_ok=True)
                    if valid:
                        result = self.cli(*command, src)
                        if command[0] == "build":
                            self.assertIn(b"run_interface_check", output.read_bytes())
                        if command[0] == "ir":
                            self.assertIn(b"interface_call", result.stdout)
                        continue
                    result = self.cli(*command, src, code=1)
                    self.assertIn(reason.encode(), result.stderr)
                    self.assertEqual(result.stdout, b"")
                    self.assertFalse(output.exists())

    def test_check_build_ir_reject_invalid_programs(self):
        src = self.work / "input.run"
        generated = self.work / "out.c"
        prelude = "package main\ntype State = .empty | .value(int)\ntype Other = .empty | .value(int)\n"
        cases = [
            ("pub fun main(x int) {}", "expected pub fun main()"),
            ("pub fun main() int { return 1 }", "expected pub fun main()"),
            ('pub fun main() { s := "abcd"[1.5..] }', "range bound must be an integer"),
            ("pub fun main() { for i in 0..2.5 {} }", "range bound must be an integer"),
            ("pub fun main() { for i, j in 1..2 {} }", "expected one binding"),
            ("pub fun main() { s := State.value }", "variant .value requires data"),
            ("pub fun main() { s := State.value(1, 2) }", "wrong variant arity"),
        ]
        for pattern, error in [
            (".empty(x)", "invalid payload binding"),
            (".value(2)", "invalid payload binding"),
            ("State.value", "carries data"),
            ("Other.empty", "does not belong"),
            (".empty :: {}, State.empty", "duplicate variant"),
            (".empty :: {}, .value(v) :: {}, _", "unreachable switch arm"),
        ]:
            cases.append(("pub fun main() { var s State = .empty\n"
                          "switch s { " + pattern + " :: {}, _ :: {} } }", error))
        for program, error in cases:
            src.write_text(prelude + program + "\n")
            for command in (("check", "--no-color"), ("build", "--emit-c-only", generated), ("ir", "--no-color")):
                with self.subTest(command=command[0], program=program):
                    result = self.cli(*command, src, code=1)
                    self.assertIn(error.encode(), result.stderr)
                    self.assertEqual(result.stdout, b"")
                    self.assertFalse(generated.exists())

    def test_optimizer(self):
        self.executable("optimizer.run", b"10 20\n-9223372036854775808\n5 7 20 3 1 -42\n"
                        b"false true false true false\ntrue false true false false\n")
        ir = self.cli("ir", "--no-color", HERE / "optimizer.run")
        self.assertNotIn(b"fn run_main__hidden", ir.stdout)
        self.assertIn(b"unused function 'hidden'", ir.stderr)
        for name in (b"twice", b"forward", b"main"):
            self.assertIn(b"fn run_main__" + name, ir.stdout)
        self.assertIn(b"fn run_main__hidden", self.cli("ir", "--no-dce", HERE / "optimizer.run").stdout)
        self.assertIn(b"const_int 10 0", ir.stdout)
        self.assertNotIn(b"br_cond", ir.stdout)

    def test_folding_zero_divisors(self):
        source = self.work / "invalid.run"
        for operator in ("/", "%"):
            with self.subTest(operator=operator):
                source.write_text(f'package main\nuse "fmt"\npub fun main() {{ fmt.println(7 {operator} 0) }}')
                result = self.cli("build", "--no-color", "--emit-c", "out.c", "-o", "app", source, code=1)
                self.assertIn(b"zero", result.stderr)
                self.assertFalse((self.work / "out.c").exists())
                self.assertFalse((self.work / "app").exists())

    def test_simd(self):
        self.executable("simd.run", b"110 9\n")

    def test_simd_intrinsics(self):
        self.executable("simd_intrinsics.run", b"20 4 2 4 2\n12 2 1 12 3\n16 3 2\n20\n2.25 true true\n")

    def test_missing_arguments(self):
        for args, diagnosis in [
            ([], b"usage: run"),
            *(([command], b"no input file") for command in ("tokens", "ast", "build", "run", "ir", "check")),
            *(([command], b"no input file or directory") for command in ("fmt", "test")),
            *((["build", option], b"missing path for " + option.encode()) for option in ("-o", "--emit-c")),
        ]:
            with self.subTest(args=args):
                result = self.cli(*args, code=1)
                self.assertIn(diagnosis, result.stderr.lower())
                self.assertEqual(result.stdout, b"")
                self.assertEqual(list(self.work.iterdir()), [])

    def test_project_scaffolding(self):
        self.cli("init", "sample")
        project = self.work / "sample"
        for entry in ("cmd", "pkg", "lib"):
            self.assertTrue((project / entry).is_dir())
        source = project / "cmd/main.run"
        self.assertIn("package main", source.read_text())
        self.assertIn("Hello from sample!", source.read_text())
        self.assertIn("# sample", (project / "README.md").read_text())
        for field in ("[package]", 'name = "sample"', 'version = "0.1.0"', 'run-version = "0.1.0"'):
            self.assertIn(field, (project / "run.toml").read_text())
        source.write_text("// keep my changes")
        self.cli("init", "sample", code=1)
        self.assertEqual(source.read_text(), "// keep my changes")
        self.cli("init", "sample", "--force")
        self.assertIn("Hello from sample!", source.read_text())

    def test_native_test_tempdir_lifetime(self):
        source = self.work / "folder_test.run"
        source.write_text("""package sample
use "fmt"
use "os"
use "testing"
test "folder" (t) {
    let folder = t.tempDir()
    try os.writeFile(folder + "/marker", "data")
    fmt.println("sandbox", folder)
}
""")
        result = self.cli("test", "--verbose", source)
        locations = [line[8:] for line in result.stdout.decode().splitlines() if line.startswith("sandbox ")]
        self.assertEqual(len(locations), 1, result.stdout)
        self.assertFalse((self.work / locations[0]).exists())

    def test_test_discovery(self):
        source = self.work / "sample_test.run"
        source.write_text("package sample\nfun test_add() {}\npub fun test_sub() {}\nfun helper() {}")
        for opts, names in (([], ("test_add", "test_sub")), (["--filter", "add"], ("test_add",)),
                            (["--filter", "missing"], ())):
            with self.subTest(opts=opts):
                result = self.cli("test", "--verbose", *opts, source)
                self.assertIn(f"{len(names)} passed, 0 failed, {len(names)} total".encode(), result.stdout)
                for name in names:
                    self.assertIn(name.encode(), result.stdout)
                self.assertNotIn(b"::helper", result.stdout)
        source.write_text("package sample\nfun test_ok() {}\nfun (")
        for opts in ([], ["--filter", "missing"]):
            result = self.cli("test", *opts, source, code=1)
            self.assertIn(source.name.encode(), result.stderr)


if __name__ == "__main__":
    unittest.main()
