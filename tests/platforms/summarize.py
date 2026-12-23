#!/usr/bin/env python3
"""Print a Markdown table of every receipt below a directory (for GITHUB_STEP_SUMMARY).

  summarize.py DIR [--expect PLATFORM ...]

Each --expect names a platform that must have a receipt. A missing one is listed as
"no receipt" and fails the summary: the job was cancelled (for example, no hosted
runner was acquired) or died before uploading.
"""
import argparse
import json
from pathlib import Path
import sys


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("root", type=Path, nargs="?", default=Path("."))
    cli.add_argument("--expect", action="append", default=[])
    args = cli.parse_args()
    print("| Platform | Runner | Result | Steps ok/failed | Programs ok/failed |\n| --- | --- | --- | --- | --- |")
    bad = 0
    seen = set()
    for path in sorted(args.root.rglob("receipt-*.json")):
        r = json.loads(path.read_text())
        runner = r["runner"]
        label = f"{runner.get('image') or runner.get('os')} {runner.get('arch') or runner.get('machine')} {runner.get('image_version') or ''}".strip()
        bad += r["result"] != "pass"
        seen.add(r["platform"])
        print(f"| {r['platform']} | {label} | {r['result']} | {r['steps']['passed']}/{r['steps']['failed']} "
              f"| {r['programs']['passed']}/{r['programs']['failed']} |")
    for name in args.expect:
        if name not in seen:
            bad += 1
            print(f"| {name} | - | **no receipt** (cancelled, no runner acquired, or crashed) | | |")
    if not seen and not args.expect:
        print("| (no receipts) | | fail | | |")
        bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
