"""Replay the compiler fuzz seeds, then mutate them against the installed CLI."""

import argparse
import os
from pathlib import Path
import random
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
EMPTY_MAIN = b"package main\npub fun main() {\n}\n"
HELLO = b'package main\nuse "fmt"\npub fun main() {\n    fmt.println("hello")\n}\n'
SEEDS = {
    "lexer": [EMPTY_MAIN, b"let x = 42\n", b"if x > 5 { } else { }\n", b'"hello world"\n',
              b"// comment\n", b"", b"\x00\xff\n", b"fun foo(a int, b int) int { return a + b }\n",
              b'use "fmt"\nuse "os"\n', b"for i < 10 { i = i + 1 }\n"],
    "parser": [EMPTY_MAIN, HELLO, b"package main\nlet x = 42\npub fun main() {\n    if x > 5 {\n    }\n}\n",
               b"package main\nfun add(a int, b int) int {\n    return a + b\n}\npub fun main() {\n}\n",
               b"", b"type Foo struct {\n    x int\n    y int\n}\n"],
    "pipeline": [EMPTY_MAIN, HELLO, b"package main\npub fun main( {\n"],
}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("target", choices=SEEDS)
    cli.add_argument("--compiler", type=Path, default=Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run")))
    cli.add_argument("--seed", type=int, default=188)
    cli.add_argument("--iterations", type=int, default=64)
    args = cli.parse_args()
    if args.iterations < 0:
        cli.error("iterations must be nonnegative")
    command = {"lexer": "tokens", "parser": "ast", "pipeline": "check"}[args.target]
    seeds = SEEDS[args.target] + [p.read_bytes() for p in sorted((ROOT / "tests/fuzz_corpus").glob("*.run"))]
    rng = random.Random(args.seed)
    compiler = args.compiler.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "input.run"
        for i in range(len(seeds) + args.iterations):
            if i < len(seeds):
                data = seeds[i]
            elif (i - len(seeds)) % 16 == 0:
                # Exercise the original 64 KiB input bound as well as edits close to valid programs.
                length = 65_536 if i == len(seeds) else rng.randrange(65_537)
                data = bytes(rng.randrange(256) for _ in range(length))
            else:
                data = rng.choice(seeds)
                start = rng.randrange(len(data) + 1)
                end = rng.randrange(start, len(data) + 1)
                data = data[:start] + bytes(rng.randrange(256) for _ in range(rng.randrange(64))) + data[end:]
            p.write_bytes(data)
            result = subprocess.run([compiler, command, p], cwd=tmp, timeout=10,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            allowed = (0, 1) if command == "check" else (0,)
            if result.returncode not in allowed or (command == "check" and i in (0, 1) and result.returncode):
                raise AssertionError(f"{command}: seed {args.seed} case {i}, exit {result.returncode}, "
                                     f"{len(data)}-byte input starts {data[:128]!r}: {result.stderr[:500]!r}")
    print(f"{command}: replayed {len(seeds)} seeds and {args.iterations} mutations")


if __name__ == "__main__":
    main()
