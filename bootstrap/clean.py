"""Copy the inputs for a from-source build into an empty directory."""
import argparse
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]


def copy_checkout(dest):
    dest.mkdir(parents=True, exist_ok=True)
    if any(dest.iterdir()):
        raise SystemExit(f"destination must be empty: {dest}")
    for name in ("build.zig", "build.zig.zon", "build_tools.zig", "LICENSE", "README.md"):
        shutil.copy2(ROOT / name, dest / name)
    for name in ("bootstrap", "stage1", "stdlib", "tools", "tests", "benchmarks", "examples", "src/runtime"):
        shutil.copytree(ROOT / name, dest / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".seed-*", ".zig-cache"))
    example = Path("website/src/components/playground/Playground.tsx")
    (dest / example).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / example, dest / example)
    if (ROOT / "zig-pkg").is_dir():
        shutil.copytree(ROOT / "zig-pkg", dest / "zig-pkg")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    copy_checkout(parser.parse_args().destination)
