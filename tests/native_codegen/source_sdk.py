#!/usr/bin/env python3
"""Rebuild the installed SDKs with two generations, with and without C headers."""
import argparse
from hashlib import sha256
from pathlib import Path
import shutil
import tempfile

from source_bootstrap import EXE, ROOT, run, sources


def products(target):
    if target.endswith("-windows-gnu"):
        return {"bin/run.exe", "bin/runrt-link.dll", "lib/runrt.lib",
                "lib/runrt-link.lib", "lib/runxev.lib"}
    files = {"lib/librunrt.a", "lib/librunxev.a"}
    if target == "wasm32-wasi":
        return files | {"bin/run.wasm"}
    apple = "-ios" in target or target.endswith("-macos")
    files.add("lib/librunrt-link." + ("dylib" if apple else "so"))
    if "-ios" not in target and "android" not in target:
        files.add("bin/run")
    return files


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def install(root, compiler, target, headers):
    mode = "--runtime-only" if "-ios" in target or "android" in target else "--sdk"
    with tempfile.TemporaryDirectory(dir=root) as work:
        folder = Path(work)
        program = folder / ("compiler" + EXE)
        shutil.copy2(compiler, program)
        dest = folder / "installed prefix"
        run(folder, program, "install", "--prefix", dest, mode, "--target", target, root)
        files = {file.relative_to(dest).as_posix(): digest(file)
                 for file in dest.rglob("*") if file.is_file()}
        exported = {key: files.pop(key) for key in list(files) if key.startswith("include/")}
        if exported != headers:
            raise AssertionError(f"{target}: unexpected public headers in {mode}")
        binaries = {name for name in files if not name.startswith("share/run/")}
        if binaries != products(target):
            raise AssertionError(f"{target}: unexpected SDK products {binaries ^ products(target)}")
        # An explicit runtime archive exercises the object reader and the
        # system import list, independently of a direct source build.
        flags = ["--runtime-prefix", dest, "--target", target]
        shared = ["--shared"] if mode == "--runtime-only" else []
        archive = dest / ("lib/runrt.lib" if target.endswith("-windows-gnu") else "lib/librunrt.a")
        entry = folder / "hello.run"
        shutil.copyfile(ROOT / "examples/hello/main.run", entry)
        obj, image = folder / "hello.o", folder / "linked"
        run(folder, program, "build", *flags, "-c", "-o", obj, entry)
        run(folder, program, "link", *flags, *shared, "--runtime-source", "absent", "-o", image, obj, archive)
        return files, digest(obj), digest(image)


def verify(seed, compiler, targets):
    with tempfile.TemporaryDirectory(prefix="run-sdk-") as tmp:
        root = Path(tmp).resolve()
        sources(ROOT / "src/compiler", root / "src/compiler", {".run"})
        sources(ROOT / "src/library", root / "src/library", {".run"}, {"packages.txt"})
        sources(ROOT / "src/runtime", root / "src/runtime", {".run", ".abi"})
        c_runtime = root / "stage0/runtime"
        c_runtime.mkdir(parents=True)
        (root / "bootstrap").mkdir()
        shutil.copyfile(ROOT / "bootstrap/native-abi", root / "bootstrap/native-abi")

        # Give the later generation only source and ABI inputs. The seed
        # additionally sees the generated declarations distributed to C users.
        expected = {}
        for target in targets:
            expected[target] = install(root, compiler, target, {})
            print(f"{target}: installed from Run sources without headers", flush=True)
        headers = {}
        for header in sorted((ROOT / "stage0/runtime").glob("*.h")):
            shutil.copyfile(header, c_runtime / header.name)
            headers["include/run/" + header.name] = digest(header)
        if "include/run/run_runtime.h" not in headers:
            raise AssertionError("public Run runtime headers missing")
        for target in targets:
            actual, obj, image = install(root, seed, target, headers)
            reference, want_obj, want_image = expected[target]
            if (obj, image) != (want_obj, want_image):
                raise AssertionError(f"{target}: application object or linked image differs")
            if actual != reference:
                delta = {key for key in actual.keys() | reference.keys() if actual.get(key) != reference.get(key)}
                raise AssertionError(f"{target}: SDK mismatch {sorted(delta)}")
            print(f"{target}: {len(products(target))} SDK products, sources, object and linked image match, "
                  f"{len(headers)} headers copied unchanged", flush=True)


def main():
    targets = sorted(file.stem for file in (ROOT / "src/runtime/abi").glob("*.abi"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", required=True, type=Path)
    parser.add_argument("--compiler", required=True, type=Path)
    parser.add_argument("--target", choices=targets, action="append", help="repeat to select a subset")
    args = parser.parse_args()
    verify(args.seed.resolve(), args.compiler.resolve(), args.target or targets)


if __name__ == "__main__":
    main()
