"""Verify installed C/native slice behavior. Use --reference-only for the baseline."""
import argparse
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
VALUES = "0 0\n3 -4294967296 -8589934587 -7\n0 2 3\n13 hé λ/tail\n☕! ☕! new tail\n".encode()
OUTPUTS = {
    "values": VALUES,
    "empty": b"0 0 0 0\n42 first\n0 0 0\n",
    "string_byte_conversion": b"65\n0\n66\n90\n0\n",
    "memory_buffers": (b"0 0\n.UUUUUUUUUUUUUUUU.\n.0123456789abcdef.\n.XXX0123456789abc.\n"
                       b"0\n.0123456789abcabc.\n0 0 1 254 255 199 0\n0 15 -1 -1\n"
                       b"2 165 165 2\n"),
}
MEMORY = b"balanced after 3 x 8192 iterations\n"
FAILURES = {
    "borrowed": b"run: cannot append to a borrowed slice range\n",
    "index": b"run: slice index out of bounds (2 >= 2)\n",
    "write": b"run: slice index out of bounds (1 >= 1)\n",
    "range": b"run: slice range out of bounds\n",
    "generation": None,
    "address_generation": None,
    "address_readonly": b"run: cannot mutate a read-only slice range\n",
}
EPOCHS = rb"run: generation check failed \(expected ([0-9]+), got ([0-9]+)\)\n"


def invoke(args, work, env=None, check=True):
    p = subprocess.run(args, cwd=work, env=env, capture_output=True, timeout=120)
    if check and p.returncode:
        raise RuntimeError(f"{args} failed ({p.returncode}): {p.stdout!r} {p.stderr!r}")
    return p


def installed_tool(name):
    path = shutil.which(name)
    if not path:
        raise ValueError(f"missing executable: {name}")
    return Path(path).resolve()


