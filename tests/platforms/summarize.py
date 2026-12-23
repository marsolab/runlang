#!/usr/bin/env python3
"""Print a Markdown table of every receipt below a directory (for GITHUB_STEP_SUMMARY)."""
import json
from pathlib import Path
import sys


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    print("| Platform | Runner | Result | Steps ok/failed | Programs ok/failed |\n| --- | --- | --- | --- | --- |")
    bad = 0
    found = sorted(root.rglob("receipt-*.json"))
    for path in found:
        r = json.loads(path.read_text())
        runner = r["runner"]
        label = f"{runner.get('image') or runner.get('os')} {runner.get('arch') or runner.get('machine')} {runner.get('image_version') or ''}".strip()
        bad += r["result"] != "pass"
        print(f"| {r['platform']} | {label} | {r['result']} | {r['steps']['passed']}/{r['steps']['failed']} "
              f"| {r['programs']['passed']}/{r['programs']['failed']} |")
    if not found:
        print("| (no receipts) | | fail | | |")
    return 1 if bad or not found else 0


if __name__ == "__main__":
    sys.exit(main())
