"""Shared helpers for the platform verification workflow (tests/platforms)."""
import json
import os
from pathlib import Path
import platform
import sys

ROOT = Path(__file__).resolve().parents[2]
NATIVE = ROOT / "tests/native_codegen"
sys.path.insert(0, str(NATIVE))

EXE = ".exe" if os.name == "nt" else ""


def host_target():
    """Target triple that names the machine running this script."""
    arch = {"arm64": "aarch64", "aarch64": "aarch64", "amd64": "x86_64", "x86_64": "x86_64"}[platform.machine().lower()]
    system = platform.system()
    suffix = {"Darwin": "macos", "Linux": "linux-gnu", "Windows": "windows-gnu"}[system]
    return f"{arch}-{suffix}"


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