def verify(opts, work, wasi):
    windows = os.name == "nt" and not wasi
    sdk = opts.wasi_prefix if wasi else opts.prefix
    compiler = opts.prefix / ("bin/run.exe" if os.name == "nt" else "bin/run")
    runner = [opts.node, "--no-warnings", HERE / "wasi.cjs"] if wasi else []
    zig_env = dict(os.environ, PATH=str(opts.zig.parent) + os.pathsep + os.environ.get("PATH", ""))
    native_env = dict(os.environ, PATH="")
    target = ["--target", "wasm32-wasi"] if wasi else []
    cc = [opts.zig, "cc", *(["-target", "wasm32-wasi"] if wasi else [])]
    suffix = ".wasm" if wasi else (".exe" if windows else "")
    if windows:
        shutil.copyfile(sdk / "bin/runrt-link.dll", work / "runrt-link.dll")

    def build(source, dest, native, library=False):
        dest.unlink(missing_ok=True)
        base = [compiler, "build", "--runtime-prefix", sdk]
        if not native and wasi and library:
            # The public C backend cross-links executables; emit its library C
            # and compile the object against the same WASI SDK as the caller.
            generated = work / "probe.c"
            invoke([*base, "-c", "--emit-c-only", generated, source], work, zig_env)
            invoke([*cc, "-O1", "-fsanitize=undefined", "-I", sdk / "include/run",
                    "-c", generated, "-o", dest], work)
        else:
            backend = ["--backend=native"] if native else (["--linker=run"] if wasi else [])
            invoke([*base, *backend, *target, *(["-c"] if library else []), "-o", dest, source],
                   work, native_env if native else zig_env)
        if not dest.stat().st_size:
            raise AssertionError(f"empty build artifact: {dest}")

    def memory(native):
        obj = work / "probe.o"
        build(HERE / "memory", obj, native, library=True)
        caller = work / "caller.o"
        invoke([*cc, "-O1", "-I", sdk / "include/run", "-c", HERE / "memory/caller.c",
                "-o", caller], work)
        libs = ("runrt.lib", "runxev.lib") if windows else ("librunrt.a", "librunxev.a")
        system = ["-lws2_32", "-lmswsock", "-lpsapi"] if windows else ([] if wasi else ["-lpthread"])
        exe = work / ("memory" + suffix)
        invoke([*cc, "-fsanitize=undefined", caller, obj, *(sdk / "lib" / lib for lib in libs),
                *system, "-o", exe], work)
        return invoke([*runner, exe], work)

    def expected_lines(data):
        return data.replace(b"\n", b"\r\n") if windows else data

    def check_export_rejections():
        for name, diagnostic in (
            ("parameter", b"native parameter type is not supported: []string"),
            ("result", b"native public return type requires a 64-bit integer: []int"),
        ):
            obj = work / f"export-{name}.o"
            result = invoke([compiler, "build", "--backend=native", "--runtime-prefix", sdk, *target,
                             "-c", "-o", obj, HERE / "abi" / (name + ".run")],
                            work, native_env, check=False)
            if (result.returncode != 1 or result.stdout or obj.exists()
                    or not result.stderr.endswith(expected_lines(b": " + diagnostic + b"\n"))):
                raise AssertionError(f"unexpected {name} export result: {result!r}; object exists: {obj.exists()}")

    def observe(exe, args, expected, failure=None):
        p = invoke([*runner, exe, *args], work, check=False)
        stderr = p.stderr
        if failure in ("generation", "address_generation"):
            # Epochs are allocation IDs. Require a newer live occupant of the
            # old backing storage and match every other byte of the diagnostic.
            pattern = EPOCHS.replace(b"\n", b"\r\n") if windows else EPOCHS
            m = re.fullmatch(pattern, stderr)
            if not m or not (0 < int(m[1]) < int(m[2])):
                raise AssertionError(f"{exe.name}: expected recycled generation, got {stderr!r}")
            stderr = b"<validated recycled generation>"
        err = (expected_lines(FAILURES[failure]) if failure and FAILURES[failure] is not None
               else (stderr if failure else b""))
        status_ok = p.returncode == 0
        if failure:
            status_ok = p.returncode != 0 if windows else p.returncode == (134 if wasi else -signal.SIGABRT)
        if not status_ok or (p.stdout, stderr) != (expected_lines(expected), err):
            raise AssertionError(f"{exe.name}: exit {p.returncode}, stdout={p.stdout!r}, stderr={p.stderr!r}")
        return p.returncode, p.stdout, stderr

    oracle = None
    for native in ([False] if opts.reference_only else [False, True]):
        label = ("WASI" if wasi else "host") + (" native" if native else " C")
        results = []
        for case in ["argv", *OUTPUTS, *FAILURES]:
            source = HERE / ("failures" if case in FAILURES else "") / (case + ".run")
            if case in ("string_byte_conversion", "memory_buffers"):
                source = HERE.parents[1] / "e2e/cases" / (case + ".run")
            exe = work / (case + suffix)
            build(source, exe, native)
            if case == "argv":
                for extra in ([], ["", "two words", "λ😀"]):
                    argv = ["slices.wasm" if wasi else str(exe), *extra]
                    lines = [f"argc {len(argv)}", *(f"{i} {v}" for i, v in enumerate(argv))]
                    results.append(observe(exe, extra, ("\n".join(lines) + "\n").encode()))
            else:
                results.append(observe(exe, [], OUTPUTS.get(case, b""),
                                       case if case in FAILURES else None))
            print(f"{label}: {case} passed", flush=True)
        p = memory(native)
        if p.stdout != expected_lines(MEMORY) or p.stderr:
            raise AssertionError(f"{label}: memory probe: {p.stdout!r} {p.stderr!r}")
        results.append((p.returncode, p.stdout, p.stderr))
        print(f"{label}: {MEMORY.decode().strip()}", flush=True)
        if oracle is not None and results != oracle:
            raise AssertionError(f"{label}: native observations differ from C: {results!r} vs {oracle!r}")
        if native:
            check_export_rejections()
            print(f"{label}: public slice parameter and return rejected without objects", flush=True)
        oracle = results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--prefix", required=True, type=Path)
    p.add_argument("--wasi-prefix", type=Path)
    p.add_argument("--zig", default="zig")
    p.add_argument("--node", default="node")
    p.add_argument("--reference-only", action="store_true")
    opts = p.parse_args()
    opts.prefix = opts.prefix.resolve()
    opts.zig = installed_tool(opts.zig)
    if opts.wasi_prefix:
        opts.node = installed_tool(opts.node)
        opts.wasi_prefix = opts.wasi_prefix.resolve()
    for wasi in ([False, True] if opts.wasi_prefix else [False]):
        with tempfile.TemporaryDirectory(prefix="run-slice-") as tmp:
            verify(opts, Path(tmp), wasi)


if __name__ == "__main__":
    main()
