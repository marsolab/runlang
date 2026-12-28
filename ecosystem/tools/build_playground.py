"""Assemble an in-memory stdlib and compile the browser reactor directly with Run."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


ECOSYSTEM = Path(__file__).resolve().parents[1]


def embed_stdlib(prefix: Path, destination: Path):
    stdlib = prefix / "share/run/stdlib"
    paths = [stdlib / "packages.txt"]
    paths.extend(p for p in stdlib.rglob("*.run") if not p.name.endswith("_test.run"))
    with destination.open("w", encoding="utf8", newline="\n") as module:
        print("package main\n\nfun playgroundAssets(g &PackageGraph) {", file=module)
        for path in sorted(paths):
            name = json.dumps("/share/run/stdlib/" + path.relative_to(stdlib).as_posix())
            contents = json.dumps(path.read_bytes().decode(), ensure_ascii=False).replace("\\u0000", "\\0")
            print(f"    g.embeddedPaths = append(g.embeddedPaths, {name})", file=module)
            print(f"    g.embeddedFiles[{name}] = {contents}", file=module)
        print("}", file=module)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", required=True, type=Path)
    parser.add_argument("--runtime-prefix", required=True, type=Path)
    parser.add_argument("--project", type=Path, default=ECOSYSTEM)
    parser.add_argument("--sources", type=Path, default=ECOSYSTEM.parent / "run/src/compiler")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    prefix = args.runtime_prefix.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".playground-", dir=output.parent) as tmp:
        work = Path(tmp)
        package = work / "package"
        package.mkdir()
        for path in sorted(args.sources.glob("*.run")):
            if path.name != "main.run" and not path.name.endswith("_test.run"):
                shutil.copyfile(path, package / path.name)
        for path in sorted((args.project / "tools/playground").glob("*.run")):
            if not path.name.endswith("_test.run"):
                shutil.copyfile(path, package / ("playground_" + path.name))
        embed_stdlib(prefix, package / "playground_assets.run")
        wasm = work / "playground.wasm"
        subprocess.run(
            [args.compiler.resolve(), "build", "--shared", "--target", "wasm32-freestanding",
             "--runtime-prefix", prefix, "-o", wasm, package],
            check=True, env={**os.environ, "PATH": ""}
        )
        os.replace(wasm, output)


if __name__ == "__main__":
    main()
