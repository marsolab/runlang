"""Check the comparison rules without running timed workloads."""

import csv
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import compare
import report


class ReportTests(unittest.TestCase):
    def test_intervals_keep_pairs_and_require_enough_rounds(self):
        self.assertIsNone(report.paired_changes([1, 2], [1, 0]))
        self.assertIsNone(report.paired_changes([1, 2], [1]))
        self.assertEqual(report.paired_changes([2] * 5, [1] * 5), (100, None, None))
        self.assertEqual(report.paired_changes([2, 2, 4, 4, 3, 2], [2] * 6), (25, 0, 100))
        # The central 9 out of 15 ordered values cover the population median
        # with probability 1 - 2*(1+15+105+455)/32768 under the sign model.
        self.assertEqual(report.median_rank(15), 3)
        data = {"language": {"Run_c": [{"v": n} for n in (8, 4, 4, 4, 4, 8)],
                             "C_c": [{"v": n} for n in (8, 2, 2, 2, 2, 8)]}}
        self.assertEqual(report.paired(data, "language", "c", "v", "C"), (100, 0, 100))

    def test_mixed_traces(self):
        for op, function in (("edge_equal", "memcmp"), ("disjoint", "memmove"),
                             ("edge_left", "memmove"), ("edge_copy", "memcpy"), ("edge_zero", "memset")):
            self.assertEqual(report.group("mixed", f"mixed_{op}_512"), function)

    def test_legacy_kernel_comparison(self):
        self.assertEqual(report.sample_key("kernels", "C", "_native"), "C")
        self.assertEqual(report.sample_key("language", "C", "_native"), "C_native")
        inputs = {"kernels": {"Run_native": [{"copy_8_0": 1}] * 9, "C": [{"copy_8_0": 2}] * 9}}
        self.assertEqual(report.paired(inputs, "kernels", "native", "copy_8_0", "C"), (-50,) * 3)

    def test_link_variants(self):
        settings = {"fresh_rounds": 0}
        self.assertNotIn("system_link", list(report.suites(settings)))
        settings["libgcc_sha256"] = "test"
        self.assertTrue({"system_link", "system_access"} <= set(report.suites(settings)))
        self.assertEqual(report.group("system_access", "large_write"), "large")
        with patch.object(compare.sys, "platform", "linux"), patch.object(
                compare.subprocess, "check_output", return_value=(
                    "  U memcmp@GLIBC_2.17\n001 t memset\n002 T run_memcpy\n  U __memcpy_chk\n")):
            self.assertEqual(compare.memory_symbols("test"), {"memcmp": "import", "memset": "local"})
        with patch.object(compare.sys, "platform", "darwin"), patch.object(
                compare.subprocess, "check_output", return_value=" U _memmove\n  U ___memset_chk\n"):
            self.assertEqual(compare.memory_symbols("test"), {"memmove": "import"})

    def test_allocator_units(self):
        self.assertEqual(report.unit("access", "large_grow"), "ns")
        self.assertEqual(report.unit("access", "large_write_blocks"), "count")
        self.assertEqual(report.unit("access", "large_read_peak_MiB"), "MiB")

    def test_median_and_mad(self):
        self.assertEqual(report.summary([1, 2, 4, 9]), (3, 1.5))
        for value in (-1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                report.summary([value])

    def test_thresholds_and_missing_baselines(self):
        values = {"C": (100, 1), "Run": (106, 2)}
        self.assertEqual(report.flag(values, "C"), "within band")
        values["Run"] = (103, 0)
        self.assertEqual(report.flag(values, "C"), "within band")
        values["Run"] = (96, 0)
        self.assertEqual(report.flag(values, "C"), "lower")
        self.assertAlmostEqual(report.change(values, "C"), -4)
        self.assertIsNone(report.change(values, "Port"))
        values["C"] = (0, 0)
        self.assertIsNone(report.change(values, "C"))

    def test_opposite_regressions_stay_separate(self):
        cases = [
            ("extended", "abi", "copy_8_0", "ns", {"C": (10, 0), "Run": (4, 0)}),
            ("extended", "abi", "copy_8_1", "ns", {"C": (10, 0), "Run": (14, 0)}),
            ("heap", "native", "peak_bytes", "bytes", {"C": (10, 0), "Run": (20, 0)}),
        ]
        entry, = report.bands(cases)
        self.assertEqual(entry[2:7], ("memcpy", "C", "1", "0", "1"))
        with tempfile.TemporaryDirectory() as d:
            table = Path(d) / "all.csv"
            report.spreadsheet(table, cases)
            with table.open() as source:
                rows = list(csv.DictReader(source))
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]["run_vs_C_pct"], "-60.0")
            self.assertEqual(rows[1]["run_vs_C_pct"], "40.0")
            self.assertEqual(rows[2]["unit"], "bytes")
            self.assertEqual(rows[2]["run_vs_First_pct"], "")

    def test_partial_runs_are_rejected(self):
        session = {"environment": {"rounds": 2, "installations": {"C": {}, "First": {}, "Run": {}}},
                   "extended": {label: [{"copy_8_1": 1}] * 2 for label in ("C", "First", "Run", "libc")}}
        with self.assertRaisesRegex(ValueError, "missing libc"):
            next(report.rows(dict(session, extended={**session["extended"], "libc": [{"other": 1}] * 2})))
        session["extended"]["Run"].pop()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            next(report.rows(session))
        del session["extended"]["C"]
        with self.assertRaisesRegex(ValueError, "missing extended"):
            next(report.rows(session))


if __name__ == "__main__":
    unittest.main()
