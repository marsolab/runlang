"""Run installed native/C string parity, an instrumented native C ABI caller, and optional WASI parity."""
import argparse
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
EXPECTED = ('0 true 8\n6 206 187 0 226 λ\nA\0B\t123456712345678😀\\"\r\n'
            'λ/0009/false/%\n[λ\0☕-42-true] x64\nλ 1 ☕ true true\nbb/true/ok\n0=65 1=0 2=955 4=9749 7=128512 11=65533 \nline false 3\n').encode()
STDERR = 'mix -4294967297 true λ\0☕\n'.encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix', type=Path, required=True)
    parser.add_argument('--wasi-prefix', type=Path)
    parser.add_argument('--zig', default='zig')
    opts = parser.parse_args()
    prefix = opts.prefix.resolve()
    compiler = prefix / 'bin/run'
    zig = Path(shutil.which(opts.zig) or opts.zig).resolve()
    env = dict(os.environ, PATH=str(zig.parent) + os.pathsep + os.environ.get('PATH', ''))
    cache = ROOT / '.zig-cache'
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache, prefix='strings-test-') as tmp:
        work = Path(tmp)

        def run(*argv, check=True):
            process_env = dict(env, PATH="") if "--backend=native" in argv else env
            p = subprocess.run(argv, cwd=work, env=process_env, capture_output=True, timeout=120)
            if check and p.returncode:
                raise RuntimeError(f'{argv}: {p.returncode}\n{p.stderr.decode(errors="replace")}')
            return p

        def build(name, source, flags=(), native=True, sdk=prefix, check=True):
            return run(compiler, 'build', *(['--backend=native'] if native else []),
                       '--runtime-prefix', sdk, *flags, '-o', work / name, source, check=check)

        for name, native in [('reference', False), ('native', True)]:
            build(name, HERE / 'app.run', native=native)
            p = run(work / name)
            assert (p.stdout, p.stderr) == (EXPECTED, STDERR), (name, p.stdout, p.stderr)

        if opts.wasi_prefix:
            build('test.wasm', HERE / 'app.run', flags=['--target', 'wasm32-wasi'], sdk=opts.wasi_prefix.resolve())
            p = run('node', '--no-warnings', ROOT / 'tests/linker/wasi_command.cjs', work / 'test.wasm')
            assert (p.stdout, p.stderr) == (EXPECTED, STDERR), (p.stdout, p.stderr)

        for expr, diagnostic in [('s[-1]', b'string index out of bounds'), ('s[1..3]', b'string range out of bounds')]:
            source = work / 'trap.run'
            source.write_text(f'package main\nuse "fmt"\npub fun main() {{ s := "ab"\nfmt.println({expr}) }}\n')
            results = []
            for native in (False, True):
                build('trap', source, native=native)
                p = run(work / 'trap', check=False)
                assert p.returncode == -signal.SIGABRT and diagnostic in p.stderr, p
                results.append((p.stdout, p.stderr))
            assert results[0] == results[1], results

        source = work / 'invalid.run'
        for decl in ['pub fun bad(s string) int { return len(s) }', 'pub fun bad() string { return "a" }']:
            source.write_text(f'package lib\n{decl}\n')
            result = build('bad.o', source, ['-c'], check=False)
            assert result.returncode and b'string' in result.stderr and not (work / 'bad.o').exists(), result

        source.write_text('package main\nuse "fmt"\nfun box(xs ...any) { fmt.println(xs) }\npub fun main() { box(42, true) }\n')
        for native in (False, True):
            build('variadic', source, native=native)
            p = run(work / 'variadic')
            assert (p.stdout, p.stderr) == (b'42 true\n', b''), p
        source.write_text(r'package main' + '\n' + r'pub fun main() { s := "\q" }' + '\n')
        for native in (False, True):
            p = build('escape', source, native=native, check=False)
            assert p.returncode and b'escape' in p.stderr and not (work / 'escape').exists(), p

        if shutil.which('node'):
            source.write_text('package lib\npub fun scalar(v int) int { return v + 1 }\n')
            build('scalar.o', source, ['--target', 'wasm32-freestanding', '-c'])
            run('node', '-e', """
                const assert = require('node:assert/strict');
                const mod = new WebAssembly.Module(require('fs').readFileSync('scalar.o'));
                assert.deepEqual(WebAssembly.Module.imports(mod), []);
                assert.equal(new WebAssembly.Instance(mod).exports.run_main__scalar(41n), 42n);
            """)

        runtime = ROOT / 'stage0/runtime'
        targets = [(prefix, [], [])]
        if opts.wasi_prefix:
            targets.append((opts.wasi_prefix.resolve(), ['--target', 'wasm32-wasi'], ['-target', 'wasm32-wasi']))
        for sdk, native_target, cc_target in targets:
            build('lib.o', HERE / 'managed', ['-c', *native_target], sdk=sdk)
            run(zig, 'cc', *cc_target, '-O1', '-D_GNU_SOURCE', '-ffunction-sections', '-fsanitize=undefined', '-x', 'c', '-c', runtime / 'run_system_snapshot.inc',
                '-Dmalloc=probe_malloc', '-Dcalloc=probe_calloc', '-Dfree=probe_free', '-o', 'instrumented.o')
            run(zig, 'cc', *cc_target, '-c', HERE / 'lifetime.c', '-o', 'caller.o')
            run(zig, 'cc', *cc_target, '-fsanitize=undefined', 'caller.o', 'lib.o', 'instrumented.o',
                sdk / 'lib/librunrt.a', sdk / 'lib/librunxev.a', *([] if cc_target else ['-lpthread']),
                '-o', 'lifetime')
            runner = ['node', '--no-warnings', ROOT / 'tests/linker/wasi_command.cjs'] if cc_target else []
            print(run(*runner, work / 'lifetime').stdout.decode().strip())
        print('Native/C string output, diagnostics and C ABI passed' + (' including WASI output' if opts.wasi_prefix else ''))


if __name__ == '__main__':
    main()
