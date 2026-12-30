"""Exercise the installed Run command line. Set RUN_COMPILER to test a staged driver."""

from concurrent.futures import ThreadPoolExecutor
import os
import shutil
import signal
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
PREFIX = Path(os.environ.get("RUN_RUNTIME_PREFIX", ROOT / "zig-out")).resolve()
CLI = Path(os.environ.get("RUN_COMPILER", PREFIX / "bin/run")).resolve()


class ProductionCLI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)

    def invoke(self, *args, status=0, env=None):
        result = subprocess.run(
            [CLI, *args], cwd=self.work, env=env, capture_output=True, text=True, timeout=120
        )
        self.assertEqual(result.returncode, status, (result.stdout, result.stderr))
        return result

    def build(self, *args, **kwargs):
        return self.invoke("build", "--runtime-prefix", PREFIX, *args, **kwargs)

    def test_help_version(self):
        self.assertIn("--emit-c-only", self.invoke("--help").stdout)
        self.assertEqual(self.invoke("-V").stdout, self.invoke("--no-color", "--version").stdout)

    def test_argv_and_exit(self):
        src = self.work / "child.run"
        src.write_text('package main\nuse "fmt"\nuse "os"\npub fun main() {\n'
                       '    args := os.args()\n    for i in 1..len(args) { fmt.println("<" + args[i] + ">") }\n'
                       '    os.exit(37)\n}\n')
        args = ["a b", "", "--no-color", "é", "@foo", "a;b"]
        for command in (["run", "--runtime-prefix", PREFIX, src], [src, "--runtime-prefix", PREFIX]):
            result = self.invoke(*command, "--", *args, status=37)
            self.assertEqual(result.stdout, "".join(f"<{arg}>\n" for arg in args))
            self.assertFalse((self.work / "child").exists())

    def test_run_keeps_user_files_and_cleans_its_own_outputs(self):
        src = self.work / "child.run"
        src.write_text('package main\nuse "os"\npub fun main() { os.exit(29) }\n')
        names = [self.work / name for name in ("child", "child.exe", "main", "main.exe")]
        for path in names:
            path.write_bytes(b"keep")
        tmp = self.work / "temporary outputs"
        tmp.mkdir()
        env = dict(os.environ, TMPDIR=str(tmp), TMP=str(tmp), TEMP=str(tmp))
        commands = [("run", src), (src,), ("run", "-g", self.work), ("run", "--linker=run", src)]

        def execute(args):
            result = self.invoke(*args, "--runtime-prefix", PREFIX, status=29, env=env)
            self.assertEqual(result.stderr, "")

        with ThreadPoolExecutor(max_workers=len(commands)) as pool:
            list(pool.map(execute, commands))
        for path in names:
            self.assertEqual(path.read_bytes(), b"keep")
        self.assertEqual(list(tmp.iterdir()), [])
        requested = self.work / "kept.exe"
        self.invoke("run", "-o", requested, "--runtime-prefix", PREFIX, src, status=29, env=env)
        self.assertTrue(requested.is_file())
        src.write_text("package main\npub fun main() { missing() }\n")
        self.invoke("run", "--runtime-prefix", PREFIX, src, status=1, env=env)
        self.assertEqual(list(tmp.iterdir()), [])
        self.assertEqual(names[0].read_bytes(), b"keep")

    def test_sdk_collisions_are_rejected_before_either_output(self):
        source = self.work / "main.run"
        source.write_text("package main\npub fun main() {}\n")
        sdk = self.work / "sdk"
        catalog = sdk / "share/run/stdlib/packages.txt"
        catalog.parent.mkdir(parents=True)
        shutil.copyfile(PREFIX / "share/run/stdlib/packages.txt", catalog)
        archive = sdk / "lib/librunrt.a"
        header = sdk / "include/run/run_os.h"
        for path in (archive, header):
            path.parent.mkdir(parents=True)
            path.write_bytes(b"SDK input")
        native = self.work / "app"
        generated = self.work / "generated.c"
        for path in (catalog, archive, header):
            original = path.read_bytes()
            alias = self.work / path.name
            os.link(path, alias)
            for flags in (("--emit-c-only", alias), ("--emit-c", path, "-o", native),
                          ("--emit-c", generated, "-o", alias)):
                result = self.invoke("build", "--runtime-prefix", sdk, *flags, source, status=1)
                self.assertIn("collides", result.stderr)
                self.assertEqual(path.read_bytes(), original)
                self.assertFalse(native.exists())
                self.assertFalse(generated.exists())

    def test_frontend_alias_is_not_an_output(self):
        src = self.work / "main.run"
        src.write_text("package main\npub fun main() {}\n")
        # Always probe a disposable compiler copy, including on hosts where
        # truncating the active executable is permitted by the kernel.
        frontend = self.work / ("frontend.exe" if os.name == "nt" else "frontend")
        shutil.copy2(CLI, frontend)
        alias = self.work / "frontend.c"
        os.link(frontend, alias)
        original = frontend.read_bytes()
        other = self.work / "untouched"
        env = dict(os.environ, PATH=str(self.work) + os.pathsep + os.environ.get("PATH", ""))
        for command in (frontend, frontend.name):
            for flags in (("--emit-c-only", alias), ("--emit-c", other, "-o", alias)):
                with self.subTest(command=command, flags=flags):
                    result = subprocess.run(
                        [command, "build", "--runtime-prefix", PREFIX, *flags, src],
                        env=env, cwd=self.work, capture_output=True, timeout=30,
                    )
                    self.assertEqual(result.returncode, 1, result.stderr)
                    self.assertIn(b"collides", result.stderr)
                    self.assertEqual(frontend.read_bytes(), original)
                    self.assertFalse(other.exists())

    def test_run_preserves_sibling_file(self):
        source = self.work / "sample.run"
        source.write_text("package main\npub fun main() {}\n")
        names = [self.work / "sample", self.work / "sample.exe"]
        for path in names:
            path.write_bytes(b"keep")
        for flags in ([], ["--backend=native"]):
            self.invoke("run", *flags, "--runtime-prefix", PREFIX, source)
            self.assertEqual([p.read_bytes() for p in names], [b"keep", b"keep"])

    def test_emit_only_and_source_collision(self):
        source = self.work / "main.run"
        source.write_text("package main\npub fun main() {}\n")
        no_tools = dict(os.environ, PATH=str(self.work / "empty-path"))
        self.build("--emit-c-only", "only.c", source, env=no_tools)
        self.assertFalse((self.work / "main").exists())
        self.build("--emit-c", "linked.c", source)
        self.assertEqual((self.work / "only.c").read_bytes(), (self.work / "linked.c").read_bytes())
        self.assertTrue((self.work / "main").is_file())
        os.link(source, self.work / "alias")
        original = source.read_bytes()
        self.assertIn("collides", self.build("--emit-c-only", "alias", source, status=1).stderr)
        self.assertEqual(source.read_bytes(), original)

    def test_library_default_object(self):
        pkg = self.work / "arithmetic"
        pkg.mkdir()
        (pkg / "lib.run").write_text("package arithmetic\npub fun twice(n int) int { return n * 2 }\n")
        self.build("-c", "-g", "--no-dce", "--emit-c", "arithmetic.c", pkg)
        self.assertGreater((self.work / "arithmetic.o").stat().st_size, 0)
        self.assertIn("run_main__twice(", (self.work / "arithmetic.c").read_text())

    def test_scaffold_force_and_in_place(self):
        self.invoke("init", "example")
        self.work = self.work / "example"
        main = self.work / "cmd/main.run"
        original = main.read_bytes()
        self.assertIn(b"Hello from example!", original)
        self.assertTrue(all((self.work / n).is_dir() for n in ("pkg", "lib")))
        main.write_text("keep")
        self.assertIn("skipping", self.invoke("init", ".").stderr)
        self.assertEqual(main.read_text(), "keep")
        self.invoke("init", ".", "--force")
        self.assertEqual(main.read_bytes(), original)

    @unittest.skipIf(os.name == "nt", "POSIX filename and signal handling")
    def test_debug_paths_and_signaled_program(self):
        folder = self.work / 'quote" and \\'
        folder.mkdir()
        source = folder / "main.run"
        source.write_text('package main\nuse "os/exec"\npub fun main() {\n'
                          '    cmd := exec.command("sh")\n'
                          '    exec.addArgsCmd(cmd, "-c", "kill -TERM $PPID")\n'
                          '    switch exec.runCmd(cmd) { .ok :: {}, .err :: {} }\n}\n')
        self.build("-g", "--emit-c", "debug.c", "-o", "debug-app", source)
        escaped = str(source).replace(chr(92), chr(92) * 2).replace('"', chr(92) + '"')
        self.assertIn(f'#line 4 "{escaped}"', (self.work / "debug.c").read_text())
        self.invoke("run", "--runtime-prefix", PREFIX, source, status=128 + signal.SIGTERM)

    @unittest.skipIf(os.name == "nt", "POSIX command pipes and output capture")
    def test_native_pipes_and_output(self):
        source = self.work / "pipes.run"
        source.write_text('''package main
use "fmt"
use "os/exec"
use "os"

fun exercise() !int {
    cmd := exec.command("true")
    defer exec.freeCmd(cmd)
    input := try exec.stdinPipeCmd(cmd)
    output := try exec.stdoutPipeCmd(cmd)
    errors := try exec.stderrPipeCmd(cmd)
    if input < 0 or output < 0 or errors < 0 or input == output or output == errors { return 1 }
    try exec.runCmd(cmd)
    echo := exec.command("printf")
    defer exec.freeCmd(echo)
    exec.addArgsCmd(echo, "captured bytes")
    bytes := try exec.outputCmd(echo)
    var text string = bytes
    fmt.println(text)
    return 0
}

pub fun main() {
    switch exercise() {
        .ok(status) :: os.exit(status),
        .err(e) :: { fmt.eprintln(e)
            os.exit(1) },
    }
}
''')
        self.assertEqual(self.invoke("run", "--runtime-prefix", PREFIX, source).stdout, "captured bytes\n")

    def test_named_test_blocks(self):
        source = self.work / "sample.run"
        source.write_text('package main\nuse "os"\n'
                          'test "addition works" (t) { t.expect(1 + 2, t.eq(3)) }\n'
                          'test "nested" (t) { if true { t.log("}") } }\n'
                          'test "only in test builds" (t) { t.error("deliberate failure") }\n'
                          'pub fun main() { os.exit(37) }\n')
        self.invoke("check", "--runtime-prefix", PREFIX, source)
        self.invoke("run", "--runtime-prefix", PREFIX, source, status=37)
        result = self.invoke("test", "--runtime-prefix", PREFIX, "-v", source, status=1)
        self.assertIn("--- PASS: addition works", result.stdout)
        self.assertIn("--- FAIL: only in test builds", result.stdout)
        self.assertIn("    deliberate failure", result.stdout)
        self.assertIn("2 passed, 1 failed, 3 total", result.stdout)
        lines = self.invoke("tool-snapshot", source).stdout.splitlines()
        self.assertFalse([line for line in lines if line.startswith("E ")])
        self.assertEqual(sum(line.startswith("N test_decl ") for line in lines), 3)
        self.assertEqual(sum(line.startswith("N fn_decl ") for line in lines), 1)

        source.write_text("package main\nfun test() {}\npub fun main() { test() }\n"
                          "fun test_addition() {}\n")
        self.invoke("check", "--runtime-prefix", PREFIX, source)
        result = self.invoke("test", "--runtime-prefix", PREFIX, "--verbose", source)
        self.assertIn("::test_addition", result.stdout)
        self.assertIn("1 passed, 0 failed, 1 total", result.stdout)

    def test_case_lifecycle(self):
        (self.work / "math.run").write_text("package sample\nfun twice(x int) int { return x * 2 }\n")
        source = self.work / "math_test.run"
        source.write_text('''package sample
use "fmt"
use "os"
use "testing"
use "time"

fun helper(t &testing.T) {
    defer fmt.println("helper cleanup")
    t.fatal("stopped")
    fmt.println("unreachable helper")
}
test beforeAll { fmt.println("open suite") }
test afterAll { fmt.println("close suite") }
test beforeEach { fmt.println("start case") }
test afterEach { fmt.println("end case") }
test "skip" (t) {
    t.skip("known reason")
    fmt.println("unreachable skip")
}
test "stop" (t) {
    defer fmt.println("case cleanup")
    helper(t)
    fmt.println("unreachable fatal")
}
test "checks" (t) {
    t.expect(1, t.eq(2))
    t.log("continued")
    t.assert_ne(3, 3)
    fmt.println("unreachable assert")
}
test "temporary" (t &testing.T) {
    t.expect(t.deadline(), t.gt(time.now().unixNano()))
    dir := t.tempDir()
    t.assertEqual(dir, t.tempDir())
    try os.mkdir(dir + "/inner")
    try os.writeFile(dir + "/inner/value", "test")
    fmt.println("temporary directory", dir)
    t.run("my child", fun(child &testing.T) {
        child.log(child.name())
        child.skip("inside")
    })
    t.assert(not t.skipped())
    t.assert(not t.failed())
}
test "child failure" (t) {
    t.run("bad", fun(inner &testing.T) { inner.error("child log") })
    t.assert(t.failed())
}
test "parallel" (t) {
    t.parallel()
    fmt.println("in parallel")
}
test "sequential" (t) {
    fmt.println("in sequential")
    t.expect("abc", t.matches("^a.c$"))
}
for test "double" in [
    "pos" :: { n: 21, want: 42 },
    "neg" :: { n: -3, want: -6 },
] as { want } (t) {
    t.assert_eq(twice(row.n), want)
}
''')
        result = self.invoke("test", "--runtime-prefix", PREFIX, "--parallel", "2",
                             "-v", source, status=1, env={**os.environ, "PATH": ""})
        out = result.stdout
        self.assertIn("5 passed, 3 failed, 9 total, 1 skipped", out)
        self.assertEqual(out.count("open suite"), 1)
        self.assertEqual(out.count("close suite"), 1)
        self.assertEqual(out.count("start case"), 9)
        self.assertEqual(out.count("end case"), 9)
        self.assertLess(out.index("in sequential"), out.index("in parallel"))
        self.assertLess(out.index("helper cleanup"), out.index("case cleanup"))
        self.assertNotIn("unreachable", out)
        self.assertIn("continued", out)
        self.assertIn("got:  1", out)
        self.assertIn("want: 2", out)
        self.assertIn("--- SKIP: temporary/my_child", out)
        self.assertIn("--- FAIL: child failure/bad", out)
        self.assertIn("    child log", out)
        folder = out.split("temporary directory ", 1)[1].splitlines()[0]
        self.assertFalse(Path(folder).exists(), folder)

    def test_benchmark_and_corpus(self):
        source = self.work / "trial_test.run"
        source.write_text('''package sample
use "testing"
use "time"

test "seeds" fuzz(n int, text string, b bool, x f64, data []byte) seed [(7, "ok", true, 3.5, "ab")] (t) {
    t.assert_eq(n, 7)
    t.assert_eq(text, "ok")
    t.assert(b)
    t.assert_eq(x, 3.5)
    t.assert_eq(string(data), "ab")
}
test "mutate" fuzz(n int) seed [0] (t) {
    t.assert_eq(n, 0)
}
bench "speed" (b) {
    b.bytesPerOp(12)
    b.stopTimer()
    b.resetTimer()
    b.startTimer()
    time.sleep(1000000)
    b.reportMetric("calls", 2.0, "calls")
    b.reportMetric("calls", 3.0, "calls")
}
bench "nested" (b) {
    b.run("child", fun(inner &testing.B) { inner.reportMetric("size", 3.0, "items") })
}
''')
        args = ["test", "--runtime-prefix", PREFIX, "-v", source]
        out = self.invoke(*args, "--bench", ".", "--benchtime", "5x").stdout
        self.assertIn("4 passed, 0 failed, 4 total", out)
        self.assertRegex(out, r"Benchmarkspeed\s+5\s+[\d.]+ ns/op\s+[\d.]+ MB/s\s+3 calls")
        self.assertIn("Benchmarknested/child", out)
        out = self.invoke(*args, "--fuzz", "^mutate$", "--fuzztime", "1x", status=1).stdout
        self.assertIn("failing input saved to", out)
        self.assertEqual(len(list((self.work / "testdata/fuzz/mutate").iterdir())), 1)
        out = self.invoke(*args, status=1).stdout
        self.assertIn("fuzz seed 1", out)
        self.assertIn("1 passed, 1 failed, 2 total", out)

    def test_timeout(self):
        source = self.work / "timeout.run"
        source.write_text('package main\nuse "time"\ntest "slow" (t) { time.sleep(5000000000) }\n')
        result = self.invoke("test", "--runtime-prefix", PREFIX, "--timeout", "50ms", source, status=1)
        self.assertIn("timed out", result.stderr)
        self.assertIn("0 passed, 1 failed, 1 total", result.stdout)
        for args in (["--timeout", "1x"], ["--parallel", "0"], ["--benchtime", "0"], ["--filter"]):
            self.invoke("test", "--runtime-prefix", PREFIX, *args, status=1)


    def test_recursive_discovery_and_validation(self):
        nested = self.work / "suite" / "nested"
        nested.mkdir(parents=True)
        (nested / "main.run").write_text("package main\nuse \"os\"\n"
                                         "pub fun main() {}\nfun test_alpha() { os.exit(91) }\n"
                                         "pub fun test_beta() {}\nfun unrelated() {}\n")
        if os.name != "nt":
            (nested / "cycle").symlink_to(nested.parent, target_is_directory=True)
        args = ["test", "--runtime-prefix", PREFIX, "--verbose"]
        result = self.invoke(*args, "--filter", "alpha", "suite", status=1)
        self.assertIn("0 passed, 1 failed, 1 total", result.stdout)
        self.assertIn("status 91", result.stdout)
        self.assertIn("::test_alpha", result.stdout)
        self.assertNotIn("::test_beta", result.stdout)
        result = self.invoke(*args, "suite", status=1)
        self.assertIn("1 passed, 1 failed, 2 total", result.stdout)
        self.assertIn("::test_beta", result.stdout)
        (nested / "main.run").write_text('package main\npub fun main() {}\n'
                                         'fun test_bad() { undefinedFunction() }\n')
        self.assertIn("0 passed, 1 failed, 1 total", self.invoke(*args, "suite", status=1).stdout)
        (nested / "malformed.run").write_text("package main\nfun (")
        result = self.invoke(*args, "--filter", "unmatched", "suite", status=1)
        self.assertIn("ParseFailed", result.stderr)
        self.assertIn("0 passed, 0 failed, 0 total", result.stdout)


if __name__ == "__main__":
    unittest.main()
