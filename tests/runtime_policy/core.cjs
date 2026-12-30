const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");

const core = new WebAssembly.Module(readFileSync(process.argv[2]));
assert.deepEqual(WebAssembly.Module.imports(core), []);
const api = new WebAssembly.Instance(core).exports;
const mem = new Uint8Array(api.memory.buffer);
const end = BigInt(mem.length);
const input = Uint8Array.from({ length: 5120 }, (_, i) => (i * 37 + 257) & 255);
const start = 129;
const from = (n) => BigInt(start + n);

for (const n of [0, 1, 7, 8, 9, 15, 16, 17, 31, 32, 33, 63, 64, 65, 127, 128, 129, 255, 256, 257, 511, 512, 513, 1023, 1024, 1025, 4095, 4096, 4097]) {
    const size = BigInt(n);
    const tail = end - size;
    const original = input.slice(0, n);
    mem.set(original, Number(tail));
    for (const byte of [-1, 0, 1, 128, 252, 257]) {
        assert.equal(api.run_rtcore__indexByte(tail, BigInt(byte), size), BigInt(original.indexOf(byte & 255)));
        const hits = original.reduce((sum, b) => sum + Number(b === (byte & 255)), 0);
        assert.equal(api.run_rtcore__countByte(tail, BigInt(byte), size), BigInt(hits));
    }
    assert.equal(api.run_rtcore__memcpy(from(0), tail, size), from(0));
    assert.deepEqual(mem.slice(start, start + n), original);
    assert.equal(api.run_rtcore__memcmp(from(0), tail, size), 0n);
    for (const pos of [0, 7, 32, 63, n - 1]) {
        if (pos < 0 || pos >= n) continue;
        mem[start + pos] ^= 128;
        assert.equal(api.run_rtcore__memcmp(from(0), tail, size), BigInt(mem[start + pos] - original[pos]));
        mem[start + pos] ^= 128;
    }
    assert.equal(api.run_rtcore__memset(tail, -2n, size), tail);
    assert.deepEqual(mem.slice(Number(tail)), new Uint8Array(n).fill(254));
    for (const delta of [-257, -128, -65, -64, -63, -8, -7, -1, 0, 1, 3, 8, 32, 63, 64, 65, 128, 257]) {
        mem.set(input, start);
        const dst = 320 + delta;
        const expected = input.slice().copyWithin(dst, 320, 320 + n);
        assert.equal(api.run_rtcore__memmove(from(dst), from(320), size), from(dst));
        assert.deepEqual(mem.slice(start, start + input.length), expected);
    }
}

mem.set([128, 0, 127, 255], start);
assert(api.run_rtcore__memcmp(from(0), from(2), 2n) > 0n);
assert(api.run_rtcore__memcmp(from(2), from(0), 2n) < 0n);
assert.equal(api.run_rtcore__memcmp(end, 0n, -1n), 0n);
mem.set([0xf0, 0x9f, 0x98, 0x80, 0xc2], mem.length - 5);
assert.equal(api.run_rtcore__stringDecode(end - 5n, 5n, 0n), 0x1f600n * 8n + 4n);
assert.equal(api.run_rtcore__stringDecode(end - 5n, 5n, 4n), 0xfffdn * 8n + 1n);
assert.equal(api.run_rtcore__stringDecode(end, 0n, 0n), -1n);
assert.equal(api.run_rtcore__sliceBytes(1n << 30n, 4n, 0x7fffffffn), -1n);
assert.equal(api.run_rtcore__sliceAppendCapacity(3n, 3n, 8n, 48n, 0n, 0n), 6n);
assert.equal(api.run_rtcore__sliceAppendCapacity(3n, 3n, 8n, 47n, 0n, 0n), -1n);
