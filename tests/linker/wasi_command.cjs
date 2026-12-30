// Run a WASI Preview 1 command with inherited stdio and a controlled argv.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { WASI } = require('node:wasi');

const bytes = fs.readFileSync(process.argv[2]);
assert(WebAssembly.validate(bytes));
const moduleObject = new WebAssembly.Module(bytes);
assert(WebAssembly.Module.imports(moduleObject).every(x => x.module === 'wasi_snapshot_preview1'));
const wasi = new WASI({ version: 'preview1', args: ['hello', ...process.argv.slice(3)], returnOnExit: true });
// Node 18 exposes the same Preview 1 imports directly on the instance.
const imports = typeof wasi.getImportObject === 'function'
  ? wasi.getImportObject()
  : { wasi_snapshot_preview1: wasi.wasiImport };
process.exitCode = wasi.start(new WebAssembly.Instance(moduleObject, imports));
