---
title: "Compiler Status"
sidebar:
  order: 1
---

:::note[Development preview]
This page describes the self-hosted compiler in development. Source paths and Zig commands are relative to the [repository root](https://github.com/marsolab/runlang). For the public toolchain, see [Installation](/getting-started/installation/).
:::

Run builds applications, libraries and its own compiler package using a native backend and linker written in Run. A host C compiler builds the initial executable from `bootstrap/run.c`. Subsequent builds compile the runtime from the installed Run sources. See the [bootstrap procedure](/reference/self-hosting-plan/).

## Direct machine-code generation

The frontend lowers checked functions to instructions with numbered local slots and branch destinations. Run selects target instructions, writes objects and resolves symbols in the compiler process. The explicit `--backend=native` and `--linker=run` options select the defaults.

```sh
run build -o app main.run
run build -g -o app-debug main.run
run build -c --target x86_64-windows-gnu -o math.obj math/
run build --target wasm32-freestanding -o math.wasm math/
run build --shared --target aarch64-ios -o libmath.dylib math/
```

The native backend generates objects for every target below. It supports integer and floating-point arithmetic, vector operations, functions and callbacks, globals, records, tagged values, checked references, strings, slices, maps, channels and tasks. Method calls through [interfaces](/tour/18-interfaces/) select an implementation at runtime. Both value and reference receivers work with local, imported and SDK contracts.

All ten numeric vector types use NEON on ARM64 and SSE2 on x86-64 for
addition, subtraction, multiplication, comparisons, selection and
floating-point division. The compiler splits 256-bit vectors into two
128-bit parts. Use `--scalar-simd` to force scalar execution.
WASI defaults to scalar operations. Pass `--target wasm32-wasi --wasm-simd`
to enable SIMD128. See the [SIMD operation table](/reference/specification/#platform-mapping).

For ordinary numeric slices, [`simd.map2`](/reference/specification/#portable-slice-kernels)
selects a loop before processing the input. On x86-64 a single executable
can use AVX2 when both CPU and OS support it, falling back to SSE2.
Use `--simd-width=128` to omit the AVX2 loop. ARM64 uses NEON and
WASI supports the same opt-in SIMD128 mode as fixed-width vectors.

### Automatic loop vectorization

The native compiler can vectorize ordinary range loops over numeric
slices. No import or vector type is required.

```go
fun transform(dst []f32, a []f32, b []f32) {
    for i in 0..len(dst) {
        dst[i] = (a[i] + b[i]) * b[i]
    }
}
```

The range must start at zero. The loop can read up to two local slices
and write one, all indexed by the loop variable with the same element
type (`i8`, `i16`, `i32`, `f32` or `f64`). The compiler can broadcast a
constant or a stable local scalar. It also recognizes `i32` sums and
conditional minimum and maximum updates. It preserves scalar evaluation
for calls, indirect indexing, floating-point reductions and expressions
whose intermediate precision could change.

The loop still runs up to the original upper bound. A short slice raises
the usual bounds error at the first invalid index. The compiler switches
to scalar execution for trailing elements and overlapping slices that
require sequential updates.

Use `run build --report-simd` to see the decision for each numeric range
loop on stderr. A vectorized loop may still take its scalar path at
runtime. Use `--scalar-simd` for a reference build or `--simd-width=128`
to omit AVX2. WASI requires `--wasm-simd` for vector instructions.

### Freestanding objects

Use `--freestanding -c` to generate a native object without Run runtime calls. It implies `--backend=native` and exports `run_<package>__<function>` symbols. For example, `pub fun twice(n int) int` in `package mathbox` exports `int64_t run_mathbox__twice(int64_t)`. The caller supplies the stack. These functions have no scheduler polls, so keep their stack use and execution time bounded. Calls outside the module fail with `FreestandingExternalCall`. Managed strings and collections require runtime helpers.

Freestanding integer division and remainder use native instructions on x86-64, AArch64 and WebAssembly. On 32-bit Android they use a 64-step division loop. Signed division truncates toward zero. Dividing the minimum signed integer by −1 wraps to that same integer with remainder zero. A constant zero divisor fails compilation. A dynamic zero divisor traps without a runtime diagnostic.

With `use "unsafe"`, `unsafe.loadByte(address)` reads an unsigned byte and `unsafe.storeByte(address, value)` writes the low eight bits. `unsafe.loadWord` and `unsafe.storeWord` read and write eight bytes in the target's byte order, including at unaligned addresses. Addresses and values use the 64-bit `int` ABI. The caller must keep the storage alive and check bounds and write permissions. These intrinsics skip ownership and generation checks.

Import `unsafe/memory` for `memory.memcpy`, `memory.memmove`, `memory.memset` and `memory.memcmp`. These functions work in freestanding objects and in both hosted backends. Hosted code can use `unsafe.sliceData` to borrow the address of a writable `[]byte`. See [raw memory operations](/stdlib/packages/#raw-memory-operations) for the contracts.

Use `wasm32-freestanding` for independent scalar functions and immutable numeric globals. Use `wasm32-wasi` for a command with the Run runtime. A hosted library exposes wrappers for supported C ABI values, including records and callbacks. Internal calls use word-sized slots and checked handles. The tests under `tests/native_codegen/exports/` show the public declarations and cleanup rules.

Use `-g` for native source locations. Use `--emit-c-only output.c` for an explicit C export or `--emit-c output.c` alongside a normal build. The side output is independent of the native executable. A language feature can be available on one backend before the other.

`zig build test-source-runtime test-source-corpus test-source-wasm test-source-windows` checks the production compiler. `zig build test-native-codegen test-native-corpus` compares the older backends in the separate comparison SDK. [Direct bootstrap](/reference/self-hosting-plan/) checks that two generations produce identical executable bytes.

The table lists build targets. A successful link checks the object format and symbols. Runtime behavior needs a host, device, simulator or emulator for that architecture.

## Link targets

| System | Target names | Output |
| --- | --- | --- |
| macOS | `aarch64-macos`, `x86_64-macos` | Mach-O executable |
| Linux with glibc | `aarch64-linux-gnu`, `x86_64-linux-gnu` | ELF executable or object-linked shared library |
| Windows | `aarch64-windows-gnu`, `x86_64-windows-gnu` | PE32+ console executable or object-linked DLL |
| WebAssembly | `wasm32-wasi`, `wasm32-freestanding` | WASI Preview 1 command or standalone module from objects |
| Android | `aarch64-linux-android`, `arm-linux-androideabi`, `x86-linux-android`, `x86_64-linux-android` | ELF shared library |
| iOS device | `aarch64-ios` | Mach-O dynamic library |
| iOS Simulator | `aarch64-ios-simulator`, `x86_64-ios-simulator` | Simulator Mach-O dynamic library |

The same installation can build for any of these targets. Keep `bin/run` and `share/run` together. Use `--runtime-prefix PATH` to select an alternate installation and `--runtime-source DIR` to build a linked output from a different runtime source tree.

```sh
run build --target aarch64-linux-gnu -o app-linux main.run
run link -o app entry.o libexample.a
run build --target wasm32-wasi -o app.wasm main.run
run link --target wasm32-freestanding -o module.wasm funcs.o
```

A normal desktop executable includes the Run runtime and imports the platform libraries. The WASI command imports Preview 1 functions. To create libraries and headers for C clients, run `run install --runtime-only --target aarch64-linux-gnu --prefix sdk/linux-arm64 .` from the repository root. The optional shared runtime must be distributed with applications explicitly linked to it.

### Libraries for mobile applications

Build a package containing public functions. The C entry points use the `run_main__` prefix. These builds include the Run runtime for the selected ABI.

```sh
run build --shared --target aarch64-ios --ios-min 15.0 -o liblogic.dylib logic/
run build --shared --target aarch64-linux-android --android-api 29 -o liblogic.so logic/
```

Select a simulator triple for iOS simulators. Use the normal Xcode signing and distribution process for an application. Package Android libraries for each ABI. The default minimum versions are iOS 15.0 and Android API 29. For existing mobile objects use `run link --shared --target <triple> -o <library> <objects...>`.

### Thread-local storage in object files

`run link` accepts native thread-local storage (TLS) from separately compiled objects and selected archive members. For example, compile the library objects as position-independent code and link them together.

```sh
zig cc -target x86_64-linux-gnu -O2 -fPIC -c data.c -o data.o
zig cc -target x86_64-linux-gnu -O2 -fPIC -c access.c -o access.o
run link --shared --target x86_64-linux-gnu -o libstate.so data.o access.o
```

On Linux a hosted `main` produces a position-independent executable with glibc startup. A self-contained `_start` without a main function produces a static ELF executable. Its startup code must initialize the thread pointer and copy the TLS template. See `tests/linker/tls/start.c` for a minimal example.

ELF64 images store initialized bytes in `.tdata` and reserve a zero-filled `.tbss` tail. The `PT_TLS` header records the template size, total size and alignment. Android shared libraries on both 64-bit targets use at least 64-byte alignment. Use Android API 29 or later for native ELF TLS.

| Object target | Supported TLS accesses |
| --- | --- |
| ELF x86-64 | Local-exec `TPOFF32/64`, initial-exec `GOTTPOFF`, `TLSGD`, `TLSLD`, `DTPOFF32/64` and the `GOTPC32_TLSDESC` / `TLSDESC_CALL` sequence |
| ELF AArch64 | Local-exec MOVW, ADD and scaled load/store relocations, initial-exec GOT page/load and literal loads, and the TLSDESC ADRP/LDR/ADD/CALL sequence |
| PE32+ x64 and Arm64 | Native `_Thread_local` and MSVC-style `__declspec(thread)`, ordered `.tls$` contributions, `_tls_index`, template bounds and `.CRT$XL` callbacks. Both support SECREL, including Arm64 HIGH12A, LOW12A and LOW12L. |

For executables the linker relaxes recognized instruction sequences to local-exec. Shared libraries use loader relocations for module IDs, offsets or descriptors. Use `-fPIC` with a dynamic model for general shared library use. Initial-exec needs static TLS space from the loader. Local-exec references in a shared library fail with `LocalExecTlsInSharedObject`.

The ELF32 Android targets, legacy AArch64 TLSGD/TLSLD instruction sequences and compiler-emulated TLS are outside this support. On Windows, access DLL-owned TLS through exported functions. The linker does not synthesize cross-DLL TLS variable imports.

## Verified behavior

| Area | Verification |
| --- | --- |
| Frontend | The lexer matches 405 token snapshots and the parser matches 558 syntax tree snapshots. |
| Semantic checker | Regression cases cover declarations, types, map keys and values, allocation arguments, SDK calls and ownership. |
| Native compilation | The host and WASI corpus checks compare output, exit status and diagnostics. Runtime tests link independent clients to Run-built libraries. |
| C export | The compatibility suite compares generated source and checks the reviewed seed and SDK snapshots. |
| Self-compilation | Each generation uses a fresh source-only directory with an empty `PATH`. Generations 2 and 3 must have identical bytes. |
| Tooling | The Run CLI handles formatting, language-server requests and debugger control. [`run test`](/tour/35-testing/) executes named blocks and `test_*` functions in native package binaries. |

For `package main`, `run check` verifies that direct SDK function and method calls
have native implementations, including calls in locally imported packages.
Standalone libraries can type-check against SDK declarations alone.

Calls through [interfaces](/tour/18-interfaces/) support user packages and SDK contracts. [Closures](/tour/23-closures/) capture variables by reference in native builds for every target and in `run ir`. The C export path (`--emit-c`, `--emit-c-only`), `--unsafe-c-abi` sources and freestanding objects reject capturing closures with a diagnostic. Passing a capturing closure to a C function-pointer parameter stops the program with a runtime error. The rules for captured variables, including the programs that stop at run time, are in the [closure design notes](https://github.com/marsolab/runlang/blob/main/docs/design/closures.md). See the [self-hosting verification and migration history](/reference/self-hosting-plan/).

The native SDK checks compile every shipped package as a separate object
with `run build -c --no-dce` and an empty `PATH`. The optional C exporter
supports a subset. A separate [audit](https://github.com/marsolab/runlang/blob/main/docs/stdlib/GOAL.md)
compiles native imports and runs clients against the [public API](/stdlib/api/).
Object emission, client compilation and behavior have separate results.

Native TCP supports IPv4, IPv6 and hostnames. The [package guide](/stdlib/packages/)
describes the TLS 1.2 and 1.3 profiles, trust stores, HTTP/1.1 and HTTP/2
transports and gRPC streams. Network tests use local peers and generated
certificates. OS services and trust stores depend on the target.

Native tests check SHA-1, SHA-2, SHA-3, SHAKE, MD5, BLAKE2b, BLAKE3, PBKDF2, HKDF, scrypt and Argon2d/i/id against published vectors, AES with CBC, CFB, OFB, CTR and GCM against FIPS 197, SP 800-38A, the GCM specification and NIST CAVP vectors, ECDSA and ECDH over P-256 and P-384 and RSA against RFC, NIST CAVS and Wycheproof vectors, and X25519 (also through ECDH), Ed25519, Poly1305 and both ChaCha20-Poly1305 nonce sizes against RFC vectors. JWT supports HS256/384/512 with byte keys and EdDSA with Ed25519 keys, as well as RS256/384/512 and ES256/384/512 with the corresponding key types. The tests establish vector agreement. Constant-time machine code was inspected only for the NIST arithmetic and AES on macOS arm64; see `src/library/crypto/SECURITY.md` and the [self-hosting verification and migration history](/reference/self-hosting-plan/).

## Behavior at the limits

- [Maps](/tour/15-maps/) require `int`, `string` or `any` keys. Their values cannot be direct references (`&T` or `@T`), including through a named type.
- [Allocations](/tour/34-allocators/) use the default allocator. `run check` rejects explicit `allocator:` arguments and capacity arguments for fixed arrays.
- `run run` and the `run file.run` shorthand use a temporary executable. Passing `-o` keeps the named executable after it exits. The compiler checks for aliases of input and SDK files before writing outputs.
- Deeply nested syntax and long operator chains produce a source diagnostic. The parser limits recursive nesting to 128 levels and expression tree depth to 256. `run fmt` reports parse failures and leaves the failing file untouched.
- The native backend loads `cmp`, `math/bits`, `mime`, `regex` and `url` from the installed standard library sources. Regex matching uses byte offsets. Group nesting is limited to 64 levels.
- A channel send or a spawned task cannot copy interface values, including interfaces nested in a record. The compiler checks both user-defined and SDK interfaces. If an `any` value hides a receiver, the runtime checks it before transfer.
- In the `context` package, call `result.cancel()` on the returned `CancelResult`. Cancellation is a method that uses storage owned by the result. Parent cancellation propagates to children. An earlier parent deadline takes precedence over a later child deadline.
- `asm.flushCacheLine` uses `clflush` on supported x86 CPUs, `dc civac` on Arm64 Linux and Android, and the system routine on Arm64 Apple platforms. On Windows Arm64, `dc civac` faults in user mode. Run issues a full memory fence (`dmb ish`) there. It orders memory accesses but does not guarantee data cache eviction, writeback or persistence.
- The browser playground shares the compiler frontend. Its evaluator implements a subset of Run and checks the input before executing it.

## Compiler source

The [compiler package](https://github.com/marsolab/runlang/tree/main/src/compiler) lives alongside the runtime in `src/`. From the repository root, use `run check src/compiler` to check the whole package.

| Repository path | Responsibility |
| --- | --- |
| `src/compiler/main.run`, `src/compiler/command_*.run` | Public commands and argument handling |
| `src/compiler/lexer.run`, `src/compiler/parser*.run` | Tokens, syntax trees and parse errors |
| `src/compiler/driver_sources.run`, `src/compiler/target_c_packages.run` | Package discovery, imports and symbol visibility |
| `src/compiler/check*.run` | Semantic checks and source diagnostics |
| `src/compiler/dispatch.run`, `src/compiler/target_c_dispatch.run`, `src/compiler/ir_interfaces.run` | Interface compatibility, method tables, checked receivers and indirect calls |
| `src/compiler/literals.run`, `src/compiler/switch_patterns.run` | Literal validation, pattern binding and switch coverage |
| `src/compiler/ir*.run` | Typed intermediate representation for `run ir` |
| `src/compiler/target_c*.run` | C generation, including ownership, calls and task spawning |
| `src/compiler/native_*.run` | Lowering checked programs and public calling conventions |
| `src/compiler/raw_*.run` | Direct lowering of runtime source and target ABI operations |
| `src/compiler/machine_*.run`, `src/compiler/object_*.run` | Instruction encoding, debug data, objects, archives and native linking |
| `src/compiler/driver_native.run`, `src/compiler/native_driver.run` | Input validation and native build selection |
| `src/library/` | Standard library packages and the `packages.txt` manifest |
| `src/runtime/` | Scheduler, channels, memory management, target layouts and OS bindings |
| `bootstrap/run.c` | Self-contained initial compiler snapshot |
| `stage0/compiler/` | Historical Zig frontend |
| `stage0/reference/` | Zig comparison tools and C compilation driver |
| `stage0/runtime/` | SDK headers, generated translations and bootstrap assembly |
| `tests/runtime/` | C tests for the public runtime interface |

## Diagnostics

`run check --no-color FILE` prints the source location, the offending line and a caret. Type errors can include conversion notes. Unknown symbols can include suggestions. For example, a reference to a moved slice produces this diagnostic.

```text
error: use of moved value 's'
 --> input.run:7:13
  |
7 |     var u = s
  |             ^ use of moved value 's'
  |
error: aborting due to 1 previous error
```

## Getting Involved

This is a great time to contribute — the language design is taking shape, and there are significant pieces to build. Check the [GitHub Issues](https://github.com/marsolab/runlang/issues) for open tasks.
