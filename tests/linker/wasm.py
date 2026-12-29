"""Cross-compile real LLVM objects; link with no toolchain on PATH; execute in Node.

mise exec zig@0.16.0 -- python3 tests/linker/wasm.py
Add --compiler /path/to/run to test the public link command.
Add --source-compiler /path/to/run --wasi-prefix PREFIX to exercise the real
Run runtime. PREFIX contains the target runtime and staged WASI SDK.
"""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / ".zig-cache"
DRIVER = """
const std = @import("std");
pub fn main(init: std.process.Init) !void {
    const args = try init.minimal.args.toSlice(init.arena.allocator());
    try @import("linker").link(init.io, init.gpa, args[1], args[2], args[3..]);
}
"""


def run_tests(work, compiler, source_compiler, prefix):
    def cc(name, source, *flags, target="wasm32-freestanding"):
        path = work / (name + ".c")
        path.write_text(source)
        result = path.with_suffix(".o")
        subprocess.run(["zig", "cc", "-target", target, "-O0", "-g",
                        "-fno-sanitize=all", *flags, "-c", path, "-o", result], check=True)
        return result

    output = work / "program.wasm"
    if compiler:
        command = [compiler.resolve(), "link"]
    else:
        probe = work / "driver.zig"
        probe.write_text(DRIVER)
        binary = work / "link-wasm"
        subprocess.run(["zig", "build-exe", "--dep", "linker", f"-Mroot={probe}",
                        f"-Mlinker={ROOT}/stage0/reference/wasm_link.zig", f"-femit-bin={binary}"], check=True)
        command = [binary, output]

    def link(*objects, error=None, target="wasm32-freestanding", runtime=None):
        previous = output.read_bytes() if output.exists() else None
        if compiler:
            invocation = [*command, "--target", target, "-o", output, *objects]
        else:
            invocation = [*command, runtime or "", *objects]
        proc = subprocess.run(invocation, capture_output=True,
                              env=dict(os.environ, PATH=str(work / "empty-path")), timeout=60)
        if error:
            assert proc.returncode != 0, objects
            if not compiler:
                assert error.encode() in proc.stderr, proc.stderr
            assert output.read_bytes() == previous
        else:
            assert proc.returncode == 0, proc.stderr

    def node(script):
        subprocess.run(["node", "--no-warnings", "-e", """
            const assert = require('node:assert/strict');
            const bytes = require('node:fs').readFileSync(process.argv[1]);
            assert(WebAssembly.validate(bytes));
            const module = new WebAssembly.Module(bytes);
        """ + script, output], check=True, timeout=30)

    # Distinct local symbols, stack slots, a nonzero data relocation addend,
    # alignment, an external function address and both direct and indirect calls.
    main = cc("entry", """
        extern int add(int), *offset;
        extern unsigned char aligned[];
        static volatile int local = 1;
        static int (*volatile op)(int) = add;
        int main(void) {
            volatile int n = *offset;
            return ((unsigned long)aligned % 256) ? 0 : op(add(n) + local);
        }
    """)
    library = cc("library", """
        static volatile int local = 2;
        int data[2] = {-1, 37};
        int *offset = &data[1];
        _Alignas(256) unsigned char aligned[3];
        int add(int x) { return x + local; }
    """)
    for objects in [(main, library), (library, main)]:
        link(*objects)
        node("""
            assert.deepEqual(WebAssembly.Module.imports(module), []);
            const instance = new WebAssembly.Instance(module);
            assert.equal(instance.exports.main(), 42);
        """)
        prev = output.read_bytes()
        link(*objects)
        assert output.read_bytes() == prev

    wasi_main = cc("argc_main", "int main(int argc, char **argv){return argc+1;}", target="wasm32-wasi")
    link(wasi_main, target="wasm32-wasi")
    node("assert.equal(new WebAssembly.Instance(module).exports.main(41, 0), 42)")

    # WASI startup without libc or a CRT: a real Preview 1 host function, with
    # a C symbol name different from the import name and an explicit _start export.
    start = cc("start", """
        __attribute__((import_module("wasi_snapshot_preview1"), import_name("proc_exit")))
        extern void finish(int);
        __attribute__((export_name("_start"))) void boot(void) { finish(42); }
    """)
    link(start, target="wasm32-wasi")
    node("""
        assert.deepEqual(WebAssembly.Module.imports(module),
            [{module:'wasi_snapshot_preview1', name:'proc_exit', kind:'function'}]);
        const {WASI} = require('node:wasi');
        const wasi = new WASI({version:'preview1', returnOnExit:true});
        const instance = new WebAssembly.Instance(module, wasi.getImportObject());
        assert.equal(wasi.start(instance), 42);
    """)

    link(main, error="UndefinedSymbol")
    link(library, error="MissingEntryPoint")
    link(main, main, library, error="DuplicateSymbol")
    wrong = cc("wrong", "extern double add(double); int main(void){return (int)add(3);}")
    link(wrong, library, error="FunctionSignatureMismatch")
    weak = cc("weak", "__attribute__((weak)) int main(void){return 0;}")
    link(weak)
    node("assert.equal(new WebAssembly.Instance(module).exports.main(), 0)")

    weak_provider = cc("weak_provider", "__attribute__((weak)) int pick(void){return 0;}")
    strong_provider = cc("strong_provider", "int pick(void){return 42;}")
    weak_user = cc("weak_user", """
        extern int pick(void);
        extern int optional(void) __attribute__((weak));
        extern int missing_data __attribute__((weak));
        int main(void) { return optional || &missing_data ? 0 : pick(); }
    """)
    for providers in [(weak_provider, strong_provider), (strong_provider, weak_provider)]:
        link(weak_user, *providers)
        node("assert.equal(new WebAssembly.Instance(module).exports.main(), 42)")
    broken = work / "truncated.o"
    broken.write_bytes(library.read_bytes()[:-3])
    link(broken, error="EndOfStream")
    link(output, error="UnsupportedSection")
    wide = cc("wide", "int main(void){return 42;}", "-target", "wasm64-freestanding")
    link(wide, error="UnsupportedMemory64")
    tls = cc("tls", "int main(void) { return (int)__builtin_wasm_tls_base(); }",
             "-mbulk-memory")
    link(tls, error="UnsupportedExecutableTls")
    archive = work / "library.a"
    subprocess.run(["zig", "ar", "rcs", archive, library], check=True)
    # Load only the provider of add. Neither an unresolved reference nor
    # an incompatible memory model in another member should affect it.
    unused = cc("unused", "extern int missing(void); int bad(void){return missing();}")
    wide_unused = cc("wide_unused", "int extra(void){return 42;}", "-target", "wasm64-freestanding")
    subprocess.run(["zig", "ar", "rcs", archive, unused, wide_unused], check=True)
    link(archive, main)
    node("assert.equal(new WebAssembly.Instance(module).exports.main(), 42)")
    corrupt = bytearray(archive.read_bytes())
    assert corrupt[8:10] == b"/ "
    count = int.from_bytes(corrupt[68:72], "big")
    assert count >= 2
    corrupt[72:72 + 4 * count] = b"\xff" * (4 * count)
    archive.write_bytes(corrupt)
    link(archive, main, error="InvalidArchiveOffset")

    ctor = cc("ctor", "static int v; __attribute__((constructor)) static void init(void){v=3;}"
                      "int main(void){return v;}")
    link(ctor)
    node("assert.equal(new WebAssembly.Instance(module).exports.main(), 3)")

    if source_compiler:
        c_file = work / "hello.c"
        subprocess.run([source_compiler.resolve(), "build", "--emit-c-only", c_file,
                        ROOT / "tests/linker/wasi_hello.run"], check=True)
        run_object = cc("run_main", c_file.read_text(), "-I", prefix / "include/run",
                        "-O1", "-fsanitize=undefined", target="wasm32-wasi")
        # Test a plain Run source build first, then add an ordinary C object's
        # CRT constructors. They read stdin and run in priority order before main.
        io = cc("startup", """
            #include <stdio.h>
            static int c;
            __attribute__((constructor(201))) static void second(void) {
                printf("stdin %c\\n", c);
            }
            __attribute__((constructor(200))) static void first(void) { c = getchar(); }
        """, target="wasm32-wasi")
        libraries = prefix / "lib"
        for with_ctors in (False, True):
            objects = [run_object, io] if with_ctors else [run_object]
            if compiler:
                objects += [libraries / name for name in (
                    "crt1-command.o", "librunrt.a", "librunxev.a",
                    "libc.a", "libzigc.a", "libcompiler_rt.a", "libubsan_rt.a")]
            if compiler and not with_ctors:
                # The comparison SDK above supplies libc and CRT objects for the
                # external client. A direct build uses the installed Run sources.
                subprocess.run([compiler.resolve(), "build", "--linker=run", "--target", "wasm32-wasi",
                                "-o", output, ROOT / "tests/linker/wasi_hello.run"],
                               env=dict(os.environ, PATH=""), check=True)
            else:
                link(*objects, runtime=libraries, target="wasm32-wasi")
            run = subprocess.run(["node", "--no-warnings", ROOT / "tests/linker/wasi_command.cjs",
                                  output, "two words", "λ"], input="Z", capture_output=True, text=True, timeout=30)
            assert run.returncode == 23, (run.returncode, run.stderr)
            assert run.stderr == "stderr 3 λ\n", run.stderr
            assert run.stdout == ("stdin Z\n" if with_ctors else "") + "hello two words 42\n", run.stdout
        print("Generated Run command passed with WASI libc, scheduler, argv, stdin, stdout and stderr")

    print("wasm32 direct/indirect calls, data layout, WASI _start and atomic failures passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path)
    parser.add_argument("--source-compiler", type=Path)
    parser.add_argument("--wasi-prefix", type=Path)
    args = parser.parse_args()
    if bool(args.source_compiler) != bool(args.wasi_prefix):
        parser.error("--source-compiler and --wasi-prefix must be supplied together")
    CACHE.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE, prefix="wasm-link-") as tmp:
        run_tests(Path(tmp), args.compiler, args.source_compiler, args.wasi_prefix)
