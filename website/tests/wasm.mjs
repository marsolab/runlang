import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const root = new URL("../../", import.meta.url);
const bytes = readFileSync(process.argv[2] || new URL("website/public/run-playground.wasm", root));
const module = new WebAssembly.Module(bytes);
assert.deepEqual(WebAssembly.Module.imports(module), []);
const wasm = new WebAssembly.Instance(module).exports;
assert.deepEqual(Object.keys(wasm).sort(), [
  "alloc", "check", "dealloc", "format", "getResultLen", "getResultPtr", "memory", "parse", "run", "tokenize",
]);
const encoder = new TextEncoder();
const decoder = new TextDecoder();

function call(action, source) {
  const bytes = encoder.encode(source);
  const ptr = wasm.alloc(bytes.length);
  assert.ok(ptr);
  new Uint8Array(wasm.memory.buffer).set(bytes, ptr);
  wasm[action](ptr, bytes.length);
  wasm.dealloc(ptr, bytes.length);
  const result = new Uint8Array(wasm.memory.buffer, wasm.getResultPtr(), wasm.getResultLen());
  return JSON.parse(decoder.decode(result));
}

function program(body) {
  return `package main\npub fun main() {\n    ${body}\n}\n`;
}

const component = readFileSync(new URL("website/src/components/playground/Playground.tsx", root), "utf8");
const initial = /const DEFAULT_CODE = `([^`]*)`/.exec(component)[1];
assert.deepEqual(call("run", initial), {ok: true, output: "Hello, Run!\n0\n1\n2\n3\n4\n"});
for (const [name, output] of [["hello", "Hi there! 👋\n"], ["simple_fun", "Hi there\n"]]) {
  const source = readFileSync(new URL(`examples/${name}/main.run`, root), "utf8");
  assert.deepEqual(call("run", source), {ok: true, output});
}

// The playground checker covers the full compiler even where the
// playground interpreter cannot execute slice operations.
const portable = readFileSync(new URL("examples/simd/main.run", root), "utf8");
assert.equal(call("check", portable).ok, true);
const invalidKernel = portable.replace("(x + y) * y", "x + 1");
assert.match(call("check", invalidKernel).errors[0].message, /unsupported simd\.map2 kernel expression/);

const tokens = call("tokenize", initial);
assert.deepEqual(tokens[0], {tag: "kw_package", text: "package", line: 1, col: 1});
assert.equal(tokens.at(-1).tag, "eof");
const ast = call("parse", initial);
assert.equal(ast[0].index, 0);
assert.equal(ast[0].tag, "root");
assert.ok(ast.some(n => n.tag === "for_in_stmt"));
assert.deepEqual(call("check", initial), {ok: true, errors: [], nodeCount: ast.length});

const unformatted = 'package main\npub fun main(){println(1)}';
const formatted = call("format", unformatted);
assert.deepEqual(formatted, {ok: true, result: 'package main\n\npub fun main() {\n    println(1)\n}\n'});
assert.deepEqual(call("format", formatted.result), formatted);
const syntax = 'package main\npub fun main( {';
assert.deepEqual(call("format", syntax), {ok: false, result: "parse error"});
assert.equal(call("check", syntax).errors[0].line, 2);
assert.match(call("run", syntax).error, /parse error at line 2/);

const invalid = program("println(missing)");
const diagnostic = call("check", invalid).errors[0];
assert.equal(diagnostic.line, 3);
assert.equal(diagnostic.col, 13);
assert.match(diagnostic.message, /undefined reference to 'missing'/);
assert.equal(call("run", invalid).error, diagnostic.message);
assert.equal(call("check", program('let n int = "wrong"')).ok, false);
for (const [line, token, message] of [
  ["m := alloc(map[bool]int)", "bool", /unsupported map key type/],
  ["m := alloc(map[int]&int)", "&int", /unsupported map value type/],
  ['c := alloc(chan[int], allocator: "bad")', '"bad"', /unsupported allocator/],
]) {
  const issue = call("check", program(line)).errors[0];
  assert.equal(issue.line, 3);
  assert.equal(issue.col, line.indexOf(token) + 5);
  assert.match(issue.message, message);
}
assert.equal(call("check", program("m := alloc(map[string]int)")).ok, true);
for (const declaration of ['test "named" (t) {}', 'bench "named" (b) {}']) {
  const text = "package main\n  " + declaration;
  const issue = call("check", text).errors[0];
  assert.match(issue.message, /named test blocks/);
  assert.deepEqual([issue.line, issue.col], [2, 3]);
  assert.deepEqual(call("run", text), {ok: false, output: "", error: issue.message});
  assert.ok(call("parse", text).some(node => node.tag === "test_decl"));
}
assert.equal(call("check", program('println("test")')).ok, true);
assert.deepEqual(call("run", program('print("a", 2)')), {ok: true, output: "a 2"});
for (const op of ["/", "%"]) {
  const constant = program('println("before")\n    println(1 ' + op + ' 0)');
  const rejection = call("check", constant).errors[0];
  assert.match(rejection.message, /division by zero/);
  assert.deepEqual(call("run", constant), {ok: false, output: "", error: rejection.message});
  const dynamic = program('var zero = 0\n    println("before")\n    println(1 ' + op + ' zero)');
  assert.deepEqual(call("run", dynamic), {ok: false, output: "before\n", error: "division by zero"});
}
assert.deepEqual(call("run", program("println(-9223372036854775808 / -1, -0x8000_0000_0000_0000 % -1)")), {
  ok: true, output: "-9223372036854775808 0\n",
});
assert.deepEqual(call("run", program('println("a\\012Ж?\\\\\\\"\\n\\t")')), {
  ok: true, output: "a\x0012Ж?\\\"\n\t\n",
});
const nested = program("println(" + "(".repeat(2048) + "1" + ")".repeat(2048) + ")");
assert.equal(call("check", nested).ok, false);
assert.equal(call("format", nested).ok, false);
assert.equal(call("run", nested).ok, false);
assert.match(call("run", program("for {}")).error, /execution limit/);
assert.equal(call("check", 'package main\nuse "strings"\npub fun main(){println(strings.contains("a","a"))}').ok, true);
assert.equal(call("check", 'package main\nuse "missing/import"\npub fun main(){}').ok, false);
const memory = 'package main\nuse "unsafe/memory"\npub fun main(){println(memory.memcmp(0,0,0))}';
assert.equal(call("check", memory).ok, true);
assert.equal(call("check", memory.replace("unsafe/memory", "unsafe/missing")).ok, false);
assert.equal(call("check", memory).ok, true);

assert.deepEqual(call("run", program('println(3.5 * 2.0, true and not false, 0x10 + 0b11)')), {
  ok: true, output: "7 true 19\n",
});
const recursion = "package main\nfun f(n int) int {if n == 0 {return 1}\nreturn n*f(n-1)}\npub fun main(){println(f(6))}\n";
assert.deepEqual(call("run", recursion), {ok: true, output: "720\n"});
assert.match(call("run", recursion.replace("f(6)", "f(256)")).error, /call depth/);
const comment = call("format", program("println((2+3)*4) // group"));
assert.equal(comment.ok, true);
assert.match(comment.result, /println\(\(2 \+ 3\) \* 4\) \/\/ group/);
const before = wasm.memory.buffer.byteLength;
for (let i = 0; i < 40; ++i) {
  assert.equal(call("check", invalid).ok, false);
  assert.equal(call("run", initial).ok, true);
  assert.deepEqual(call("tokenize", ""), [{tag: "eof", text: "", line: 1, col: 1}]);
}
assert.ok(wasm.memory.buffer.byteLength <= before + 4 * 1024 * 1024, "editor memory grew across repeated calls");
console.log("Playground passed all five WebAssembly operations, both examples and repeated edits.");
