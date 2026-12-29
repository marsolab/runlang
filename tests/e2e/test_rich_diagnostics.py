"""Exercise source mapping and terminal styling across a package boundary."""

import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
RUN = Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run")).resolve()


class RichDiagnostics(unittest.TestCase):
    def test_imported_file_spelling_and_color(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "reader").mkdir()
            (work / "main.run").write_text('package main\nuse "reader"\npub fun main() { reader.read() }\n')
            (work / "reader/source.run").write_text(
                'package reader\n' + '\n' * 9 + 'fun measurement() {}\n'
                'pub fun read() {\n    measuremnt()\n}\n'
            )

            def check(*flags):
                result = subprocess.run([RUN, "check", *flags, "main.run"], cwd=work, capture_output=True)
                self.assertEqual((result.returncode, result.stdout), (1, b""), result.stderr)
                return result.stderr

            plain = check("--no-color")
            self.assertNotIn(b"\x1b", plain)
            self.assertIn(b"reader/source.run:13:5\n", plain)
            self.assertIn(b"13 |     measuremnt()\n   |     ^^^^^^^^^^ not found in this scope\n", plain)
            self.assertIn(b"= help: did you mean 'measurement'?\n", plain)

            styled = check()
            self.assertEqual(re.sub(rb"\x1b\[[0-9;]*m", b"", styled), plain)
            self.assertIn(b"\x1b[1;31merror\x1b[0m:", styled)
            self.assertIn(b"\x1b[1;36mhelp\x1b[0m:", styled)
            self.assertIn(b"\x1b[1;31m^^^^^^^^^^ not found in this scope\x1b[0m", styled)


if __name__ == "__main__":
    unittest.main()
