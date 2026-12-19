"""Build the browser reactor with a host-native Run compiler and Zig 0.16."""

import argparse
import json
from pathlib import Path
import os
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
EXPORTS = ("alloc", "dealloc", "getResultPtr", "getResultLen", "check", "tokenize", "parse", "format", "run")


def embed_stdlib(prefix: Path, destination: Path):
    stdlib = prefix / "share/run/stdlib"
    catalog = stdlib / "packages.txt"
    paths = [catalog]
    paths.extend(p for p in stdlib.rglob("*.run") if not p.name.endswith("_test.run"))
    entries = []
    with destination.open("w", encoding="utf8") as header:
        for index, path in enumerate(sorted(paths)):
            # Adjacent C literals keep line lengths bounded and preserve UTF-8.
            contents = path.read_bytes()
            print(f"static const char asset_{index}[] =", file=header)
            for offset in range(0, max(len(contents), 1), 64):
                chunk = contents[offset:offset + 64]
                print('"' + "".join(f"\\x{b:02x}" for b in chunk) + '"', file=header)
            print(";", file=header)
            virtual_path = "/share/run/stdlib/" + path.relative_to(stdlib).as_posix()
            entries.append(f"    {{{json.dumps(virtual_path)}, asset_{index}, sizeof(asset_{index}) - 1}},")
        print("static const playground_file_t files[] = {", *entries, "};", sep="\n", file=header)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", required=True, type=Path)
    parser.add_argument("--runtime-prefix", required=True, type=Path)
    parser.add_argument("--project", type=Path, default=ROOT)
    parser.add_argument("--sources", type=Path, default=ROOT / "stage1")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--zig", default="zig")
    args = parser.parse_args()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".playground-", dir=output.parent) as tmp:
        work = Path(tmp)
        package = work / "package"
        package.mkdir()
        for path in sorted(args.sources.glob("*.run")):
            if not path.name.endswith("_test.run"):
                shutil.copyfile(path, package / path.name)
        shutil.copyfile(args.project / "tools/playground/frontend.run", package / "playground_frontend.run")
        subprocess.run(
            [args.compiler.resolve(), "build", "--emit-c-only", work / "frontend.c",
             "--runtime-prefix", args.runtime_prefix.resolve(), package], check=True
        )

        embed_stdlib(args.runtime_prefix, work / "stdlib.inc")
        runtime = args.project / "src/runtime"
        api = work / "api.o"
        subprocess.run(
            [args.zig, "build-obj", args.project / "src/wasm.zig", "-target", "wasm32-wasi",
             "-O", "ReleaseSmall", "-lc", "-I", runtime, f"-femit-bin={api}"], check=True
        )
        # Only the in-memory primitives reachable from the frontend are linked.
        # The reactor has its own synchronous entry points and no WASI handles.
        # Define the descriptor stubs before any object references stderr.
        # Otherwise WASI libc can load lseek and writev from its archive first.
        cc = [args.zig, "cc", "-target", "wasm32-wasi", "-Oz", "-g0", "-fno-sanitize=all"]
        io = work / "browser_io.o"
        subprocess.run(
            [*cc, "-c", args.project / "tools/playground/browser_io.c", "-o", io], check=True
        )
        wasm = work / "playground.wasm"
        subprocess.run(
            [*cc, "-s", "-mexec-model=reactor", "-Wl,-z,stack-size=4194304",
             "-I", runtime, "-I", work, io, args.project / "tools/playground/reactor.c",
             *(runtime / f"run_{name}.c" for name in ("alloc", "fmt", "map", "slice", "string")),
             api, *(f"-Wl,--export={name}" for name in EXPORTS), "-o", wasm], check=True
        )
        os.replace(wasm, output)


if __name__ == "__main__":
    main()
