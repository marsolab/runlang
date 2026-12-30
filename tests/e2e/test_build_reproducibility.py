"""Run after zig build, with Zig on PATH: python3 tests/e2e/test_build_reproducibility.py."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
import platform
from pathlib import Path
import subprocess
import tempfile
import unittest


COMPILER = Path(os.environ.get("RUN_COMPILER", Path(__file__).resolve().parents[2] / "zig-out/bin/run"))


class BuildArtifacts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = dict(os.environ, XDG_CACHE_HOME=str(self.root / "cache"))
        self.env.pop("ZIG_GLOBAL_CACHE_DIR", None)
        self.source("main.run", "first")

    def source(self, path, message):
        (self.root / path).write_text(
            f'package main\nuse "fmt"\npub fun main() {{\n    fmt.println("{message}")\n}}\n'
        )

    def cli(self, *args, check=True):
        return subprocess.run(
            [COMPILER, *args], cwd=self.root, env=self.env,
            check=check, capture_output=True, text=True,
        )

    def build(self, source, dest, *flags):
        c_path = self.root / f"{dest}.c"
        binary = self.root / dest
        self.cli("build", *flags, "--emit-c", c_path, "-o", binary, source)
        return c_path.read_bytes(), hashlib.sha256(binary.read_bytes()).digest()

    def test_library_object_keeps_exported_functions(self):
        source = self.root / "library.run"
        source.write_text("package library\npub fun twice(n int) int { return n * 2 }\n")
        subprocess.run(
            [COMPILER, "build", "-c", "--emit-c", "library.c", source],
            cwd=self.root, env=self.env, check=True, capture_output=True,
        )
        self.assertGreater((self.root / "library.o").stat().st_size, 0)
        self.assertIn("run_main__twice(", (self.root / "library.c").read_text())
        # A declaration in the C text does not prove the object exported a callable symbol.
        caller = self.root / "caller.c"
        caller.write_text("#include <stdint.h>\nextern int64_t run_main__twice(int64_t);\n"
                          "int main(void) { return run_main__twice(21) == 42 ? 0 : 1; }\n")
        prefix = Path(os.environ.get("RUN_RUNTIME_PREFIX", COMPILER.parent.parent))
        libraries = [prefix / "lib/librunrt.a"]
        marker = prefix / "share/run/source-runtime"
        if marker.is_file() and marker.read_text().strip() == "1":
            self.cli("build-runtime", "-o", "runtime.o", prefix / "share/run/runtime")
            libraries = [self.root / "runtime.o"]
        elif (prefix / "lib/librunxev.a").exists():
            libraries.append(prefix / "lib/librunxev.a")
        subprocess.run(["zig", "cc", "-c", caller, "-o", "caller.o"], cwd=self.root, check=True)
        subprocess.run(["zig", "cc", "-fsanitize=undefined", "caller.o", "library.o", *libraries,
                        "-lpthread", "-o", "caller"], cwd=self.root, check=True)
        subprocess.run([self.root / "caller"], cwd=self.root, check=True, timeout=10)

    def test_ir_contains_call_and_literal(self):
        output = self.cli("ir", "main.run").stdout
        self.assertIn('string 0 "first"', output)
        self.assertIn("run_fmt_println_args", output)
        self.assertIn("fn run_main__main", output)
        self.assertEqual(output, self.cli("ir", "main.run").stdout)
        self.assertFalse((self.root / "main").exists())

    def test_native_arch_queries(self):
        targets = ("x86_64", "aarch64", "riscv64", "wasm32")
        machine = platform.machine().lower()
        machine = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
        source = "package main\nuse \"fmt\"\n"
        for i, target in enumerate(targets):
            source += f"let target{i} = __builtin_is_{target}()\n"
        source += "pub fun main() { fmt.println(target0, target1, target2, target3) }\n"
        (self.root / "main.run").write_text(source)
        self.cli("build", "-o", "native", "main.run")
        self.assertEqual(
            subprocess.check_output([self.root / "native"]).decode().split(),
            [str(target == machine).lower() for target in targets],
        )

    def test_collection_package_objects(self):
        stdlib = Path(__file__).resolve().parents[2] / "src/library"
        for package in ("maps", "slices"):
            with self.subTest(package=package):
                obj = self.root / f"{package}.o"
                self.cli("build", "-c", "-o", obj, stdlib / package)
                self.assertGreater(obj.stat().st_size, 0)

    def test_embedded_inputs(self):
        src = self.root / "main.run"
        src.write_text('package main\nuse "fmt"\n#embed "asset"\nvar msg string\n'
                       'pub fun main() { fmt.println(msg) }\n')
        asset = self.root / "asset"
        asset.write_text("first")
        initial = self.build(src, "initial")
        with ThreadPoolExecutor(max_workers=2) as pool:
            builds = list(pool.map(lambda name: self.build(src, name), ["left", "right"]))
        self.assertEqual(builds, [initial, initial])
        asset.write_text("other")
        updated = self.build(src, "updated")
        self.assertNotEqual(updated[0], initial[0])
        self.assertNotEqual(updated[1], initial[1])
        self.assertEqual(subprocess.check_output([self.root / "initial"]), b"first\n")
        self.assertEqual(subprocess.check_output([self.root / "updated"]), b"other\n")
        alias = self.root / "alias"
        os.link(asset, alias)
        for opts in [("-o", asset), ("-o", alias), ("--emit-c-only", alias)]:
            result = self.cli("build", *opts, src, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("collides", result.stderr)
            self.assertEqual(asset.read_text(), "other")

    def test_three_builds(self):
        for name in ("alpha", "beta"):
            (self.root / f"{name}.rasm").write_text(f"pub fun {name}() {{ nop }}\n")
        for flags in ((), ("-g",)):
            with self.subTest(flags=flags):
                first = self.build("main.run", "app", *flags)
                for _ in range(2):
                    (self.root / "app").unlink()
                    (self.root / "app.c").unlink()
                    self.assertEqual(first, self.build("main.run", "app", *flags))
                # Emitting C is optional and must not change the linked binary.
                (self.root / "app").unlink()
                self.cli("build", *flags, "-o", "app", "main.run")
                self.assertEqual(first[1], hashlib.sha256((self.root / "app").read_bytes()).digest())
                self.assertEqual(b'#line' in first[0], bool(flags))
                binary = self.root / "app"
                self.assertEqual(subprocess.check_output([binary]), b"first\n")
                # Run's ELF executables keep function names in .dynsym only.
                nm = ["nm", "-D", "--defined-only"] if platform.system() == "Linux" else ["nm"]
                symbols = subprocess.check_output([*nm, binary], text=True)
                for name in ("alpha", "beta"):
                    self.assertRegex(symbols, rf"(?m)^[0-9a-fA-F]+ [Tt] _?run_main__{name}$")

    def test_concurrent_builds(self):
        self.source("other.run", "second")
        sources = ["main.run", "other.run", "main.run"]
        with ThreadPoolExecutor(max_workers=len(sources)) as pool:
            jobs = [pool.submit(self.build, src, f"app{i}") for i, src in enumerate(sources)]
            artifacts = [job.result() for job in jobs]
        # Binary names can participate in platform signing. Compare the compiled
        # behavior across destinations and the bytes at identical destinations.
        self.assertEqual(artifacts[0][0], artifacts[2][0])
        self.assertNotEqual(artifacts[0][0], artifacts[1][0])
        for i, expected in enumerate((b"first\n", b"second\n", b"first\n")):
            self.assertEqual(subprocess.check_output([self.root / f"app{i}"]), expected)
            self.assertEqual(artifacts[i], self.build(sources[i], f"app{i}"))

    def test_cli_errors_preserve_inputs(self):
        source = self.root / "main.run"
        original = source.read_bytes()
        (self.root / "alias").symlink_to(source)
        os.link(source, self.root / "hardlink")
        (self.root / "diralias").symlink_to(self.root, target_is_directory=True)
        for args, message in (
            (["build", "main.run", "--emit-c"], "missing path"),
            (["build", "--emit-c", "-o", "app", "main.run"], "missing path"),
            (["build", "--emit-c", "one", "--emit-c", "two", "main.run"], "duplicate"),
            (["build", "--emit-c", "main.run"], "no input"),
            (["check", "--emit-c", "out.c", "main.run"], "requires run build"),
            (["run", "--emit-c", "out.c", "main.run"], "requires run build"),
            (["build", "main.run", "--emit-c", "./main.run"], "collides"),
            (["build", "main.run", "--emit-c", "alias"], "collides"),
            (["build", "main.run", "-o", "hardlink"], "collides"),
            (["build", "main.run", "--emit-c", "main"], "collides"),
            (["build", "main.run", "--emit-c", "diralias/app", "-o", "app"], "collides"),
            (["build", "main.run", "--emit-c", "missing/out.c"], "FileNotFound"),
        ):
            with self.subTest(args=args):
                result = self.cli(*args, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertEqual(source.read_bytes(), original)
                self.assertFalse((self.root / "main").exists())
                self.assertFalse((self.root / "app").exists())


if __name__ == "__main__":
    unittest.main()
