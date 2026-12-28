const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");

const moduleObject = new WebAssembly.Module(readFileSync(process.argv[2]));
assert.deepEqual(WebAssembly.Module.imports(moduleObject), []);
const api = new WebAssembly.Instance(moduleObject).exports;
assert.equal(api.run_words__machine(), 10n);
const min = -(1n << 63n);
const values = [min, -17n, -1n, 0n, 1n, 3n, ~min];
for (const a of values) {
    for (const b of values) {
        const product = BigInt.asUintN(64, a) * BigInt.asUintN(64, b);
        assert.equal(api.run_words__high(a, b), BigInt.asIntN(64, product >> 64n));
        if (b === 0n) {
            assert.throws(() => api.run_words__quotient(a, b), WebAssembly.RuntimeError);
            assert.throws(() => api.run_words__unsignedRemainder(a, b), WebAssembly.RuntimeError);
            continue;
        }
        const ua = BigInt.asUintN(64, a);
        const ub = BigInt.asUintN(64, b);
        assert.equal(api.run_words__quotient(a, b), BigInt.asIntN(64, a / b));
        assert.equal(api.run_words__remainder(a, b), a % b);
        assert.equal(api.run_words__unsignedQuotient(a, b), BigInt.asIntN(64, ua / ub));
        assert.equal(api.run_words__unsignedRemainder(a, b), BigInt.asIntN(64, ua % ub));
    }
}
const bytes = new Uint8Array(api.memory.buffer, 8, 3);
bytes.set([1, 255, 3]);
assert.equal(api.run_words__exchange(9n, 384n), 255n);
assert.deepEqual([...bytes], [1, 128, 3]);

const view = new DataView(api.memory.buffer);
// Unaligned runs and an exact end-of-memory block must select the first
// mismatching 64-bit lane, without requiring a byte of padding.
const firstWord = api.run_words__firstDifferentWord;
const block = view.byteLength - 64;
for (let i = 0; i < 64; ++i) {
    view.setUint8(67 + i, i);
    view.setUint8(block + i, i);
}
assert.equal(firstWord(67n, BigInt(block)), 64n);
for (let i = 63; i >= 0; --i) {
    view.setUint8(block + i, i ^ 0x80);
    assert.equal(firstWord(67n, BigInt(block)), BigInt(i & ~7));
    assert.equal(firstWord(BigInt(block), 67n), BigInt(i & ~7));
}
assert.throws(() => firstWord(BigInt(block + 1), BigInt(block + 1)), WebAssembly.RuntimeError);
view.setBigInt64(9, -0x102030405060708n, true);
assert.equal(api.run_words__exchangeWord(9n, min), -0x102030405060708n);
assert.equal(view.getBigInt64(9, true), min);
assert.equal(view.getUint8(8), 1);
assert.equal(view.getUint8(17), 0);

assert.equal(api.run_words__trailingZeros(0n), 64n);
for (let i = 0n; i < 64n; i++) {
    assert.equal(api.run_words__trailingZeros(-1n << i), i);
}

assert.equal(api.run_words__leadingZeros(0n), 64n);
for (let i = 0n; i < 64n; i++) {
    assert.equal(api.run_words__leadingZeros(1n << i), 63n - i);
}
for (const a of values) {
    for (let n = -65n; n <= 129n; n++) {
        const shift = n & 63n;
        assert.equal(api.run_words__left(a, n), BigInt.asIntN(64, a << shift));
        assert.equal(api.run_words__right(a, n),
                     BigInt.asIntN(64, BigInt.asUintN(64, a) >> shift));
        assert.equal(api.run_words__combine(a, n), a | n);
    }
}

for (const bytes of [2, 4]) {
    const end = view.byteLength - bytes;
    const exchange = api["run_words__exchange" + (bytes * 8)];
    const low = BigInt.asUintN(bytes * 8, -2n);
    view.setUint8(end - 1, 0xa5);
    for (let i = end; i < view.byteLength; ++i) view.setUint8(i, 0xff);
    assert.equal(exchange(BigInt(end), -2n), low + 1n);
    assert.equal(exchange(BigInt(end), 0n), low);
    assert.equal(view.getUint8(end - 1), 0xa5);
    assert.throws(() => exchange(BigInt(end + 1), 0n), WebAssembly.RuntimeError);
}

const blockEnd = view.byteLength - 64;
view.setUint8(blockEnd - 1, 0x3e);
assert.equal(api.run_words__streamFill(BigInt(blockEnd), -127n), BigInt(blockEnd));
assert.equal(view.getUint8(blockEnd - 1), 0x3e);
for (let i = blockEnd; i < view.byteLength; ++i) assert.equal(view.getUint8(i), 0x81);
assert.throws(() => api.run_words__streamFill(BigInt(blockEnd + 1), 0n), WebAssembly.RuntimeError);

const edge = view.byteLength - 16;
view.setUint8(edge - 1, 0xc3);
assert.equal(api.run_words__fill16(BigInt(edge), 0x1a5n), BigInt(edge));
assert.equal(view.getUint8(edge - 1), 0xc3);
for (let i = edge; i < view.byteLength; ++i) assert.equal(view.getUint8(i), 0xa5);
assert.throws(() => api.run_words__fill16(BigInt(edge + 1), -1n), WebAssembly.RuntimeError);
