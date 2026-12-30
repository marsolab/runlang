#!/usr/bin/env python3
"""Freeze the current Run tree and compare clean, independent standard library checks.

The archive hash identifies the revision even in a dirty checkout. Use only a
trusted local archive. Verification builds and executes code from that archive.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
TOOLS = "ecosystem/tools"
RUNNER = f"{TOOLS}/stdlib_release.py"
PYTHON = sys.executable


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def member_name(name):
    path = PurePosixPath(name)
    require(path.parts and path.as_posix() == name and not path.is_absolute()
            and ".." not in path.parts and "\\" not in name, f"invalid archive path: {name}")
    return path


def archive_tree(root, names, archive):
    """Include exactly the selected regular files. Normalize dates, ownership and permissions."""
    require(names and len(set(names)) == len(names), "empty or duplicate input list")
    with tarfile.open(archive, "x", format=tarfile.PAX_FORMAT) as bundle:
        for name in sorted(names):
            source = root / member_name(name)
            require(source.is_file() and source.resolve() == source, f"missing or linked source: {name}")
            entry = tarfile.TarInfo(name)
            entry.mode = 0o755 if source.stat().st_mode & 0o111 else 0o644
            data = source.read_bytes()
            entry.size = len(data)
            bundle.addfile(entry, io.BytesIO(data))


def unpack(archive, digest, tree):
    require(sha(archive) == digest, "candidate SHA-256 mismatch")
    tree.mkdir()
    files = {}
    with tarfile.open(archive, "r:") as bundle:
        for item in bundle:
            name = item.name
            dest = tree / member_name(name)
            require(item.isfile() and item.mode in (0o644, 0o755), f"unexpected archive member: {name}")
            dest.parent.mkdir(exist_ok=True, parents=True)
            with dest.open("xb") as output, bundle.extractfile(item) as data:
                shutil.copyfileobj(data, output)
            dest.chmod(item.mode)
            files[name] = (sha(dest), item.mode)
    require(files, "empty archive")
    return files


def verify_tree(root, files):
    for name, state in files.items():
        file = root / name
        require(file.resolve() == file and file.is_file() and (sha(file), file.stat().st_mode & 0o777) == state,
                f"source changed: {name}")
    for folder in ("src", "tests", "bootstrap", TOOLS):
        for path in (root / folder).rglob("*"):
            require(not path.is_symlink() and (path.is_dir() or path.relative_to(root).as_posix() in files),
                    f"unexpected file after verification: {path}")


def freeze(out):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT).decode()

    require(Path(git("rev-parse", "--show-toplevel").strip()).resolve() == ROOT, "wrong repository")
    def inventory():
        return sorted(git("ls-files", "--cached", "--others", "--exclude-standard", "-z").rstrip("\0").split("\0"))

    base = git("rev-parse", "HEAD").strip()
    names = inventory()
    out.mkdir(parents=True)
    archive = out / "candidate.tar"
    archive_tree(ROOT, names, archive)
    digest = sha(archive)
    with tempfile.TemporaryDirectory() as tmp:
        expected = unpack(archive, digest, Path(tmp) / "tree")
        for name, (value, mode) in expected.items():
            current = ROOT / name
            require(sha(current) == value and bool(current.stat().st_mode & 0o111) == bool(mode & 0o111),
                    f"input changed while freezing: {name}")
    require(inventory() == names and git("rev-parse", "HEAD").strip() == base,
            "source inventory changed while freezing")
    write_json(out / "candidate.json", {"sha256": digest, "files": len(names),
                                        "base_commit": base,
                                        "dirty": bool(git("status", "--porcelain"))})
    print(digest)


def native_results(log):
    summary = re.search(r"(?m)^(\d+) passed, 0 failed, (\d+) total, 0 skipped \(\d+ms\)\s*\Z", log)
    names = re.findall(r"(?m)^--- PASS: (.+) \([\d.]+s\)$", log)
    require(summary and len(names) == int(summary[1]) == int(summary[2]) > 0, "incomplete native test results")
    return sorted(names)


def declared_tests(root):
    """Independent inventory of the named and legacy tests in the shipped library."""
    names = []
    for file in (root / "src/library").rglob("*_test.run"):
        text = file.read_text()
        names.extend(re.findall(r'(?m)^[ \t]*test[ \t]+"([^"\n]+)"', text))
        legacy = re.findall(r"(?m)^[ \t]*(?:pub[ \t]+)?fun[ \t]+(test_\w+)[ \t]*\(", text)
        names.extend(f"{file.relative_to(root).as_posix()}::{name}" for name in legacy)
    # A test name can occur in more than one package.
    return sorted(names)


def operation_results(log):
    cases = sorted(re.findall(r"(?m)^(test_\w+) \(__main__\.Operations(?:\.\1)?\) \.\.\. ", log))
    require(cases == ["test_base64", "test_deflate_level_6", "test_gzip_stream", "test_math",
                      "test_tls_bulk", "test_zstd_level_3"]
            and re.search(r"Ran 6 tests in [\d.]+s\s+OK\s*\Z", log), "incomplete operational checks")
    return cases


def check_scenarios(behavior, trace):
    require(not behavior["inventory_only"] and not behavior["packages"] and not trace["packages"],
            "partial execution report")
    require(behavior["input_sha256"] and behavior["input_sha256"] == trace["input_sha256"]
            and behavior["host"] == trace["host"], "different SDKs, sources or hosts")
    require(behavior["api"] and behavior["api"].keys() == trace["api"].keys(), "different API inventories")
    require(trace["reached"] == trace["total"] == len(behavior["api"]) and not trace["missing"],
            "incomplete client traces")
    expected = set()
    for key, row in behavior["api"].items():
        require(row["behavior"] == "pass" and row["cases"], f"unverified behavior: {key}")
        visits = trace["api"][key]
        require(len(visits) == len(row["cases"]), f"missing visits: {key}")
        for case, visit in zip(row["cases"], visits):
            require(visit["observed"] and visit["passed"]
                    and all(visit[k] == case[k] for k in ("client", "test", "trace")), f"missing trace: {key}")
            expected.add(case["test"])
    require(expected == trace["tests"].keys() and expected <= behavior["tests"].keys(), "missing test results")
    for report in (behavior, trace):
        for test, result in report["tests"].items():
            require(result["status"] == "pass" and not result["diagnostics"], f"unsuccessful check: {test}")


def check_calls(calls, public):
    require(public and calls.keys() == public.keys(), "different isolated SDK call inventory")
    for key, signature in public.items():
        row = calls[key]
        require(row["accepted"] is True and row["signature"] == signature, f"unconfirmed isolated call: {key}")


def measurements(out):
    def read(name):
        return json.loads((out / name).read_text())

    coverage = read("stdlib_coverage.json")
    behavior = read("stdlib_behavior.json")
    trace = read("stdlib_trace.json")
    check_scenarios(behavior, trace)
    baseline = coverage["baseline"]
    require(not baseline["removed"] and not baseline["regressions"], "removed or regressed original calls")
    compiled = {}
    for package, info in read("stdlib_audit.json").items():
        for decl in info["declarations"]:
            if decl["kind"] not in ("function", "method"):
                continue
            receiver = decl["receiver_type"].lstrip("&@").strip()
            key = ".".join(s for s in (package, receiver, decl["name"]) if s)
            require(key not in compiled and decl["native_state"] == "callable", f"unconfirmed call: {key}")
            compiled[key] = decl["signature"]

    public = {k for k in compiled if "/internal/" not in k}
    require(public == behavior["api"].keys(), "compile and behavior inventories differ")
    isolated = read("stdlib_calls.json")
    check_calls(isolated, {k: compiled[k] for k in public})
    for group, keys in (("public", public), ("internal", compiled.keys() - public)):
        require(coverage[group] == {"compiled": len(keys), "total": len(keys), "missing": []},
                f"inconsistent {group} compilation counts")
    added = {key for key, row in behavior["api"].items() if row["originally_compiled"] is None}
    require(sorted(added) == baseline["added"], "different added calls")
    for group, count in (("original", 1493), ("originally_compiled", 621),
                         ("originally_unconfirmed", 872), ("added", len(added))):
        if group != "added":
            calls = baseline if group == "original" else baseline[group]
            require(calls["total"] == calls["compiled"] == count and not calls["missing"],
                    f"incomplete compilation: {group}")
        runs = behavior["groups"][group]
        require(runs["total"] == runs["with_contract"] == runs["passed"] == count,
                f"incomplete behavior: {group}")
    return {"host": behavior["host"], "input_sha256": behavior["input_sha256"],
            "trace_compiler_sha256": trace["trace_compiler_sha256"],
            "compilation": coverage, "isolated": len(isolated),
            "behavior": behavior["groups"], "traced": trace["reached"],
            "tests": sorted(behavior["tests"]), "traced_tests": sorted(trace["tests"]),
            "native": native_results((out / "native.log").read_text()),
            "operations": operation_results((out / "operations.log").read_text()),
            "api_sha256": hashlib.sha256(json.dumps(
                [compiled, isolated, behavior["api"], trace["api"]], sort_keys=True).encode()).hexdigest()}


def clean_environment(work):
    home, temp = work / "home", work / "tmp"
    home.mkdir()
    temp.mkdir()
    env = dict(HOME=str(home), TMPDIR=str(temp), PATH=os.environ["PATH"], TZ="UTC",
               PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", PYTHONUTF8="1", RUN_MAXPROCS="4")
    for key in ("RUN_PROTOCOL_PYTHON", "RUN_TLS_PYTHON", "RUN_MATH_PYTHON", "RUN_H2SPEC"):
        if key in os.environ:
            env[key] = str(Path(os.environ[key]).absolute())
    return env


def tools(env):
    paths = {"protocol_python": env.get("RUN_PROTOCOL_PYTHON", PYTHON),
             "tls_python": env.get("RUN_TLS_PYTHON", PYTHON),
             "math_python": env.get("RUN_MATH_PYTHON", env.get("RUN_PROTOCOL_PYTHON", PYTHON)),
             "h2spec": env.get("RUN_H2SPEC", "h2spec"), "python": PYTHON,
             "clang": "clang", "cc": "cc", "zstd": "zstd", "openssl": "openssl", "node": "node"}
    result = {}
    for key, name in paths.items():
        path = shutil.which(name, path=env["PATH"])
        require(path, f"required executable not found: {name}")
        result[key] = {"path": path, "sha256": sha(Path(path))}
    versions = subprocess.check_output(
        [result["math_python"]["path"], "-c", "import gmpy2; print(gmpy2.version(), gmpy2.mpfr_version())"],
        env=env, text=True, timeout=30).strip()
    require(versions.startswith("2.3.2 MPFR "), "set RUN_MATH_PYTHON to Python with gmpy2==2.3.2")
    result["math_python"]["versions"] = versions
    return result


def protocol_versions(root, env):
    requirements = root / "tests/e2e/stdlib/protocol-requirements.txt"
    expected = dict(line.strip().split("==") for line in requirements.read_text().splitlines()
                    if line.strip() and not line.lstrip().startswith("#"))
    program = ("import importlib.metadata as m, json, sys; "
               "print(json.dumps({p: m.version(p) for p in sys.argv[1:]}))")
    actual = json.loads(subprocess.check_output(
        [env.get("RUN_PROTOCOL_PYTHON", PYTHON), "-c", program, *expected],
        env=env, cwd=root, timeout=30))
    require(expected and expected == actual, f"protocol package versions: expected {expected}, got {actual}")
    return actual


def verify(archive, digest, replay, out, jobs):
    require(jobs > 0, "jobs must be positive")
    require(replay.is_file(), "missing historical audit")
    out.mkdir(parents=True)
    record = {"run_id": uuid.uuid4().hex, "started": datetime.now(timezone.utc).isoformat(),
              "candidate_sha256": digest, "replay_sha256": sha(replay),
              "host": platform.system() + "-" + platform.machine(), "checks": {}, "passed": False}
    try:
        with tempfile.TemporaryDirectory(prefix="run-rc-") as tmp:
            work = Path(tmp).resolve()
            root, sdk = work / "source", work / "sdk"
            files = unpack(archive, digest, root)
            require((root / RUNNER).read_bytes() == Path(__file__).read_bytes(),
                    "use the runner from the candidate")
            env = clean_environment(work)
            record["tools"] = tools(env)
            record["protocol_versions"] = protocol_versions(root, env)

            def check(label, *command, native=False):
                log = out / (label + ".log")
                start = time.monotonic()
                print(f"Checking {label}", flush=True)
                execution = dict(env)
                if native:
                    execution["PATH"] = ""
                if label == "audit":
                    execution["RUN_MAXPROCS"] = "1"
                with log.open("xb") as output:
                    result = subprocess.run(command, cwd=root, env=execution, stdout=output,
                                            stderr=subprocess.STDOUT, timeout=7200)
                record["checks"][label] = {"command": list(map(str, command)), "exit": result.returncode,
                                           "seconds": round(time.monotonic() - start, 3)}
                require(result.returncode == 0, f"{label} failed, see {log}")
                if label in UNIT_TESTS:
                    require(re.search(r"Ran [1-9]\d* tests? in [\d.]+s\s+OK\s*\Z", log.read_text()),
                            f"empty, skipped or incomplete unittest results: {log}")

            check("replay", PYTHON, f"{TOOLS}/stdlib_audit.py", "--verify-replay", replay)
            check("reference", PYTHON, f"{TOOLS}/stdlib_reference.py")
            check("bootstrap", PYTHON, "bootstrap/native.py", "--prefix", sdk)
            compiler = sdk / "bin/run"
            record["compiler_sha256"] = sha(compiler)
            env.update(RUN_COMPILER=str(compiler), RUN_RUNTIME_PREFIX=str(sdk))
            rebuilt = work / "generation3"
            check("rebuild", compiler, "build", "-o", rebuilt, "src/compiler", native=True)
            require(sha(rebuilt) == record["compiler_sha256"], "compiler generations 2 and 3 differ")
            # The browser distribution embeds the installed library sources.
            browser = work / "run-playground.wasm"
            check("playground", PYTHON, f"{TOOLS}/build_playground.py", "--compiler", sdk / "bin/run-seed",
                  "--runtime-prefix", sdk, "--output", browser)
            require(sha(browser) == sha(root / "website/public/run-playground.wasm"),
                    "the browser compiler differs from the shipped WebAssembly module")
            check("browser", record["tools"]["node"]["path"], "website/tests/wasm.mjs", browser)
            for name in UNIT_TESTS:
                check(name, PYTHON, f"tests/e2e/test_{name}.py")
            # The instrumented compiler only runs after the production tests.
            with ThreadPoolExecutor(max_workers=min(3, jobs)) as pool:
                checks = [
                    pool.submit(check, "audit", PYTHON, f"{TOOLS}/stdlib_audit.py", "--out", out,
                                "--check-regressions", "--require-callable", "--jobs", str(max(1, jobs // 2))),
                    pool.submit(check, "native", compiler, "test", "-v", "src/library", native=True),
                    pool.submit(check, "behavior", PYTHON, f"{TOOLS}/stdlib_contracts.py", "--out", out,
                                "--require-complete", "--jobs", str(max(1, (jobs - 1) // 2))),
                ]
                for result in checks:
                    result.result()
            require(native_results((out / "native.log").read_text()) == declared_tests(root),
                    "native test inventory differs from the library sources")
            check("trace", PYTHON, f"{TOOLS}/stdlib_trace.py", "--out", out, "--jobs", str(min(6, jobs)))
            check("operations", record["tools"]["math_python"]["path"], "-u",
                  "tests/e2e/stdlib/operations.py", "-v")
            check("calls", PYTHON, "tests/bootstrap/sdk_call_parity.py", "--compiler", compiler,
                  "--jobs", str(jobs), "--require-callable", "--out", out / "stdlib_calls.json")
            record["results"] = measurements(out)
            require(record["host"] == record["results"]["host"], "host changed")
            require(sha(compiler) == record["compiler_sha256"], "compiler changed")
            require(tools(env) == record["tools"] and protocol_versions(root, env) == record["protocol_versions"],
                    "verification tools changed during execution")
            require(sha(archive) == digest and sha(replay) == record["replay_sha256"], "input archive or replay changed")
            verify_tree(root, files)
            record["passed"] = True
    finally:
        record["finished"] = datetime.now(timezone.utc).isoformat()
        record["evidence"] = {p.name: sha(p) for p in out.iterdir() if p.is_file()}
        write_json(out / "verification.json", record)
    print(f"Clean verification passed for {digest} on {record['host']}")


UNIT_TESTS = ("stdlib_audit", "stdlib_release", "sdk_interfaces", "native_contract_checks")
CHECKS = {"replay", "reference", "bootstrap", "rebuild", "playground", "browser",
          "audit", "native", "behavior", "trace", "operations", "calls", *UNIT_TESTS}
EVIDENCE = {label + ".log" for label in CHECKS} | {
    "stdlib_audit.json", "stdlib_coverage.json", "stdlib_behavior.json", "stdlib_trace.json", "stdlib_calls.json",
}


def checked_report(out, digest):
    report = json.loads((out / "verification.json").read_text())
    require(report["candidate_sha256"] == digest and report["passed"] is True, f"wrong or failed candidate: {out}")
    require(report["checks"].keys() == CHECKS and all(t["exit"] == 0 for t in report["checks"].values()),
            f"checks missing or failed: {out}")
    require(report["evidence"].keys() == EVIDENCE, f"incomplete evidence: {out}")
    for name, expected in report["evidence"].items():
        require(sha(out / name) == expected, f"evidence changed: {out / name}")
    require(measurements(out) == report["results"], f"invalid result summary: {out}")
    return report


def compare(reports, required_hosts=()):
    require(len(reports) > 1 and len({r["run_id"] for r in reports}) == len(reports),
            "need at least two independent runs")
    hosts = {}
    for report in reports:
        result = report["results"]
        host = result["host"]
        require(host == report["host"], "wrong host label")
        require(report["candidate_sha256"] == reports[0]["candidate_sha256"], "candidate changed")
        require(report["replay_sha256"] == reports[0]["replay_sha256"], "historical audit changed")
        require(report["protocol_versions"] == reports[0]["protocol_versions"], "protocol versions changed")
        # Compilation and behavior must match across hosts. Native executable
        # hashes and SDK fingerprints are comparable within a host target.
        for name in ("api_sha256", "compilation", "isolated", "behavior", "tests", "traced_tests",
                     "traced", "native", "operations"):
            require(result[name] == reports[0]["results"][name], f"{name} changed on {host}")
        hosts.setdefault(host, []).append(report)
    missing = set(required_hosts) - hosts.keys()
    require(not missing, "missing verification hosts: " + ", ".join(sorted(missing)))
    for host, group in hosts.items():
        require(len(group) > 1, f"missing repeat run for {host}")
        def tool_hashes(run):
            return {k: (v["sha256"], v.get("versions")) for k, v in run["tools"].items()}

        for report in group[1:]:
            require(tool_hashes(group[0]) == tool_hashes(report), f"verification tools changed on {host}")
            require(group[0]["compiler_sha256"] == report["compiler_sha256"]
                    and group[0]["results"] == report["results"], f"nonreproducible build or test on {host}")
    return {host: len(group) for host, group in hosts.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    snapshot = commands.add_parser("freeze", help="archive tracked and nonignored untracked files")
    snapshot.add_argument("--out", type=Path, required=True)
    run = commands.add_parser("verify", help="bootstrap and check the archive in an empty directory")
    run.add_argument("--archive", type=Path, required=True)
    run.add_argument("--sha256", required=True)
    run.add_argument("--replay", type=Path, required=True, help="original 73847f1 stdlib_audit.json")
    run.add_argument("--out", type=Path, required=True, help="new directory for evidence")
    run.add_argument("--jobs", type=int, default=7)
    diff = commands.add_parser("compare", help="check the evidence and compare independent verifications")
    diff.add_argument("--sha256", required=True)
    diff.add_argument("--require-host", action="append", default=[],
                      help="require repeat runs for this system-machine pair, e.g. Linux-aarch64 (repeatable)")
    diff.add_argument("reports", nargs="+", type=Path, help="verification directories")
    args = parser.parse_args()
    try:
        if args.command == "freeze":
            freeze(args.out.resolve())
        elif args.command == "verify":
            verify(args.archive.resolve(), args.sha256, args.replay.resolve(), args.out.resolve(), args.jobs)
        else:
            reports = [checked_report(out, args.sha256) for out in args.reports]
            hosts = compare(reports, args.require_host)
            print(json.dumps({"candidate_sha256": args.sha256, "verified_runs": hosts,
                              "results": reports[0]["results"]["behavior"]}, indent=2))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, tarfile.TarError) as error:
        parser.exit(1, f"Standard library release check failed: {error}\n")


if __name__ == "__main__":
    main()
