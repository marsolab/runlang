"""After zig build, run with Zig on PATH: python3 tests/e2e/test_exec.py."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
COMPILER = Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run"))
SOURCE = ROOT / "tests/e2e/cases/exec_driver.run"


class ExecIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.driver = cls.root / ("process driver.exe" if os.name == "nt" else "process driver")
        subprocess.run([COMPILER, "build", "-o", cls.driver, SOURCE], cwd=cls.root, check=True)

    def invoke(self, *args, status=0):
        result = subprocess.run(
            [self.driver, *args], cwd=self.root, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, status, (result.stdout, result.stderr))
        return result

    def test_emit_compile_link_and_run(self):
        src = self.root / "generated source.c"
        obj = self.root / "compiled object.o"
        app = self.root / ("linked program.exe" if os.name == "nt" else "linked program")
        self.invoke("--emit", src)
        self.invoke("zig", "cc", "-c", src, "-o", obj)
        self.assertGreater(obj.stat().st_size, 0)
        self.invoke("zig", "cc", obj, "-o", app)
        self.assertEqual(self.invoke(app, status=37).stdout, "exec: non-zero exit\n")

    def test_literal_argv(self):
        args = ["a b", "", "é", '"quoted"', "trailing\\", "*", "x;echo hi", "$(echo hi)"]
        result = self.invoke(sys.executable, "-c", "import json,sys;print(json.dumps(sys.argv[1:]))", *args)
        self.assertEqual(json.loads(result.stdout.splitlines()[0]), args)

    def test_launch_failure_and_child_exit_are_distinct(self):
        self.assertEqual(self.invoke("run-missing-executable-45901", status=126).stdout, "exec: not found\n")
        self.assertEqual(self.invoke(sys.executable, "-c", "raise SystemExit(127)", status=127).stdout,
                         "exec: non-zero exit\n")

    @unittest.skipIf(os.name == "nt", "POSIX permissions, executable format and signals")
    def test_posix_launch_errors(self):
        plain = self.root / "plain text"
        plain.write_text("exit 0\n")
        plain.chmod(0o600)
        self.assertEqual(self.invoke(plain, status=126).stdout, "exec: permission denied\n")
        plain.chmod(0o700)
        self.assertEqual(self.invoke(plain, status=126).stdout, "exec: invalid executable format\n")
        result = self.invoke(sys.executable, "-c", "import os,signal; os.kill(os.getpid(), signal.SIGTERM)", status=255)
        self.assertEqual(result.stdout, "exec: killed by signal\n")

    @unittest.skipIf(os.name == "nt", "POSIX capture, environment and PATH lookup")
    def test_configured_capture_and_start_wait(self):
        source = self.root / "capture.run"
        source.write_text('''package main
use "os"
use "os/exec"
use "fmt"

fun exercise(tool string) !int {
    path := try exec.lookPath(tool)
    cmd := exec.command(path)
    defer exec.freeCmd(cmd)
    exec.addArgsCmd(cmd, "-c", "import os,sys; print(os.environ['VALUE'], flush=True); print(os.path.basename(os.getcwd()), file=sys.stderr)")
    exec.setDirCmd(cmd, "child directory")
    env := alloc([]string, 0)
    exec.setEnvCmd(cmd, append(env, "VALUE=two words"))
    captured := try exec.combinedOutputCmd(cmd)
    var message string = captured
    fmt.print(message)

    second := exec.command(path)
    defer exec.freeCmd(second)
    exec.addArgsCmd(second, "-c", "pass")
    try exec.startCmd(second)
    try exec.waitCmd(second)
    return exec.processStateCmd(second).exitCode
}

pub fun main() {
    argv := os.args()
    switch exercise(argv[1]) {
        .ok(code) :: os.exit(code),
        .err(e) :: {
            fmt.println(e)
            os.exit(1)
        },
    }
}
''')
        (self.root / "child directory").mkdir()
        app = self.root / "capture"
        subprocess.run([COMPILER, "build", "-o", app, source], cwd=self.root, check=True)
        result = self.invoke(app, sys.executable)
        self.assertEqual(result.stdout.splitlines(), ["two words", "child directory", "ok"])

    def test_signatures(self):
        for call, message in (
            ('exec.command(9)', 'argument 1 expects string'),
            ('exec.addArgsCmd(cmd, "a", 9)', 'argument 3 expects string'),
            ('exec.runCmd(42)', 'argument 1 expects exec.Cmd'),
            ('exec.waitCmd(cmd, cmd)', 'expects 1 argument'),
            ('exec.setEnvCmd(cmd, "X=1")', 'argument 2 expects []string'),
        ):
            with self.subTest(call=call):
                source = self.root / "invalid.run"
                source.write_text('package main\nuse "os/exec"\npub fun main() {\n'
                                  '    cmd := exec.command("zig")\n    ' + call + '\n}\n')
                result = subprocess.run([COMPILER, "check", source], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)


if __name__ == "__main__":
    unittest.main()
