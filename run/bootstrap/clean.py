"""Copy the inputs for a from-source build into an empty directory."""
import argparse
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]


def copy_checkout(dest):
    dest.mkdir(parents=True, exist_ok=True)
    if any(dest.iterdir()):
        raise SystemExit(f"destination must be empty: {dest}")
    run = dest / "run"
    run.mkdir()
    for name in ("build.zig", "build.zig.zon", "build_tools.zig"):
        shutil.copy2(ROOT / name, run / name)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".seed-*", ".zig-cache")
    for name in ("bootstrap", "src", "tests", "benchmarks"):
        shutil.copytree(ROOT / name, run / name, ignore=ignore)
    for name in ("ecosystem/tools", "examples"):
        shutil.copytree(ROOT.parent / name, dest / name, ignore=ignore)
    if (ROOT / "zig-pkg").is_dir():
        shutil.copytree(ROOT / "zig-pkg", run / "zig-pkg")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    copy_checkout(parser.parse_args().destination)
