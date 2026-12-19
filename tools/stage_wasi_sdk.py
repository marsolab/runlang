"""Stage Zig 0.16's WASI command CRT and libraries for the Run object linker.

Invoked while installing the target runtime. Zig builds its SDK for a tiny
probe program. The selected inputs in its driver trace identify the matching
cache artifacts, including on a host with several WASI configurations cached.
"""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


LIBRARIES = ("crt1-command.o", "libc.a", "libzigc.a", "libcompiler_rt.a", "libubsan_rt.a")


def stage(zig, output, cache):
    cache = cache.resolve()
    cache.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="wasi-sdk-", dir=cache) as tmp:
        work = Path(tmp)
        (work / "sdk.c").write_text("int main(void) { return 0; }\n")
        result = subprocess.run(
            [zig, "cc", "-target", "wasm32-wasi", "-O1", "-fsanitize=undefined",
             "-v", "sdk.c", "-o", "sdk.wasm"], cwd=work,
            env=dict(os.environ, ZIG_GLOBAL_CACHE_DIR=str(cache)),
            capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(result.stderr)
        plan = next((line for line in reversed(result.stderr.splitlines())
                     if line.startswith("wasm-ld ")), None)
        if not plan:
            raise RuntimeError("Zig did not report the WASI link inputs")
        for name in LIBRARIES:
            pattern = r"[/\\]o[/\\]([0-9a-f]{32})[/\\]" + re.escape(name) + r'(?=["\s]|$)'
            keys = re.findall(pattern, plan)
            if len(keys) != 1:
                raise RuntimeError(f"Expected one {name} in Zig's WASI link inputs")
            source = cache / "o" / keys[0] / name
            # Rename within the output directory, including across filesystems.
            with tempfile.NamedTemporaryFile(dir=output, delete=False) as dest:
                staged = Path(dest.name)
            try:
                shutil.copy(source, staged)
                os.replace(staged, output / name)
            finally:
                staged.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zig", default="zig")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--cache-dir", type=Path,
                        default=Path(os.environ.get("ZIG_GLOBAL_CACHE_DIR", ".zig-cache/wasi-sdk")))
    args = parser.parse_args()
    stage(args.zig, args.output_dir, args.cache_dir)
