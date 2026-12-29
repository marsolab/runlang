"""Exercise Stage1 file loading and native linking. Run after zig build with Zig on PATH."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
PREFIX = Path(os.environ.get("RUN_RUNTIME_PREFIX", ROOT / "zig-out"))
SOURCES = Path(os.environ.get("RUN_COMPILER_SOURCES", ROOT / "src/compiler"))
EXE = ".exe" if os.name == "nt" else ""
C_SOURCE = b"""#include "run_runtime.h"
void run_main__main(void) {
    run_string_print(run_string_from_cstr("driver ok\\n"));
    run_os_exit(37);
}
"""


class DriverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="stage1-driver-")
        cls.addClassCleanup(temp.cleanup)
        cls.work = Path(temp.name)
        cls.prefix = cls.work / "installed runtime"
        (cls.prefix / "bin").mkdir(parents=True)
        for name in ("include", "lib"):
            shutil.copytree(PREFIX / name, cls.prefix / name)
        package = cls.work / "frontend"
        package.mkdir()
        # Linking now shares its target and CLI types with the rest of the
        # compiler. Replace just the entry point so the driver always sees
        # the same declarations and helpers as the installed executable.
        for path in SOURCES.glob("*.run"):
            if path.name not in ("main.run", "native_driver.run") and not path.name.endswith("_test.run"):
                shutil.copy(path, package)
        shutil.copy(ROOT / "stage0/reference/native_driver.run", package)
        shutil.copy(ROOT / "tests/bootstrap/driver_main.run", package)
        cls.frontend = cls.prefix / "bin" / ("runc1" + EXE)
        subprocess.run([Path(os.environ.get("RUN_COMPILER", PREFIX / "bin" / ("run" + EXE))),
                        "build", "--runtime-prefix", PREFIX, "-o", cls.frontend, package],
                       cwd=cls.work, check=True, timeout=120)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=self.work)
        self.addCleanup(temp.cleanup)
        self.cwd = Path(temp.name)
        self.c_input = self.cwd / "emitter output.c"
        self.c_input.write_bytes(C_SOURCE)
        self.env = dict(os.environ, TMPDIR=str(self.cwd))

    def invoke(self, *args, status=0, frontend=None):
        proc = subprocess.run([frontend or self.frontend, *args], env=self.env, cwd=self.cwd,
                              capture_output=True, timeout=120)
        self.assertEqual(proc.returncode, status, (proc.stdout, proc.stderr))
        return proc

    def check_listing(self, input_path, files):
        expected = b"".join(os.fsencode(p) + b"\n" + p.read_bytes() + b"\n" for p in files)
        self.assertEqual(self.invoke("list", input_path).stdout, expected)

    def test_stage1_file_bytes(self):
        package = SOURCES
        self.check_listing(package, sorted(p for p in package.glob("*.run")
                                           if not p.name.endswith("_test.run")))

    def test_package_members_and_explicit_file(self):
        pkg = self.cwd / "pkg"
        pkg.mkdir()
        for name in ("z.run", "private_test.run", "a.run", "README", "empty.run", ".hidden.run"):
            (pkg / name).write_bytes(b"" if name == "empty.run" else b"// raw\0\xff\r\n")
        (pkg / "nested.run").mkdir()
        if os.name != "nt":
            (pkg / "link.run").symlink_to(pkg / "a.run")
        self.check_listing(pkg, [pkg / n for n in (".hidden.run", "a.run", "empty.run", "z.run")])
        self.check_listing(pkg / "private_test.run", [pkg / "private_test.run"])
        self.assertIn(b"no package source files", self.invoke("list", pkg / "nested.run", status=1).stderr)
        self.assertIn(b"missing", self.invoke("list", pkg / "missing", status=1).stderr)

    def test_temporary_frontend_and_retained_c(self):
        frontend = self.cwd / ("compiler" + EXE)
        shutil.copy(self.frontend, frontend)
        generated = "@retained source ;.c"
        binary = "-program $()" + EXE
        self.invoke("build", self.c_input, generated, binary, PREFIX, frontend=frontend)
        self.assertEqual((self.cwd / generated).read_bytes(), C_SOURCE)
        self.assertEqual(self.invoke(status=37, frontend=self.cwd / binary).stdout, b"driver ok\n")

    def test_installed_frontend_and_temporary_c(self):
        self.env["PATH"] = str(self.prefix / "bin") + os.pathsep + self.env["PATH"]
        frontend = self.frontend if os.name == "nt" else self.frontend.name
        binary = self.cwd / ("program" + EXE)
        self.invoke("build", self.c_input, "", binary, "", frontend=frontend)
        self.assertEqual(self.invoke(status=37, frontend=binary).stdout, b"driver ok\n")
        self.assertEqual(list(self.cwd.glob("runc1-*")), [])

    @unittest.skipIf(os.name == "nt", "symlink creation requires Windows privileges")
    def test_aliases_preserve_sources_and_outputs(self):
        pkg = self.cwd / "pkg"
        pkg.mkdir()
        first = pkg / "first.run"
        first.write_bytes(C_SOURCE)
        other = pkg / "other.run"
        other.write_bytes(b"other package member")
        (self.cwd / "alias").symlink_to(other)
        os.link(first, self.cwd / "hard")
        (self.cwd / "linked").symlink_to(self.cwd, target_is_directory=True)
        for c_path, output in [("./pkg/first.run", "app"), ("alias", "app"),
                               ("keep.c", "hard"), ("linked/app", "app")]:
            with self.subTest(c_path=c_path, output=output):
                diagnostic = self.invoke("build", pkg, c_path, output, PREFIX, status=1).stderr
                self.assertIn(b"collides", diagnostic)
                self.assertEqual(first.read_bytes(), C_SOURCE)
                self.assertEqual(other.read_bytes(), b"other package member")
                self.assertFalse((self.cwd / "app").exists())
                self.assertFalse((self.cwd / "keep.c").exists())
        (self.cwd / "dangling").symlink_to(self.cwd / "new")
        self.invoke("build", pkg, "dangling", "app", PREFIX, status=1)
        self.assertFalse((self.cwd / "new").exists())

    def test_diagnostics_and_cleanup(self):
        binary = self.cwd / ("failed" + EXE)
        prefix = self.cwd / "missing prefix"
        errors = self.invoke("build", self.c_input, "", binary, prefix, status=1).stderr
        self.assertIn(os.fsencode(prefix), errors)
        self.c_input.write_bytes(b"#error driver_compile_failure\n")
        errors = self.invoke("build", self.c_input, "", binary, PREFIX, status=1).stderr
        self.assertIn(b"driver_compile_failure", errors)
        self.assertIn(b"zig cc:", errors)
        self.assertEqual(list(self.cwd.glob("runc1-*")), [])


if __name__ == "__main__":
    unittest.main()
