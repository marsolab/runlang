#!/usr/bin/env python3
"""Turn a step log and optional result files into a JSON receipt for one job.

  receipt.py --platform windows-arm64 --log steps.jsonl --results programs.json --output receipt.json

Runner and commit details come from the GitHub Actions environment, falling back
to the local machine so the script can be tried anywhere.
"""
import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time


def git_sha():
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--platform", required=True)
    cli.add_argument("--log", type=Path)
    cli.add_argument("--results", type=Path, action="append", default=[],
                     help="programs.py result file; counted into the totals")
    cli.add_argument("--proves", action="append", default=[], help="what the job demonstrates")
    cli.add_argument("--output", required=True, type=Path)
    args = cli.parse_args()
    steps = []
    if args.log and args.log.exists():
        steps = [json.loads(line) for line in args.log.read_text().splitlines() if line.strip()]
    programs = {"passed": 0, "failed": 0, "files": []}
    for path in args.results:
        if not path.exists():
            programs["failed"] += 1
            programs["files"].append({"file": str(path), "missing": True})
            continue
        data = json.loads(path.read_text())
        programs["passed"] += data.get("passed", 0)
        programs["failed"] += data.get("failed", 0)
        programs["files"].append({"file": path.name, **{k: data[k] for k in ("target", "passed", "failed") if k in data}})
    env = os.environ.get
    receipt = {
        "platform": args.platform,
        "runner": {"os": env("RUNNER_OS"), "arch": env("RUNNER_ARCH"), "name": env("RUNNER_NAME"),
                   "image": env("ImageOS"), "image_version": env("ImageVersion"),
                   "machine": platform.machine(), "system": platform.platform()},
        "commit": env("GITHUB_SHA") or git_sha(),
        "run": {"id": env("GITHUB_RUN_ID"), "attempt": env("GITHUB_RUN_ATTEMPT"), "job": env("GITHUB_JOB"),
                "workflow": env("GITHUB_WORKFLOW")},
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "commands": [{**{k: s[k] for k in ("name", "command", "status", "exit_code", "seconds")},
                     "last_output": s.get("output_tail", "")[-500:]} for s in steps],
        "steps": {"passed": sum(s["status"] == "pass" for s in steps),
                  "failed": sum(s["status"] != "pass" for s in steps)},
        "programs": programs,
        "proves": args.proves,
    }
    receipt["result"] = "pass" if steps and not receipt["steps"]["failed"] and not programs["failed"] else "fail"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps({k: receipt[k] for k in ("platform", "result", "steps", "programs")}))
    # A receipt documents failure too; the job outcome is decided by the steps.
    return 0


if __name__ == "__main__":
    sys.exit(main())
