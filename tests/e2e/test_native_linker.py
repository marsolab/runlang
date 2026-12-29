"""Exercise the native driver and the final-link writer through the installed CLI."""

import os
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
RUN = Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run")).resolve()


@unittest.skipUnless(platform.system() == "Darwin" and platform.machine() == "arm64",
                     "Mach-O arm64 linker")
class NativeLinker(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.zig = shutil.which("zig")
        self.assertIsNotNone(self.zig)
        tools = self.dir / "tools"
        tools.mkdir()
        zig = tools / "zig"
        zig.write_text('#!/bin/sh\ncase " $* " in *" -c "*) ;; *) exit 99 ;; esac\n'
                       'exec "$REAL_ZIG" "$@"\n')
        zig.chmod(0o755)
        self.compile_env = dict(os.environ, PATH=str(tools), REAL_ZIG=self.zig)
        self.link_env = dict(os.environ, PATH="/nonexistent")

    def cli(self, *args, compile=False, check=True):
        result = subprocess.run([RUN, *args], cwd=self.dir, capture_output=True,
                              env=self.compile_env if compile else self.link_env,
                              timeout=90)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        return result

    def object(self, name, text):
        source = self.dir / (name + ".c")
        source.write_text(text)
        out = self.dir / (name + ".o")
        subprocess.run([self.zig, "cc", "-O1", "-c", source, "-o", out], check=True)
        return out

    def test_object_link_with_empty_path(self):
        (self.dir / "math.run").write_text(
            'package math\nlet factor = init()\nfun init() int { return 2 }\n'
            'pub fun twice(x int) int { return x * factor }\n')
        self.cli("build", "-c", "-o", "math.o", "math.run", compile=True)
        main = self.object("entry", """
#include <stdio.h>
extern long run_main__twice(long);
static long (*volatile op)(long) = run_main__twice;
int main(void) { printf("%ld\\n", op(21)); }
""")
        output = self.dir / "linked app"
        self.cli("link", "-o", output, main, "math.o")
        self.assertEqual(subprocess.check_output([output]), b"42\n")
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", output], check=True)
        first = output.read_bytes()
        self.cli("link", "-o", output, main, "math.o")
        self.assertEqual(first, output.read_bytes())

    def test_symbol_difference(self):
        source = self.dir / "span.s"
        source.write_text(".section __TEXT,__const\n.p2align 3\n.globl _span\n_span: .quad _second - _span\n")
        main = self.object("entry", "char second; extern const long span; "
                           "int main(void) { return span != (long)&second - (long)&span; }")
        subprocess.run([self.zig, "cc", "-c", source, "-o", self.dir / "span.o"], check=True)
        self.cli("link", "-o", "app", main, "span.o")
        self.assertEqual(subprocess.run([self.dir / "app"]).returncode, 0)

    def test_archive_selection_reaches_transitive_members(self):
        main = self.object("entry", "extern int answer(void); int main(void) { return answer(); }")
        leaf = self.object("a_long_leaf_member_name", "int leaf(void) { return 43; }")
        call = self.object("call", "extern int leaf(void); int answer(void) { return leaf() - 1; }")
        # The unused member has an unresolved symbol and must stay out of the link.
        unused = self.object("unused", "extern int absent(void); int unused(void) { return absent(); }")
        for fmt in ("darwin", "gnu"):
            with self.subTest(fmt=fmt):
                archive = self.dir / ("lib" + fmt + ".a")
                subprocess.run([self.zig, "ar", "--format=" + fmt, "rcs", archive, leaf, call, unused], check=True)
                self.cli("link", "-o", "app", main, archive)
                self.assertEqual(subprocess.run([self.dir / "app"]).returncode, 42)
                self.assertNotIn(b"_unused", subprocess.check_output(["/usr/bin/nm", self.dir / "app"]))

    def test_compiler_uses_only_compile_mode(self):
        source = ROOT / "tests/e2e/cases/chan_typed_spawn.run"
        expected = [line[len("// expect: "):] for line in source.read_text().splitlines()
                    if line.startswith("// expect: ")]
        result = self.cli("run", "--linker=run", source, compile=True)
        self.assertEqual(result.stdout.decode().splitlines(), expected)
        self.assertEqual(result.stderr, b"")
        (self.dir / "lib_arm64.rasm").write_text("pub fun extra() { nop }\n")
        (self.dir / "entry.run").write_text('package main\nuse "os"\npub fun main() { os.exit(37) }\n')
        self.cli("build", "--linker=run", "--emit-c", "retained.c", "-o", "app", "entry.run", compile=True)
        self.cli("build", "--emit-c-only", "alone.c", "entry.run")
        self.assertEqual((self.dir / "retained.c").read_bytes(), (self.dir / "alone.c").read_bytes())
        self.assertEqual(subprocess.run([self.dir / "app"]).returncode, 37)
        self.assertIn(b"run_main__extra", subprocess.check_output(["/usr/bin/nm", self.dir / "app"]))

    def test_bad_inputs_preserve_destination(self):
        output = self.dir / "app"
        output.write_bytes(b"previous")
        missing = self.object("missing", "extern int absent(void); int main(void) { return absent(); }")
        entry = self.object("entry", "int main(void) { return 0; }")
        malformed = self.dir / "bad.o"
        blob = bytearray(entry.read_bytes())
        struct.pack_into("<I", blob, 36, 0)  # size of first load command
        malformed.write_bytes(blob)
        for args, diagnostic in [([missing], b"_absent"), ([entry, entry], b"duplicate symbol"),
                                 ([malformed], b"BadLoadCommand")]:
            with self.subTest(args=args):
                result = self.cli("link", "-o", output, *args, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(diagnostic, result.stderr)
                self.assertEqual(output.read_bytes(), b"previous")
        alias = self.dir / "alias"
        os.link(entry, alias)
        original = entry.read_bytes()
        self.assertNotEqual(self.cli("link", "-o", alias, entry, check=False).returncode, 0)
        self.assertEqual(entry.read_bytes(), original)


def corpus():
    sys.path.insert(0, str(ROOT / "tests/bootstrap"))
    import backend
    passed = 0
    with tempfile.TemporaryDirectory() as work:
        for source in sorted(backend.CASES.glob("*.run")):
            # Each rejection must leave an empty output directory.
            case = Path(work) / source.stem
            case.mkdir()
            backend.differential(None, RUN, source, case, RUN.parent.parent, flags=("--linker=run",))
            passed += 1
    print(f"Run linker corpus: {passed} passed")


if __name__ == "__main__":
    if sys.argv[1:] == ["--corpus"]:
        corpus()
    else:
        unittest.main()
