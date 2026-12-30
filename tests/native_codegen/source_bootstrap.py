#!/usr/bin/env python3
"""Prove source-only self-hosting, starting at the reviewed seed executable."""
import argparse
from hashlib import sha256
from pathlib import Path
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
WINDOWS = os.name == "nt"
EXE = ".exe" if WINDOWS else ""
SYSTEM_PROGRAMS = (
    (HERE / "runtime/generation_checks.run", b"42 true\n"),
    (HERE / "runtime/processor.run", b"9 true true\ntrue true\ntrue true\ntrue true\ntrue\n"),
    (HERE / "runtime/numa.run", b"true true 0 10\ntrue true -1\n42\n42\n42\n"),
)


def sources(src, dst, suffixes, names=()):
    for item in src.rglob("*"):
        if item.is_file() and (item.suffix in suffixes or item.name in names):
            target = dst / item.relative_to(src)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(item, target)


def run(folder, *argv, output=None, procs=1, fails=False, umask=-1, cache=None):
    # Do not inherit SDK paths, compiler overrides, launch wrappers or caches.
    env = {"PATH": "", "HOME": str(folder), "TMPDIR": str(folder), "RUN_MAXPROCS": str(procs)}
    if cache is not None:
        env["RUN_CACHE_DIR"] = str(cache)
    if WINDOWS:
        env.update(SystemRoot=os.environ["SystemRoot"], TEMP=str(folder), TMP=str(folder))
    p = subprocess.run(argv, cwd=folder, env=env, capture_output=True, timeout=900,
                       umask=-1 if WINDOWS else umask)
    if WINDOWS:
        p.stdout = p.stdout.replace(b"\r\n", b"\n")
        p.stderr = p.stderr.replace(b"\r\n", b"\n")
    good = p.returncode == (1 if fails else 0)
    if not good or (output is not None and p.stdout != output) or (not fails and p.stderr):
        raise AssertionError(f"{argv}: exit {p.returncode}, stdout {p.stdout[:512]!r}, stderr {p.stderr[:1536]!r}")
    return p.stderr if fails else p.stdout


def verify_dependencies(binary):
    if platform.system() == "Darwin":
        loads = subprocess.check_output(["otool", "-L", binary], text=True).splitlines()[1:]
        if [row.strip().split()[0] for row in loads] != ["/usr/lib/libSystem.B.dylib"]:
            raise AssertionError(f"unexpected dynamic library dependencies {loads!r}")
        subprocess.run(["codesign", "--verify", binary], check=True)
    elif WINDOWS:
        from win.run import PE, MACHINES
        machine = MACHINES["aarch64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64"]
        imports = PE(binary, machine).imports()
        if set(imports) != {"kernel32.dll", "ucrtbase.dll", "ws2_32.dll"}:
            raise AssertionError(f"unexpected PE imports: {sorted(imports)}")
    elif platform.system() == "Linux":
        dynamic = subprocess.check_output(["readelf", "-dW", binary], text=True)
        loads = re.findall(r"\(NEEDED\).*?\[([^]]+)\]", dynamic)
        if set(loads) != {"libc.so.6", "libm.so.6", "libdl.so.2", "libpthread.so.0"}:
            raise AssertionError(f"unexpected dynamic library dependencies {loads!r}")
        if "(RPATH)" in dynamic or "(RUNPATH)" in dynamic:
            raise AssertionError("native executable contains a library search path")


def prepare(folder, prefix, compiler, package):
    share = folder / "share/run"
    sources(prefix / "share/run/stdlib", share / "stdlib", {".run"}, {"packages.txt"})
    sources(prefix / "share/run/runtime", share / "runtime", {".run", ".abi"})
    for name in ("source-runtime", "native-abi"):
        shutil.copyfile(prefix / "share/run" / name, share / name)
    shutil.copytree(package, folder / "src/compiler")
    (folder / "bin").mkdir()
    exe = folder / ("bin/run" + EXE)
    shutil.copy2(compiler, exe)
    return exe


