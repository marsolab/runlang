"""Count external allocation requests by the app and runtime in untimed copies."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from compare import compile_caller, prepare_source


def redirect(objcopy, source, destination=None):
    prefix = "_" if sys.platform == "darwin" else ""
    names = ["malloc", "calloc", "realloc", "free", "memcpy", "memmove"]
    if destination is None:
        names.append("os_exit")
    cmd = [objcopy]
    for name in names:
        original = "run_os_exit" if name == "os_exit" else name
        cmd.extend(["--redefine-sym", f"{prefix}{original}={prefix}trace_{name}"])
    subprocess.run([*cmd, source, *([destination] if destination else [])], check=True)


def profile(executable, arguments, expected, repetitions, output=None):
    samples = []
    signature = None
    for _ in range(repetitions):
        if output:
            output.unlink(missing_ok=True)
        raw = subprocess.check_output([executable, *arguments], timeout=240,
                                      env=dict(os.environ, RUN_MAXPROCS="1"))
        if not raw.startswith(expected):
            raise RuntimeError(f"incorrect program output from {executable}")
        if output:
            content = output.read_bytes()
            digest = hashlib.sha256(content).hexdigest()
            if not content or signature not in (None, digest):
                raise RuntimeError(f"inconsistent compilation by {executable}")
            signature = digest
        row = {k: int(v) for k, v in (line.split() for line in raw[len(expected):].decode().splitlines())}
        row["requests"] = row["malloc"] + row["calloc"] + row["realloc"]
        if not row["requests"] or not row["peak_bytes"] or row["peak_bytes"] < row["remaining_bytes"]:
            raise RuntimeError(f"missing or inconsistent heap profile from {executable}")
        samples.append(row)
    if any(row != samples[0] for row in samples):
        raise RuntimeError(f"allocation counts changed between repetitions of {executable}: {samples}")
    return samples[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", nargs="+", help="label=/path/to/installed/prefix")
    parser.add_argument("--stage1", type=Path, required=True, help="fixed compiler source tree")
    parser.add_argument("--compiler", action="store_true", help="also profile stage1 translating identifiers.run")
    parser.add_argument("--objcopy", default="llvm-objcopy")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.repeat < 2:
        parser.error("at least two independent runs are required")
    prefixes = {k: Path(p).resolve() for k, p in (s.split("=", 1) for s in args.prefix)}
    stage = args.stage1.resolve()
    results = {}
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        corpus, expected = prepare_source(stage, root)
        for i, (name, prefix) in enumerate(prefixes.items()):
            work = root / str(i)
            work.mkdir()
            for archive in ("librunrt.a", "librunxev.a"):
                redirect(args.objcopy, prefix / "lib" / archive, work / archive)
            for backend in ("c", "native"):
                exe = work / backend
                options = dict(source="allocations.c", kernel=backend, flags=["-DRUN_TRACE_HEAP"],
                               instrument=lambda obj: redirect(args.objcopy, obj), library_dir=work)
                compile_caller(prefix, exe, program="identifiers.run", **options)
                results[f"{name}_{backend}"] = profile(exe, [corpus], expected, args.repeat)
                if args.compiler:
                    tool = work / f"compiler_{backend}"
                    compile_caller(prefix, tool, program=stage, **options)
                    output = work / "output.c"
                    # All compiler instances translate the same client using
                    # the first SDK's stdlib. Runtime libraries still vary.
                    arguments = ["build", "--runtime-prefix", next(iter(prefixes.values())),
                                 "--emit-c-only", output, Path(__file__).with_name("identifiers.run").resolve()]
                    results[f"{name}_{backend}_compiler"] = profile(tool, arguments, b"", args.repeat, output)
                args.out.write_text(json.dumps(results, indent=2) + "\n")
    print("program requests bytes peak blocks")
    for name, row in results.items():
        print(name, row["requests"], row["requested_bytes"], row["peak_bytes"], row["peak_blocks"])


if __name__ == "__main__":
    main()
