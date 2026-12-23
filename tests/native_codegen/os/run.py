#!/usr/bin/env python3
"""Compare the installed native OS/exec ABI with C. Only reference builds see Zig."""
import argparse
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CASES = ROOT / "tests/e2e/cases"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--zig", default="zig")
    parser.add_argument("--wasi-prefix", type=Path, help="Also run the WASI builds in Node")
    options = parser.parse_args()
    prefix = options.prefix.resolve()
    compiler = prefix / "bin/run"
    zig = Path(shutil.which(options.zig) or options.zig).resolve()
    empty = dict(os.environ, PATH="")
    empty.pop("RUN_RUNTIME_PREFIX", None)
    reference = dict(empty, PATH=str(zig.parent) + os.pathsep + os.environ.get("PATH", ""))
    cache = ROOT / ".zig-cache"
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache, prefix="os-native-") as folder:
        work = Path(folder)
        (work / "child dir").mkdir()
        exe = work / "test program"
        env = dict(empty, TMPDIR=folder, ZIG_GLOBAL_CACHE_DIR=str(work / "cache"))
        results = {}

        def build(source, native, *, target="", error=None):
            exe.unlink(missing_ok=True)
            flags = ["--backend=native"] if native else []
            if target:
                flags += ["-c", "--target", target]
            args = [compiler, "build", *flags, "--runtime-prefix", prefix, "-o", exe, source]
            p = subprocess.run(args, cwd=work, env=empty if native else reference,
                               capture_output=True, timeout=120)
            if error:
                if p.returncode != 1 or error not in p.stderr or exe.exists():
                    raise AssertionError((source, target, error, p.returncode, p.stdout, p.stderr))
            elif p.returncode or not exe.is_file():
                raise AssertionError((source, flags, p.returncode, p.stdout, p.stderr))

        def check(label, p, *, stdout=b"", stderr=b"", code=0):
            got = p.returncode, p.stdout, p.stderr
            if got != (code, stdout, stderr) or got != results.get(label, got):
                raise AssertionError((label, "expected", (code, stdout, stderr), "observed", got))
            results[label] = got

        def observe(label, args=(), *, cwd=work, **expected):
            p = subprocess.run([exe, *args], cwd=cwd, env=env, capture_output=True, timeout=30)
            check(label, p, **expected)

        stale = work / "stale.run"
        stale.write_text('''package main
use "os/exec"
pub fun main() {
    cmd := exec.command("unused")
    alias := cmd
    exec.freeCmd(cmd)
    exec.freeCmd(alias)
}
''')
        for native in [False, True]:
            for name, stdout in [
                ("os_invalid_path", b"invalid file path\n"),
                ("os_read_switch", b"47\n"),
                ("exec_errors", b"exec: not started\nexec: invalid argument\nexec: invalid executable\n"),
            ]:
                build(CASES / (name + ".run"), native)
                observe(name, stdout=stdout, cwd=ROOT)

            build(CASES / "os_copy.run", native)
            observe("copy usage", stdout=b"expected input and output paths\n", code=64)
            src, dest = work / "--héllo file", work / "binary output"
            for data in [b"", bytes(range(256)) * 129]:
                src.write_bytes(data)
                dest.unlink(missing_ok=True)
                observe(("binary", len(data)), [src.name, dest.name],
                        stdout=f"{exe}\n{len(data)}\n".encode())
                if dest.read_bytes() != data:
                    raise AssertionError("copied bytes differ")
            observe("missing input", ["missing", dest], code=1,
                    stdout=f"{exe}\nread: file not found\n".encode())
            observe("write failed", [src, "missing/child"], code=1,
                    stdout=f"{exe}\nwrite: file not found\n".encode())

            build(CASES / "exec_driver.run", native)
            observe("exec usage", code=64, stdout=b"expected an executable\n")
            observe("launch failed", ["run-unavailable-program-123"], code=126,
                    stdout=b"exec: not found\n")
            observe("child failed", [sys.executable, "-c", "raise SystemExit(127)"], code=127,
                    stdout=b"exec: non-zero exit\n")
            observe("literal argv", [sys.executable, "-c", "import sys;print('|'.join(sys.argv[1:]))",
                                     "a b", "", "*", "a;b", "$x"], stdout=b"a b||*|a;b|$x\nok\n")

            flags = ["--backend=native"] if native else []
            cli = subprocess.run(
                [compiler, "run", *flags, "--runtime-prefix", prefix, CASES / "exec_driver.run",
                 "--", sys.executable, "-c", "import sys;print(sys.argv[1:]);sys.exit(29)",
                 "--data", "a b", ""],
                cwd=work, env=empty if native else reference, capture_output=True, timeout=120)
            check("run run", cli, code=29,
                  stdout=b"['--data', 'a b', '']\nexec: non-zero exit\n")
            build(HERE / "descriptors.run", native)
            observe("descriptor round trip", stdout=b"131331\n")
            build(HERE / "files.run", native)
            observe("files", stdout=(
                b"already exists\ntrue false 7 0\n2 a file z 1 sub\n"
                b"output collides with another build path\n9 0\n9 false true\n"
                b"true true cache payload\noutput path is inside the compiler cache\n8\n"))
            if (work / "scratch").exists():
                raise AssertionError("expected directory removal")

            if os.name == "posix":
                build(HERE / "process.run", native)
                observe("capture", [sys.executable], code=37, stdout=(
                    "exec: null command\ntwo words|child dir|a b||é|*|1|2|3|4!\n8195 0 90\n-1\n"
                    "exec: non-zero exit\ntrue false 37 37\nexec: already waited\n"
                    "exec: killed by signal -1 143\n").encode())
                build(HERE / "pipes.run", native)
                observe("pipes", stdout=b"exec: cannot configure pipe\nout:a b err:a b true\n")
                build(stale, native)
                observe("released alias", code=-signal.SIGABRT,
                        stderr=b"run: use-after-free detected (memory has been freed)\n")
        print(f"OS/exec: {len(results)} native/C executions matched both streams and status", flush=True)

        # These SDK functions currently have no C-backend intrinsic.
        if os.name == "posix":
            metadata = work / "metadata"
            (metadata / "empty").mkdir(parents=True)
            (metadata / "file").write_bytes(b"contents")
            (metadata / "dangling").symlink_to("absent")
            for i in range(32):
                (metadata / f"file {i}").touch()
            build(HERE / "metadata.run", True)
            observe("metadata", stdout=b"true\nfile not found\ninvalid file path\nnot a directory\n0\n35\n")
            print("OS: native stat/lstat/readDir, symlinks and directory growth passed")

        # chown now lowers to the source runtime. The comparison archive
        # predates that entry point, so test the object boundary here.
        chown = work / "chown.run"
        chown.write_text('package main\nuse "os"\npub fun main() { os.chown("file", 1, 1) }\n')
        build(chown, True, target="x86_64-linux-gnu")
        if not exe.stat().st_size:
            raise AssertionError("empty chown object")

        invalid = work / "invalid.run"
        for stmt, error in [
            ('exec.addArgsCmd(exec.command("x"), "a", 1)', b"argument 3 expects string"),
            ('exec.waitCmd(0)', b"argument 1 expects exec.Cmd"),
            ('os.writeFile("file", 3)', b"argument 2 expects []byte"),
            ('os.readFile()', b"expects 1 argument"),
            ('os.chown("file", 1)', b"expects 3 argument"),
        ]:
            invalid.write_text(f'package main\nuse "os"\nuse "os/exec"\npub fun main() {{ {stmt} }}\n')
            build(invalid, True, error=error)
        for target, stmt in [
            ("wasm32-wasi", 'exec.command("unused")'),
            ("aarch64-ios", 'exec.command("unused")'),
            ("wasm32-freestanding", "os.cwd()"),
        ]:
            invalid.write_text(f'package main\nuse "os"\nuse "os/exec"\npub fun main() {{ {stmt} }}\n')
            build(invalid, True, target=target, error=f"unavailable on {target}".encode())
        print("OS/exec: invalid calls and unsupported targets rejected without artifacts")

        if options.wasi_prefix:
            node = shutil.which("node")
            if not node:
                raise RuntimeError("--wasi-prefix requires Node")
            sdk = options.wasi_prefix.resolve()
            sandbox = work / "wasi"
            sandbox.mkdir()
            data = bytes(range(256)) * 33
            (sandbox / "input").write_bytes(data)
            for native in [False, True]:
                dest = sandbox / "output"
                dest.unlink(missing_ok=True)
                wasm = work / ("native.wasm" if native else "reference.wasm")
                subprocess.run([compiler, "build", "--backend=native" if native else "--linker=run",
                                "--target", "wasm32-wasi", "--runtime-prefix", sdk, "-o", wasm,
                                CASES / "os_copy.run"], cwd=work, env=empty if native else reference,
                               capture_output=True, check=True, timeout=120)
                p = subprocess.run([node, "--no-warnings", "-e", """
                    const { WASI } = require('node:wasi');
                    const wasi = new WASI({version:'preview1', args:['copy','input','output'],
                        preopens:{'.':process.cwd()}, returnOnExit:true});
                    const mod = new WebAssembly.Module(require('node:fs').readFileSync(process.argv[1]));
                    process.exitCode = wasi.start(new WebAssembly.Instance(mod, wasi.getImportObject()));
                """, wasm], cwd=sandbox, env=empty, capture_output=True, timeout=30)
                check("WASI copy", p, stdout=f"copy\n{len(data)}\n".encode())
                if dest.read_bytes() != data:
                    raise AssertionError("WASI output differs")
            print("OS: WASI native/C binary file copy and argv passed")


if __name__ == "__main__":
    main()
