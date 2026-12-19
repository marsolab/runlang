// Invoke the real freestanding module using the Wasm i64 ABI.
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");

const moduleObject = new WebAssembly.Module(readFileSync(process.argv[2]));
assert.deepEqual(WebAssembly.Module.imports(moduleObject), []);
const api = new WebAssembly.Instance(moduleObject).exports;
if (process.argv[3] === "library") {
    assert.equal(api.main, undefined);
    assert.equal(api.run_main__main, undefined);
    assert.equal(api._start, undefined);
    assert.equal(api.run_main__ping(), undefined);
    assert.equal(api.run_main__compute(8n), 4294967455n);
    assert.equal(api.run_main__countdown(8n), 31n);
    assert.equal(api.run_main__relation(-(1n << 63n), (1n << 63n) - 1n), 14n);
    assert.equal(api.run_main__weighted(1n, -2n, 3n, -4n, 5n, -6n, 1n << 32n, -8n), 30064770987n);
} else {
    assert.equal(api.run_main__result(8n), 4294967455n + 31n);
}
console.log("ABI OK");
