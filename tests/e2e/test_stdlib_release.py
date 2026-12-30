"""Negative and reproducibility checks for the standard library release runner."""
import copy
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ecosystem/tools"))
import stdlib_release as release


class Candidate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()

    def test_determinism_and_source_drift(self):
        src = self.work / "src"
        src.mkdir()
        (src / "a").write_text("input")
        (src / "b").write_text("other")
        (src / "b").chmod(0o755)
        outputs = [self.work / f"{i}.tar" for i in range(2)]
        release.archive_tree(self.work, ["src/a", "src/b"], outputs[0])
        os.utime(src / "a", (5000000, 5000000))
        release.archive_tree(self.work, ["src/b", "src/a"], outputs[1])
        self.assertEqual(*map(release.sha, outputs))
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            release.unpack(outputs[0], "wrong", self.work / "bad")
        tree = self.work / "extracted"
        files = release.unpack(outputs[0], release.sha(outputs[0]), tree)
        release.verify_tree(tree, files)
        self.assertEqual((tree / "src/b").stat().st_mode & 0o777, 0o755)
        (tree / "src/c").write_text("extra")
        with self.assertRaisesRegex(ValueError, "unexpected"):
            release.verify_tree(tree, files)
        (tree / "src/a").write_text("changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            release.verify_tree(tree, files)

    def test_malformed_archives(self):
        for bad in ["", ".", "/absolute", "../x", "src/../x", "./f", "a//b", "a\\b"]:
            with self.assertRaises(ValueError):
                release.member_name(bad)
        archive = self.work / "bad.tar"
        entry = tarfile.TarInfo("link")
        entry.type = tarfile.SYMTYPE
        entry.linkname = "../outside"
        with tarfile.open(archive, "w") as bundle:
            bundle.addfile(entry)
        with self.assertRaisesRegex(ValueError, "unexpected"):
            release.unpack(archive, release.sha(archive), self.work / "target")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            release.archive_tree(self.work, ["a", "a"], self.work / "duplicate.tar")

    def test_no_ambient_installation(self):
        with patch.dict(os.environ, RUN_COMPILER="/old", RUN_RUNTIME_PREFIX="/old",
                                      PYTHONPATH="/other", RUN_STDLIB_TRACE_DIR="/tmp"):
            clean = release.clean_environment(self.work)
        for name in ("RUN_COMPILER", "RUN_RUNTIME_PREFIX", "PYTHONPATH", "RUN_STDLIB_TRACE_DIR"):
            self.assertNotIn(name, clean)

    def test_named_tests_are_counted_in_each_package(self):
        for name in ["a", "b"]:
            folder = self.work / "src/library" / name
            folder.mkdir(parents=True)
            (folder / "case_test.run").write_text('test "empty" (t) {}\nfun test_value() {}\n')
            (folder / "source.run").write_text("fun test_helper() {}\n")
        self.assertEqual(release.declared_tests(self.work), [
            "empty", "empty", "src/library/a/case_test.run::test_value", "src/library/b/case_test.run::test_value"])

    def test_protocol_peers_must_match_the_candidate(self):
        folder = self.work / "tests/e2e/stdlib"
        folder.mkdir(parents=True)
        (folder / "protocol-requirements.txt").write_text("# test dependencies\npeer==1.0\n")
        with patch.object(release.subprocess, "check_output", return_value=b'{"peer": "1.0"}'):
            self.assertEqual(release.protocol_versions(self.work, {}), {"peer": "1.0"})
        with patch.object(release.subprocess, "check_output", return_value=b'{"peer": "0.9"}'):
            with self.assertRaisesRegex(ValueError, "protocol package versions"):
                release.protocol_versions(self.work, {})


class Evidence(unittest.TestCase):
    def test_isolated_checks_need_matching_names_signatures_and_objects(self):
        public = {"p.T.f": "pub fun (t T) f()"}
        good = {"signature": public["p.T.f"], "accepted": True}
        release.check_calls({"p.T.f": good}, public)
        for bad in [{}, {"p.f": good}, {"p.T.f": good, "p.x": good},
                    {"p.T.f": dict(good, signature="pub fun (t T) f() int")},
                    {"p.T.f": dict(good, accepted=False)}, {"p.T.f": dict(good, accepted="false")}]:
            with self.assertRaisesRegex(ValueError, "isolated"):
                release.check_calls(bad, public)

    def test_all_operations_must_run(self):
        cases = ["test_base64", "test_deflate_level_6", "test_gzip_stream", "test_math",
                 "test_tls_bulk", "test_zstd_level_3"]
        log = "".join(f"{name} (__main__.Operations.{name}) ... ok\n" for name in cases)
        log += "Ran 6 tests in 5.2s\n\nOK\n"
        self.assertEqual(release.operation_results(log), cases)
        for bad in [log.replace("test_tls_bulk", "test_math"), log.replace("6 tests", "5 tests"),
                    log.replace("OK", "OK (skipped=1)"), log + "aborted"]:
            with self.assertRaisesRegex(ValueError, "incomplete operational"):
                release.operation_results(bad)

    def test_native_results_must_include_every_pass(self):
        result = "--- PASS: first (0.00s)\n1 passed, 0 failed, 1 total, 0 skipped (73ms)\n"
        self.assertEqual(release.native_results(result), ["first"])
        for log in [result.replace("0 skipped", "1 skipped"), result.replace("1 total", "2 total"),
                    result.replace("0 failed", "1 failed"), result.splitlines()[-1],
                    result + "aborted", "0 passed, 0 failed, 0 total, 0 skipped (5ms)"]:
            with self.assertRaisesRegex(ValueError, "incomplete"):
                release.native_results(log)

    def test_reachability_is_required_for_each_assertion(self):
        test = {"test": "test_x", "trace": "call", "client": "app"}
        tests = {"test_x": {"status": "pass", "diagnostics": []}}
        common = dict(input_sha256="build", packages=[], tests=tests, host="host")
        run = dict(common, inventory_only=False, api={"p.f": {"behavior": "pass", "cases": [test]}})
        visit = dict(test, passed=True, observed=True)
        trace = dict(common, reached=1, total=1, missing=[], api={"p.f": [visit]})
        release.check_scenarios(run, trace)
        for edit in [dict(packages=["partial"]), dict(input_sha256="other"), dict(tests={}),
                     dict(api={"p.f": []}), dict(api={"p.f": [dict(visit, observed=False)]}),
                     dict(api={"p.f": [dict(visit, client="other")]}), dict(missing=["p.f"])]:
            with self.assertRaises(ValueError):
                release.check_scenarios(run, dict(trace, **edit))

    def test_repeat_run_required_per_host(self):
        result = dict(host="host", api_sha256="calls", tests=["case"], traced_tests=["case"],
                      compilation={}, isolated=1, behavior={}, native=["library"], operations=["ops"],
                      traced=1, input_sha256="sdk")
        first = dict(run_id="1", candidate_sha256="rev", replay_sha256="audit",
                     host="host", results=result, compiler_sha256="binary",
                     tools={"cc": {"sha256": "cc1"}}, protocol_versions={"peer": "1.0"})
        second = dict(first, run_id="2")
        self.assertEqual(release.compare([first, second]), {"host": 2})
        with self.assertRaisesRegex(ValueError, "missing verification hosts: other"):
            release.compare([first, second], ["host", "other"])
        for other in [first, dict(second, candidate_sha256="next"), dict(second, compiler_sha256="rebuilt"),
                      dict(second, replay_sha256="changed"),
                      dict(second, results=dict(result, operations=[])),
                      dict(second, results=dict(result, isolated=0)),
                      dict(second, protocol_versions={"peer": "2.0"}),
                      dict(second, tools={"cc": {"sha256": "cc2"}}),
                      dict(second, results=dict(result, tests=["different"])),
                      dict(second, results=dict(result, input_sha256="next")),
                      dict(second, host="other", results=dict(result, host="other"))]:
            with self.assertRaises(ValueError):
                release.compare([first, other])

    def test_evidence_cannot_be_removed_or_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            for name in release.EVIDENCE:
                (out / name).write_text(name)
            report = dict(candidate_sha256="rev", passed=True,
                          checks={step: dict(exit=0) for step in release.CHECKS},
                          evidence={name: release.sha(out / name) for name in release.EVIDENCE})
            bad = copy.deepcopy(report)
            del bad["checks"]["trace"]
            release.write_json(out / "verification.json", bad)
            with self.assertRaisesRegex(ValueError, "checks missing"):
                release.checked_report(out, "rev")
            release.write_json(out / "verification.json", report)
            (out / "behavior.log").write_text("other")
            with self.assertRaisesRegex(ValueError, "changed"):
                release.checked_report(out, "rev")


if __name__ == "__main__":
    unittest.main()
