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

    def test_named_test_block_diagnostics(self):
        source = self.work / "sample_test.run"
        source.write_text('package main\nuse "testing"\n\n'
                          '  test "addition works" (t) { t.expect(1 + 2, t.eq(3)) }\n')
        for command in ("check", "build", "test"):
            with self.subTest(command=command):
                result = self.invoke(command, "--runtime-prefix", PREFIX, source, status=1)
                self.assertIn("sample_test.run:4:3", result.stderr)
                self.assertIn("named test blocks are not supported", result.stderr)
                self.assertIn("fun test_name()", result.stderr)

        source.write_text('package main\ntest "nested" (t) { if true { t.log("}") } }\n'
                          'pub fun main() {}\ntest "second" (t) {}\n')
        lines = self.invoke("tool-snapshot", source).stdout.splitlines()
        self.assertEqual([line.split()[1] for line in lines if line.startswith("E ")],
                         ["unsupported_test_block", "unsupported_test_block"])
        self.assertEqual(sum(line.startswith("N fn_decl ") for line in lines), 1)

        source.write_text("package main\nfun test() {}\npub fun main() { test() }\n"
                          "fun test_addition() {}\n")
        self.invoke("check", "--runtime-prefix", PREFIX, source)
        result = self.invoke("test", "--runtime-prefix", PREFIX, "--verbose", source)
        self.assertIn("::test_addition", result.stdout)
        self.assertIn("1 passed, 0 failed, 1 total", result.stdout)

    def test_recursive_discovery_and_validation(self):
        nested = self.work / "suite" / "nested"
        nested.mkdir(parents=True)
        (nested / "main.run").write_text("package main\nuse \"os\"\n"
                                         "pub fun main() {}\nfun test_alpha() { os.exit(91) }\n"
                                         "pub fun test_beta() {}\nfun unrelated() {}\n")
        if os.name != "nt":
            (nested / "cycle").symlink_to(nested.parent, target_is_directory=True)
        args = ["test", "--runtime-prefix", PREFIX, "--verbose"]
        result = self.invoke(*args, "--filter", "alpha", "suite")
        self.assertIn("1 passed, 0 failed, 1 total", result.stdout)
        self.assertIn("::test_alpha", result.stdout)
        self.assertNotIn("::test_beta", result.stdout)
        (nested / "main.run").write_text('package main\npub fun main() {}\n'
                                         'fun test_bad() { undefinedFunction() }\n')
        self.assertIn("0 passed, 1 failed, 1 total", self.invoke(*args, "suite", status=1).stdout)
        (nested / "malformed.run").write_text("package main\nfun (")
        result = self.invoke(*args, "--filter", "unmatched", "suite", status=1)
        self.assertIn("ParseFailed", result.stderr)
        self.assertIn("0 passed, 0 failed, 0 total", result.stdout)


if __name__ == "__main__":
    unittest.main()