def verify_formatter(folder, compiler):
    # This installation deliberately contains no Zig tools executable.
    directory = folder / "format" / "nested"
    directory.mkdir(parents=True)
    entry = directory / "sample.run"
    original = b"package main\n// group first\npub fun main(){x:=(1+2)*3 // keep\n}\n"
    entry.write_bytes(original)
    run(folder, compiler, "fmt", "--check", "format", fails=True)
    assert entry.read_bytes() == original
    run(folder, compiler, "fmt", "format")
    formatted = entry.read_bytes()
    assert b"// group first" in formatted and b"(1 + 2) * 3 // keep" in formatted, formatted
    run(folder, compiler, "fmt", "--check", "format")
    asm = (ROOT / "tests/bootstrap/cases/inline_asm.run").read_bytes()
    entry.write_bytes(asm)
    run(folder, compiler, "fmt", entry)
    for body in re.findall(rb"asm\(.*?\) int (\{.*?\n    \})", asm, flags=re.S):
        assert body in entry.read_bytes(), "formatting changed an assembly body"
    invalid = b"package main\npub fun main( {"
    entry.write_bytes(invalid)
    error = run(folder, compiler, "fmt", entry, fails=True)
    assert b"could not parse" in error and entry.read_bytes() == invalid
    print("Formatter preserved comments, grouping, assembly and invalid input")


