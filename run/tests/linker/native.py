"""Exercise the installed compiler, linker and target runtime on the current OS."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
WINDOWS = os.name == "nt"
RUN = Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin" / ("run.exe" if WINDOWS else "run"))).resolve()


class NativeLink(unittest.TestCase):
    def test_program_and_archive(self):
        zig = shutil.which("zig")
        self.assertIsNotNone(zig)
        cc = [zig, "cc"]
        if target := os.environ.get("RUN_LINKER_TEST_TARGET"):
            cc.extend(["-target", target])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / ("application.exe" if WINDOWS else "application")
            env = dict(os.environ, PATH=str(RUN.parent) + os.pathsep + os.environ["PATH"])
            source = root / "args.run"
            source.write_text('package main\nuse "fmt"\nuse "os"\nlet result = twice(21)\n'
                              'fun twice(x int) int { return x + x }\n'
                              'pub fun main(){ fmt.println(result, os.args()[1]) }\n')
            subprocess.run([RUN, "build", "--linker=run", "-o", app, source], check=True, env=env)
            self.assertEqual(subprocess.check_output([app, "one argument"], env=env, text=True), "42 one argument\n")
            for name, code in (("main", "extern int leaf(void); int main(void){return leaf();}"),
                               ("leaf", "int leaf(void){return 42;}")):
                (root / (name + ".c")).write_text(code)
                subprocess.run([*cc, "-c", name + ".c", "-o", name + ".o"], cwd=root, check=True)
            subprocess.run([zig, "ar", "rcs", "lib.a", "leaf.o"], cwd=root, check=True)
            link_env = dict(os.environ, PATH=str(root))
            subprocess.run([RUN, "link", "-o", app, "main.o", "lib.a"], cwd=root, env=link_env, check=True)
            self.assertEqual(subprocess.run([app], env=env).returncode, 42)
            original = app.read_bytes()
            bad = subprocess.run([RUN, "link", "-o", app, "main.o"], cwd=root, env=link_env, capture_output=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn(b"leaf", bad.stderr)
            self.assertEqual(app.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
