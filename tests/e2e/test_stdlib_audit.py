"""Regression tests for the installed SDK inventory and release checks."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ecosystem/tools"))
sys.path.insert(0, str(ROOT / "tests/bootstrap"))
import sdk_call_parity as parity
import stdlib_audit as audit
import stdlib_contracts as contracts
import stdlib_reference as reference
import stdlib_trace as trace


def decl(name, receiver="", state="callable"):
    return {"kind": "method" if receiver else "function", "receiver_type": receiver,
            "name": name, "native_state": state, "native": "ok" if state == "callable" else "8:1: missing"}


class AuditChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.baseline = self.root / "baseline.tsv"
        self.baseline.write_text("p\tread\t1\np\tS.write\t0\n")
        self.report = {"p": {"declarations": [decl("read"), decl("write", "@S", "contract-only")]},
                       "p/internal/helper": {"declarations": [decl("read")]}}
        self.expected = {"added": [], "unconfirmed": ["p.S.write"]}

    def counts(self):
        return audit.coverage(self.report, self.baseline, set())

    def test_original_inventory(self):
        rows = audit.read_baseline(audit.BASELINE)
        self.assertEqual((len(rows), sum(rows.values())), (1493, 621))
        history = json.loads(audit.HISTORY.read_text())
        failed = [key for group in history.values() for key in group]
        self.assertCountEqual(failed, [k for k, ok in rows.items() if not ok])
        progress = json.loads(audit.PROGRESS.read_text())
        self.assertTrue(set(progress["unconfirmed"]) <= set(failed))
        self.assertFalse(set(progress["added"]) & set(rows))

    def test_layout_intrinsics(self):
        decls, types, uses = audit.scan_package("unsafe")
        layouts = [d for d in decls if d.heuristic == "intrinsic"]
        self.assertEqual([d.name for d in layouts], ["sizeof", "alignof", "offsetof"])
        self.assertEqual([d.result for d in layouts], ["int"] * 3)
        source, _ = audit.probe_source("unsafe", layouts, types, uses)
        self.assertIn('unsafe.offsetof(AuditLayout, "value")', source)
        self.assertIn('unsafe.sizeof(int)', source)

    def test_sdk_call_requires_a_real_object(self):
        probe = next(parity.probes())
        accepted = subprocess.CompletedProcess([], 0, "", "")
        rejected = subprocess.CompletedProcess([], 1, "", "not implemented")
        with patch.object(parity.subprocess, "run", return_value=accepted):
            with self.assertRaisesRegex(AssertionError, "missing native object"):
                parity.compare(probe, "run", "run", self.root)
        with patch.object(parity.subprocess, "run", side_effect=[accepted, rejected]):
            with self.assertRaisesRegex(AssertionError, "not implemented"):
                parity.compare(probe, "run", "run", self.root)

    def test_sdk_timeout_identifies_call_and_phase(self):
        probe = next(parity.probes())
        accepted = subprocess.CompletedProcess([], 0, "", "")
        with patch.object(parity.subprocess, "run", side_effect=[accepted, subprocess.TimeoutExpired([], 240)]):
            with self.assertRaisesRegex(AssertionError, "build timed out after 240s") as error:
                parity.compare(probe, "run", "run", self.root)
            self.assertIn(probe[0], str(error.exception))

    def test_matching_sdk_rejections_block_release(self):
        out = self.root / "calls.json"
        probes = [("p.f", {"accepted": True, "signature": "f()"}),
                  ("p.S.val", {"accepted": False, "signature": "val() int"})]
        with patch.object(parity, "probes", return_value=probes), \
             patch.object(parity, "compare", side_effect=lambda case, *_: case), \
             patch.object(sys, "argv", ["parity", "--require-callable", "--out", str(out)]), \
             patch("builtins.print"):
            with self.assertRaisesRegex(SystemExit, "required SDK calls rejected"):
                parity.main()
        self.assertEqual(json.loads(out.read_text()), dict(probes))

    def test_groups_and_receivers(self):
        counts = self.counts()
        self.assertFalse(audit.regressions(counts, self.expected))
        self.assertEqual(counts["public"]["total"], 2)
        self.assertEqual(counts["internal"]["total"], 1)
        self.assertEqual(counts["baseline"]["originally_compiled"]["compiled"], 1)
        self.assertEqual(counts["baseline"]["originally_unconfirmed"]["compiled"], 0)
        self.report["p"]["declarations"][1] = decl("write", "&S")
        counts = self.counts()
        self.assertEqual(counts["baseline"]["originally_unconfirmed"]["compiled"], 1)
        self.assertEqual(audit.regressions(counts, self.expected), ["remove closed gap: p.S.write"])
        self.assertFalse(audit.regressions(counts, {"added": [], "unconfirmed": []}))

    def test_swapped_outcomes_do_not_cancel(self):
        rows = audit.read_baseline(self.baseline)
        self.assertEqual(audit.original_failures(self.report, rows), {"missing": ["p.S.write"]})
        self.report["p"]["declarations"] = [decl("read", state="probe-error"), decl("write", "&S")]
        self.assertEqual(self.counts()["baseline"]["compiled"], 1)
        self.assertIn("regressed: p.read", audit.regressions(self.counts(), self.expected))
        with self.assertRaisesRegex(ValueError, "status changed"):
            audit.original_failures(self.report, rows)

    def test_removal_even_if_originally_uncallable(self):
        self.report["p"]["declarations"][1] = decl("replacement")
        problems = audit.regressions(self.counts(), self.expected)
        self.assertIn("removed: p.S.write", problems)
        self.assertIn("record addition: p.replacement", problems)
        with self.assertRaisesRegex(ValueError, "inventory mismatch"):
            audit.original_failures(self.report, audit.read_baseline(self.baseline))

    def test_newly_compiling_symbol_is_protected(self):
        self.report["p"]["declarations"][1] = decl("write", "&S", "probe-error")
        self.assertIn("new failure: p.S.write",
                      audit.regressions(self.counts(), {"added": [], "unconfirmed": []}))

    def test_replay_type_changes_are_explicit(self):
        original = {"p.read": ["", ["int"], "struct { data string }"], "p.S.write": ["@S", [], "int"]}
        digest = hashlib.sha256(json.dumps(original, sort_keys=True).encode()).hexdigest()
        base = audit.read_baseline(self.baseline)
        current = {"p.read": ["", ["int"], "struct { pub data string }"], "p.S.write": ["&S", [], "int?"]}
        changes = {k: {"original": original[k], "current": current[k], "change": "reviewed"} for k in current}
        audit.verify_types(original, base, {}, digest)
        audit.verify_types(current, base, changes, digest)
        with self.assertRaisesRegex(ValueError, "unrecorded"):
            audit.verify_types(current, base, {}, digest)
        with self.assertRaisesRegex(ValueError, "stale"):
            audit.verify_types(original, base, changes, digest)
        with self.assertRaisesRegex(ValueError, "missing"):
            audit.verify_types({}, base, changes, digest)
        current["p.read"][1] = ["string"]
        with self.assertRaisesRegex(ValueError, "previously callable"):
            audit.verify_types(current, base, changes, digest)

    def test_current_types_match_the_original_and_recorded_changes(self):
        baseline = audit.read_baseline(audit.BASELINE)
        report = {name: {"declarations": [vars(d) for d in audit.scan_package(name)[0]]}
                  for name, _ in audit.catalog()}
        audit.verify_types(audit.call_types(report, baseline), baseline,
                           json.loads(audit.CHANGES.read_text()), audit.ORIGINAL_TYPES)

    def test_review_all_source_warnings(self):
        report = {name: {"declarations": [vars(d) for d in audit.scan_package(name)[0]]}
                  for name, _ in audit.catalog() if "/internal/" not in name}
        flagged = {key for key, decl in audit.entry_points(report).items()
                   if decl["heuristic"] in ("stub", "partial")}
        scenarios = {(row["package"] + "." + name, row["test"])
                     for row in json.loads(contracts.MANIFEST.read_text()) for name in row["symbols"]}
        reviewed = set()
        for line in (ROOT / "docs/stdlib/api-review.md").read_text().splitlines():
            if not line.startswith("| `"):
                continue
            package, names, test, reason = [field.strip() for field in line.strip("|").split("|")]
            self.assertTrue(reason, line)
            for name in names.split(", "):
                key = package.strip("`") + "." + name.strip("`")
                self.assertNotIn(key, reviewed)
                self.assertIn((key, test.strip("`")), scenarios)
                reviewed.add(key)
        self.assertEqual(flagged, reviewed)

    def test_invalid_inventory(self):
        for rows in ("", "p\tf\t2", "p\tf\t1\np\tf\t0"):
            self.baseline.write_text(rows)
            with self.assertRaises(ValueError):
                self.counts()
        self.report["p"]["declarations"].append(decl("write", "&S"))
        with self.assertRaisesRegex(ValueError, "duplicate entry point"):
            audit.entry_points(self.report)

    def test_stale_sdk(self):
        sources = self.root / "library"
        sdk = self.root / "share/run/stdlib"
        for directory in (sources, sdk):
            directory.mkdir(parents=True)
            (directory / "packages.txt").write_text("+p\n")
            (directory / "p.run").write_text("package p\n")
        (sources / "p_test.run").write_text("package p\n")
        with patch.object(audit, "STDLIB", sources):
            audit.check_sdk(self.root / "bin/run")
            (sdk / "p.run").write_text("package old\n")
            with self.assertRaisesRegex(ValueError, "p.run"):
                audit.check_sdk(self.root / "bin/run")

    def test_public_factory_probes(self):
        for (package, receiver), factory in audit.FACTORIES.items():
            decls, local, uses = audit.scan_package(package)
            methods = [d for d in decls if d.receiver_type.lstrip("@&") == receiver]
            self.assertTrue(methods, receiver)
            for method in methods:
                source, where = audit.probe_source(package, [method], local, uses)
                self.assertIn(factory, source)
                self.assertIn(f"r0.{method.name}(", source.splitlines()[next(iter(where)) - 1])
                self.assertNotIn(f"var r0 {package.split('/')[-1]}.{receiver}", source)


class BehaviorChecks(unittest.TestCase):
    def test_require_every_scenario(self):
        baseline = {"p.a": True, "p.b": False, "p.removed": False}
        cases = {"p.a": [{"test": "one"}, {"test": "two"}], "p.b": [{"test": "two"}]}
        results = {"one": {"status": "pass"}}
        for status in ("not-run", "skipped", "fail", "pass"):
            if status != "not-run":
                results["two"] = {"status": status}
            report = contracts.summarize(baseline, {"p.a", "p.b", "p.extra"}, cases, results)
            for k in cases:
                self.assertEqual(report["api"][k]["behavior"], status)
            self.assertEqual(report["api"]["p.removed"]["behavior"], "removed")
            self.assertEqual(report["api"]["p.extra"]["behavior"], "no-contract")
            self.assertEqual(report["groups"]["original"]["passed"], 2 if status == "pass" else 0)
            self.assertEqual(report["by_package"]["p"]["total"], 4)
        results["two"] = {"status": "unknown"}
        with self.assertRaisesRegex(ValueError, "unrecognized outcome"):
            contracts.summarize(baseline, {"p.a", "p.b"}, cases, results)

    def test_require_real_importing_clients(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "contracts.json"
            client = Path(tmp) / "driver.run"
            case = {"test": "test_x", "client": "driver", "package": "p",
                    "symbols": ["f"], "expect": "return one"}

            def read(items):
                manifest.write_text(json.dumps(items))
                return contracts.read_cases(manifest, {"p.f"}, {"test_x"})

            code = 'package main\nuse "p"\npub fun main() { p.f() }\n'
            client.write_text(code)
            self.assertIn("p.f", read([case]))
            for rows in [[], [case, case], [dict(case, test="test_missing")],
                         [dict(case, symbols=["lost"])], [dict(case, client="../outside")],
                         [dict(case, indirect=["f"])], [dict(case, indirect=["T.read"])]]:
                with self.assertRaises(ValueError):
                    read(rows)
            for text in [code.replace("main", "p"), code.replace('use "p"', ''),
                         code.replace("p.f()", '/* p.f() */ "p.f()"'),
                         code.replace("p.f()", "call(p.f)")]:
                client.write_text(text)
                with self.assertRaises(ValueError):
                    read([case])
            callback = read([dict(case, callbacks=["f"])])
            self.assertEqual(callback["p.f"][0]["trace"], "entry")
            client.write_text(code.replace("p.f()", "\n    let call = p.f\n    call()"))
            self.assertIn("p.f", read([dict(case, callbacks=["f"])]))
            client.write_text(code.replace("p.f()", "\n    let call = p.f\n"))
            with self.assertRaisesRegex(ValueError, "no call"):
                read([dict(case, callbacks=["f"])])

    def test_require_each_client_and_concrete_receiver(self):
        with tempfile.TemporaryDirectory() as tmp:
            markers = Path(tmp)
            cases = {"p/io.Reader.read": [
                {"test": "test_a", "client": "alpha", "trace": "call"},
                {"test": "test_b", "client": "beta", "trace": "entry"},
            ]}
            results = {name: {"status": "pass"} for name in ("test_a", "test_b")}

            def mark(test, label):
                file = markers / test / label
                file.parent.mkdir(exist_ok=True)
                file.write_text(str(file))
                return file

            def reached():
                return trace.coverage(cases, results, markers)["reached"]

            mark("test_a", "alpha.run#call#p~io.Reader.read")
            mark("test_a", "beta.run#entry#p~io.Reader.read")
            mark("test_b", "beta.run#entry#p~io.Other.read")
            mark("test_b", "beta.run#call#p~io.Reader.read")
            self.assertEqual(reached(), 0)
            marker = mark("test_b", "beta.run#entry#p~io.Reader.read")
            self.assertEqual(reached(), 1)
            results["test_b"]["status"] = "skipped"
            self.assertEqual(reached(), 0)
            results["test_b"]["status"] = "pass"
            marker.write_text("incomplete marker")
            self.assertEqual(reached(), 0)

    def test_guide_and_reference_match_declarations(self):
        groups = reference.declarations()
        self.assertEqual(reference.OUTPUT.read_text(), reference.render(groups))
        self.assertFalse(reference.validate_guide(reference.GUIDE, set(groups)))
        with tempfile.TemporaryDirectory() as tmp:
            guide = Path(tmp) / "guide.md"
            guide.write_text("### `missing`\n### `p`\n### `p`\n")
            self.assertEqual(len(reference.validate_guide(guide, {"p", "q"})), 3)

    def test_skip_and_expected_failure_cannot_pass(self):
        class Examples(unittest.TestCase):
            def test_skip(self):
                self.skipTest("absent platform")

            @unittest.expectedFailure
            def test_expected(self):
                self.fail("fixture")

        with patch("builtins.print"):
            self.assertEqual(contracts.run_test(Examples, "test_skip")[1]["status"], "skipped")
            self.assertEqual(contracts.run_test(Examples, "test_expected")[1]["status"], "fail")


if __name__ == "__main__":
    unittest.main()
