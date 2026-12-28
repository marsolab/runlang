"""Regression checks for wall-clock and child RSS measurements."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from compare import build_watch, run_process


class ProcessMeasurement(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.watch = build_watch(Path(cls.directory.name))

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_preserves_output_and_environment(self):
        output = b"row\n12 34\n\x00end"
        program = ("import os,sys\n"
                   "assert os.environ['FIXTURE'] == 'words with spaces'\n"
                   "assert os.environ['RUN_MAXPROCS'] == '1'\n"
                   f"sys.stdout.buffer.write({output!r})")
        command = [sys.executable, "-c", program]
        env = dict(os.environ, FIXTURE="words with spaces", RUN_MAXPROCS="8")
        duration, peak, data = run_process(self.watch, command, output, env=env)
        self.assertGreater(duration, 0)
        self.assertGreater(peak, 0)
        self.assertEqual(data, output)
        with self.assertRaises(ValueError):
            run_process(self.watch, command, b"", env=env)

    def test_propagates_failure(self):
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            run_process(self.watch, [sys.executable, "-c", "raise SystemExit(23)"])
        self.assertEqual(failure.exception.returncode, 23)

    @unittest.skipUnless(sys.platform == "linux", "Linux inherits RSS at fork across exec")
    def test_excludes_parent_memory(self):
        # /bin/true starts from the small launcher even with a large Python heap.
        storage = bytearray(32 << 20)
        for page in range(0, len(storage), os.sysconf("SC_PAGESIZE")):
            storage[page] = 1
        _, peak, _ = run_process(self.watch, ["/bin/true"], b"")
        self.assertLess(peak, len(storage) / 1048576)


if __name__ == "__main__":
    unittest.main()