def verify(seed, prefix, root, unchecked_profile=None):
    package = root / "package"
    sources(ROOT / "src/compiler", package, {".run"})
    compiler = seed
    previous = None
    for gen in (2, 3):
        # Each generation starts from a separate directory containing only
        # the previous executable, Run sources and plain-text ABI bindings.
        folder = root / f"generation-{gen}"
        if gen == 2:
            # No installed SDK at all. Generation 1 must also install all
            # runtime files from a source tree stripped of C and assembly.
            sources(ROOT / "src/runtime", folder / "src/runtime", {".run", ".abi"})
            if unchecked_profile:
                # Reproduce the requested build option from the checked-in
                # profile, without borrowing any files from a prebuilt SDK.
                profile = folder / "src/runtime/abi" / unchecked_profile
                profile.write_bytes(profile.read_bytes() + b"\nconst RUN_NO_GEN_CHECKS 1\n")
            sources(ROOT / "src/library", folder / "src/library", {".run"}, {"packages.txt"})
            (folder / "bootstrap").mkdir()
            shutil.copyfile(ROOT / "bootstrap/native-abi", folder / "bootstrap/native-abi")
            shutil.copytree(package, folder / "src/compiler")
            exe = folder / ("seed" + EXE)
            shutil.copy2(compiler, exe)
            dest = folder / "installed/bin" / ("run" + EXE)
            cmd = ["install", "--prefix", "installed"]
            outputs = {Path("installed/share") / f.relative_to(prefix / "share")
                       for f in (prefix / "share").rglob("*") if f.is_file()}
        else:
            exe = prepare(folder, prefix, compiler, package)
            dest = folder / ("next" + EXE)
            cmd = ["build", "-o", dest, "src/compiler"]
            outputs = set()
        expected_version = run(folder, exe, "--version")
        inputs = {p.relative_to(folder) for p in folder.rglob("*") if p.is_file()}
        start = time.monotonic()
        run(folder, exe, *cmd, umask=0o022)
        elapsed = time.monotonic() - start
        actual = {p.relative_to(folder) for p in folder.rglob("*") if p.is_file()}
        difference = actual ^ (inputs | outputs | {dest.relative_to(folder)})
        if difference:
            raise AssertionError(f"unexpected source-only build files: {sorted(difference)[:8]}")
        if not WINDOWS and dest.stat().st_mode & 0o777 != 0o755:
            raise AssertionError(f"unexpected executable mode: {dest}")
        if gen == 2:
            for path in outputs:
                if not WINDOWS and (folder / path).stat().st_mode & 0o777 != 0o644:
                    raise AssertionError(f"installed source must be readable by other users: {path}")
                if (folder / path).read_bytes() != (prefix / path.relative_to("installed")).read_bytes():
                    raise AssertionError(f"installed SDK differs from the source inputs: {path}")
            prefix = folder / "installed"
            # Exercise the C seed itself. Later generations resolve getenv
            # through the native SDK and cannot catch borrowed C strings.
            probe = folder / "lookup.run"
            probe.write_text("package main\npub fun main() {}\n")
            cache = folder / "seed-cache"
            for _ in range(2):
                run(folder, exe, "check", "--runtime-prefix", prefix, probe, cache=cache)
            if not any(cache.glob("check-*.bin")):
                raise AssertionError("source seed did not cache a successful check")
        verify_dependencies(dest)
        run(folder, dest, "--version", output=expected_version)
        image = dest.read_bytes()
        if any(flag in image for flag in (b"bin/run-tools", b"assembler-with-cpp", b"zig cc: ")):
            raise AssertionError("comparison driver in the installed compiler")
        print(f"Generation {gen} including source runtime, {len(image)} bytes, "
              f"SHA-256 {sha256(image).hexdigest()}, {elapsed:.2f}s", flush=True)
        if previous is not None and previous != image:
            raise AssertionError("compiler generations 2 and 3 differ")
        compiler, previous = dest, image

    folder = root / "programs"
    exe = prepare(folder, prefix, compiler, package)
    verify_formatter(folder, exe)
    # Run the same interactive protocol cases as the comparison installation.
    # Only the compiler executable is in bin/ and installed tools are off PATH.
    env = dict(os.environ, PATH="", HOME=str(folder), TMPDIR=str(folder), RUN_MAXPROCS="1")
    subprocess.run([sys.executable, ROOT / "tests/bootstrap/tools.py", exe], env=env, cwd=folder, check=True, timeout=120)
    cases = [
        *SYSTEM_PROGRAMS,
        (ROOT / "examples/hello/main.run", "Hi there! 👋\n".encode()),
        (HERE / "channels/packets.run", b"copied 42\nbefore 36\n8386560\nworker 55\n"),
        (ROOT / "tests/bootstrap/cases/interface_dynamic.run", b"42\nitem\n42\n"),
        (HERE / "os/descriptors.run", b"131331\n"),
        (HERE / "os/files.run", b"already exists\ntrue false 7 0\n2 a file z 1 sub\n"
         b"output collides with another build path\n9 0\n9 false true\n"
         b"true true cache payload\noutput path is inside the compiler cache\n8\n"),
    ]
    if WINDOWS:
        # The sandboxed files fixture exercises the POSIX cache directory
        # and inode semantics. Use an OS-independent target query here.
        triple = "aarch64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64"
        cases[-1] = (HERE / "runtime/target.run", (triple + "-windows-gnu\n").encode())
    for source, expected in cases:
        if unchecked_profile and source.name == "generation_checks.run":
            expected = b"42 false\n"
        entry = folder / "app.run"
        shutil.copyfile(source, entry)
        program = folder / ("app" + EXE)
        run(folder, exe, "build", "-o", program, entry)
        verify_dependencies(program)
        run(folder, program, output=expected)
        if source.name == "packets.run":
            run(folder, program, output=expected, procs=4)

    # Compile a small CLI and exercise arguments, a real file, package
    # imports and owned string keys in the same application.
    entry = folder / "wordcount.run"
    shutil.copyfile(HERE / "runtime/wordcount.run", entry)
    words = folder / "many words.txt"
    words.write_bytes(b"One TWO two\tthree\nTWO one\r\n" * 257)
    counter = folder / ("wordcount" + EXE)
    run(folder, exe, "build", "-o", counter, entry)
    verify_dependencies(counter)
    run(folder, counter, words.name, "Two", output=b"3 distinct words\nTwo 771\n")
    run(folder, counter, words.name, "missing", output=b"3 distinct words\nmissing 0\n")

    # Losing optional mode metadata in a relocated tree must never dispatch
    # to a compiler driver, linker or helper outside the source installation.
    mode = folder / "share/run/source-runtime"
    mode.unlink()
    trace = run(folder, exe, "run", HERE / "runtime/stack.run")
    frame = b".exe:0" if WINDOWS else b"run_main__main"
    if not trace.startswith(b"true\n") or frame not in trace:
        raise AssertionError(f"missing native stack frames: {trace!r}")

    # The test-only driver used to be reachable by changing this file.
    # Even old SDK metadata cannot redirect production build or link.
    mode.write_bytes(b"0\n")
    # A fresh runtime must respond to a change in its Run source, and an
    # invalid runtime must fail before the destination is replaced.
    runtime = folder / "share/run/runtime"
    policy = runtime / "policy.run"
    entry = HERE / "runtime/policy.run"
    source = policy.read_bytes()
    error = run(folder, exe, "build", "--emit-c", policy, "-o", "unchanged", entry, fails=True)
    if b"collides" not in error or policy.read_bytes() != source or (folder / "unchanged").exists():
        raise AssertionError(f"C sidecar overwrote a runtime input: {error!r}")
    cache = folder / "private" / "cache"
    policy.write_bytes(source.replace(b"return count", b"return 36"))
    run(folder, exe, "build", entry, cache=cache)
    run(folder, folder / ("policy" + EXE), output=b"36\n")
    policy.write_bytes(source.replace(b"return count", b"return 37"))
    # Poison leftovers in a reused prefix must not influence target choice,
    # default output names or the implementation selected by the linker.
    (folder / "lib").mkdir()
    for name in ("bin/runrt-link.dll", "lib/librunrt.a", "lib/runrt.lib", "lib/runtime.o"):
        (folder / name).write_bytes(b"obsolete")
    run(folder, exe, "build", entry, cache=cache)
    fresh = folder / ("policy" + EXE)
    verify_dependencies(fresh)
    run(folder, fresh, output=b"37\n")
    # Exercise independent object creation and both ways of resolving the
    # runtime. A supplied object must be sufficient even if its sources
    # become unavailable. The implicit mode must consult those same sources.
    obj = folder / "policy.o"
    rt = folder / "runtime.o"
    linked = folder / ("linked" + EXE)
    run(folder, exe, "build", "-c", "-o", obj, HERE / "runtime/policy.run", umask=0o077)
    run(folder, exe, "build-runtime", "-o", rt, runtime, umask=0o022)
    run(folder, exe, "link", "-o", linked, obj, umask=0o077, cache=cache)
    if not WINDOWS:
        for file, mode in ((obj, 0o600), (rt, 0o644), (linked, 0o700)):
            if file.stat().st_mode & 0o777 != mode:
                raise AssertionError(f"{file}: expected {mode:o} after applying umask")
    run(folder, linked, output=b"37\n")
    policy.write_text("package runtimepolicy\npub fun malformed(\n")
    before = linked.read_bytes()
    error = run(folder, exe, "link", "-o", linked, obj, fails=True, cache=cache)
    if b"policy.run" not in error or linked.read_bytes() != before:
        raise AssertionError(f"implicit link did not rebuild the runtime safely: {error!r}")
    hidden = runtime.with_name("hidden-runtime")
    runtime.rename(hidden)
    try:
        run(folder, exe, "link", "-o", linked, obj, rt, cache=cache)
    finally:
        hidden.rename(runtime)
    verify_dependencies(linked)
    run(folder, linked, output=b"37\n")
    old = (folder / ("app" + EXE)).read_bytes()
    error = run(folder, exe, "build", "-o", program, "app.run", fails=True, cache=cache)
    if b"policy.run" not in error or (folder / ("app" + EXE)).read_bytes() != old:
        raise AssertionError(f"failed source build did not preserve destination: {error!r}")
    print("Verified object round trips, source changes, invalid input, system libraries, OS calls, stack traces, interfaces and channels")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=Path, required=True)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--unchecked-profile", choices=sorted(f.name for f in (ROOT / "src/runtime/abi").glob("*.abi")))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="run-source-") as tmp:
        verify(args.seed.resolve(), args.prefix.resolve(), Path(tmp).resolve(), args.unchecked_profile)


if __name__ == "__main__":
    main()
