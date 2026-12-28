const assert = require("node:assert/strict");
const fs = require("node:fs");
const { WASI } = require("node:wasi");

const [path, ...args] = process.argv.slice(2);
const moduleObject = new WebAssembly.Module(fs.readFileSync(path));
const wasi = new WASI({ version: "preview1", args: ["slices.wasm", ...args], returnOnExit: true });
const instance = new WebAssembly.Instance(moduleObject, wasi.getImportObject());
try {
    process.exitCode = wasi.start(instance);
} catch (error) {
    // Turn the libc abort trap into a stable status, leaving guest stderr intact.
    assert(error instanceof WebAssembly.RuntimeError && error.message === "unreachable");
    process.exitCode = 134;
}
