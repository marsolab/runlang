// The Python harness runs each command inside a temporary directory.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { WASI } = require('node:wasi');

const [binary, ...args] = process.argv.slice(2);
const program = new WebAssembly.Module(fs.readFileSync(binary));
const imports = WebAssembly.Module.imports(program);
assert(imports.length > 0 && imports.every(i => i.module === 'wasi_snapshot_preview1' && i.kind === 'function'));
const wasi = new WASI({
    version: 'preview1',
    args: ['/bin/run', ...args],
    preopens: { '/': process.cwd() },
    env: { HOME: '/', TMPDIR: '/' },
    returnOnExit: true,
});
// Node 18 exposes Preview 1 directly, as in the linker test host.
const host = typeof wasi.getImportObject === 'function'
    ? wasi.getImportObject()
    : { wasi_snapshot_preview1: wasi.wasiImport };
const instance = new WebAssembly.Instance(program, host);
try {
    process.exitCode = wasi.start(instance);
} catch (error) {
    if (!(error instanceof WebAssembly.RuntimeError && error.message === 'unreachable')) throw error;
    process.exitCode = 134;
}
