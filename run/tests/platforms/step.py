#!/usr/bin/env python3
"""Run a command, pass its output through and append a record to a JSON-lines log.

  step.py --log steps.jsonl --name "bootstrap" -- python3 bootstrap/native.py --prefix run-out

The exit status is the command's, so the workflow step fails as usual; receipt.py
later turns the log into the job's receipt. `--dry-run` prints the record only.
"""
import argparse
import json
import subprocess
import sys
import time


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--log", required=True)
    cli.add_argument("--name", required=True)
    cli.add_argument("--dry-run", action="store_true")
    cli.add_argument("command", nargs=argparse.REMAINDER)
    args = cli.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        cli.error("missing command")
    record = {"name": args.name, "command": command}
    if args.dry_run:
        print(json.dumps(record))
        return 0
    start = time.time()
    tail = []
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          errors="replace") as proc:
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            tail = (tail + [line])[-30:]
        status = proc.wait()
    record.update(exit_code=status, status="pass" if status == 0 else "fail",
                  seconds=round(time.time() - start, 1), output_tail="".join(tail)[-4000:])
    with open(args.log, "a") as log:
        log.write(json.dumps(record) + "\n")
    return status


if __name__ == "__main__":
    sys.exit(main())
