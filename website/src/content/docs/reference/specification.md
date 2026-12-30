---
title: "Language Specification"
sidebar:
  order: 0
---

## Philosophy

- **Go's simplicity** meets **systems-level control**
- Target audience: Go developers who want more control over memory and performance
- Core differentiator: **simplicity**
- Lower-level than high-level: suitable for OS/kernels and very fast web applications

## Memory Model

Run uses **generational references** (inspired by Vale) for memory safety without a
borrow checker or garbage collector.

- Every allocation carries a **generation number**
- Non-owning references store a **remembered generation**
- On dereference, a runtime generation check verifies the object is still alive
- Owning references auto-free when they go out of scope (deterministic destruction)
- Collections use the default global allocator.
- No borrow checker, no GC, no reference counting

### Pointer Types

- `&T` — read/write pointer (default, Go-like semantics)
- `@T` — read-only pointer (compiler-enforced immutability on pointee)

### Allocation Expressions

Use `alloc` to create a slice, map, channel or fixed array.

```go
s := alloc([]int, 64)
m := alloc(map[string]string, 32)
c := alloc(chan[int])
```

The allocation type determines the result and the meaning of the optional integer argument.

- A slice (`[]T`) starts empty. Its initial capacity defaults to zero.
- A map (`map[K]V`) accepts a capacity hint. With no hint, the runtime chooses the default bucket count.
- A channel (`chan T` or `chan[T]`) is unbuffered unless you specify a positive buffer size.
- A fixed array (`[N]T`) returns a reference to a zero-initialized array. Its length is part of the type, so a capacity argument is invalid.

Map keys must be `int`, `string` or `any`. Map values cannot be direct
`&T` or `@T` references, including through named types. The checker enforces
these rules in declarations, nested types and calls to `alloc`.

The syntax `allocator: expr` is reserved for [custom allocators](/tour/34-allocators/).
Both `run check` and `run build` reject it with or without a capacity argument.

## Variables

```
var a int           // mutable, zero-initialized
var a int = 32      // mutable, explicit type with initialization
a := 32             // mutable, short declaration with type inference
let a int = 32      // immutable, explicit type
let a = compute()   // immutable, type inference
```

- `var` — mutable binding, can be reassigned
- `let` — immutable binding, must be initialized, cannot be reassigned (compiler-enforced)
- `:=` — short declaration (mutable, equivalent to `var` with type inference)

## Functions

```
pub fun add(a int, b int) int {
    return a + b
}

fun private_helper(x int) int {
    return x * 2
}
```

- Zig-style signature: return type after parameters, no arrow
- `pub` keyword for public visibility, private by default
- Full closures supported: `fun(x int) int { return x + 1 }`

### Methods (Go-style Receivers)

Methods are functions with a **receiver** parameter, declared outside the struct:

```
fun (name ReceiverType) method_name(params) return_type { body }
```

The receiver appears in parentheses between `fun` and the method name — identical to Go's
method declaration syntax. Methods are not defined inside the struct body; the struct
contains only data.

```
pub type Point struct {
    x f64
    y f64
}

// Read-only receiver — cannot modify p
fun (p @Point) length() f64 {
    return math.sqrt(p.x * p.x + p.y * p.y)
}

// Read/write receiver — can modify p
fun (p &Point) translate(dx f64, dy f64) {
    p.x = p.x + dx
    p.y = p.y + dy
}
```

**Receiver types:**

- `&T` — read/write pointer receiver. The method can read and modify the struct.
- `@T` — read-only pointer receiver. Compiler-enforced immutability on the receiver.
- `T` — value receiver. The method receives a copy of the struct. Useful for small types where copying is cheaper than pointer indirection.

Methods can be made public with `pub`:

```
pub fun (p @Point) distance(other @Point) f64 {
    dx := p.x - other.x
    dy := p.y - other.y
    return math.sqrt(dx * dx + dy * dy)
}
```

The colon between receiver name and type is optional: `(p &Point)` and `(p: &Point)` are
both valid.

### Multiple Return Values

Functions can return multiple values using anonymous structs (Zig-style):

```
fun divmod(a int, b int) struct { quotient int, remainder int } {
    return .{ quotient: a / b, remainder: a % b }
}

// Caller accesses fields on the result:
result := divmod(10, 3)
result.quotient   // 3
result.remainder  // 1
```

- Anonymous struct types can be used anywhere a type is expected
- Anonymous struct literals use `.{ field: value }` syntax
- Fields can be separated by commas or newlines
- Works with error unions: `fun parse(s string) !struct { value int, rest string }`
- Works with pointers: `fun make() &struct { x int, y int }`

## Error Handling

Zig-style error unions. A function that can fail returns `!T`:

```
fun readFile(path string) !string {
    // returns string on success, error on failure
}

// Caller handles with try:
content := try readFile("config.txt")

// Or with switch:
switch readFile("config.txt") {
    .ok(content) :: use(content),
    .err(e) :: log(e),
}
```

A function that returns nothing but can fail uses bare `!`:

```
fun save(path string) ! {
    try writeFile(path, data)
}

// Caller:
try save("output.txt")
```

- Error sets are **inferred by the compiler**
- No generics needed — `!T` is a built-in language construct
- Bare `!` is equivalent to an error union with a void success type

In a native application, use `errors.new("message")` where the compiler
expects an error union, such as a return from a function returning `!int`.
It can also supply the payload in `.err(errors.new("message"))`.

A failable function can construct the result explicitly with `.ok(value)` or
`.err(message)`. A sum whose variants carry no payload can serve as an error
set. For example, returning `ParseIssue.empty` from a function returning
`!int` exposes the message `"ParseIssue.empty"` in the caller's `.err` arm.
Returning the same value from a function returning `!ParseIssue` succeeds.
Constructors declared on the success type take precedence over implicit
result constructors.

### Error Context

When propagating errors with `try`, you can attach context using `::`:

```
content := try readFile(path) :: "loading config"
```

If the expression returns an error, the context string is attached to the error
before it propagates. This builds a chain of context as errors bubble up through
the call stack, making it easy to trace the origin of failures.

Plain `try` (without context) still propagates errors unchanged.

## Type System

### Primitive Types

- **Integers**: `int`, `uint`, `i8`, `i16`, `i32`, `i64`, `u32`, `u64`, `byte`
- **Floats**: `f32`, `f64`
- **Boolean**: `bool`
- **String**: `string` — UTF-8 byte slice

### Character literals

A single-quoted character literal has type `int` and evaluates to the Unicode
scalar value it contains. For example, `'a'` is 97 and `'é'` is 233.
A literal accepts one UTF-8 scalar or one of the escapes `\n`, `\r`, `\t`,
`\0`, `\\`, `\'`, and `\"`. A physical line break ends an unterminated literal.
String indexing yields a byte, so `s[i] == 'a'` compares an ASCII byte directly.

### Strings

- `for ch in s { }` decodes UTF-8 and yields each Unicode code point as an `int`. An embedded NUL yields 0.
- `for i, ch in s { }` also binds the starting byte offset of each code point. An invalid UTF-8 sequence yields U+FFFD and advances one byte.
- `for b in s.bytes { }` yields raw `byte` values. In the indexed form, `for i, b in s.bytes { }`, `b` equals `s[i]`.
- String length, indexing, and range bounds use bytes.

### Structs

```
pub type Point struct {
    x f64
    y f64
}
```

- Type declarations start with the `type` keyword, `pub` modifier for exported types
- Structs contain only data — no methods inside the body
- Methods are declared outside with a Go-style receiver (see **Methods** under Functions)

### Interfaces (Explicit)

```go
pub type Stringer interface {
    describe() string
}

pub type Point struct {
    implements(Stringer)

    x f64
    y f64
}

fun (p @Point) describe() string {
    return fmt.sprintf("(%f, %f)", p.x, p.y)
}

fun describePoint(value Stringer) string {
    return value.describe()
}
```

A struct or named scalar declares its contracts with `implements`. Every required method must have the declared parameter types, variadic marker and result type. Implementations may accept a value, a mutable reference (`&T`) or a read-only reference (`@T`). The receiver is omitted from the interface signature.

A value passed as an interface has its own receiver storage. A reference preserves the original address, generation and access mode. A read-only reference cannot satisfy a contract that needs a mutable receiver. A call evaluates the receiver once, evaluates the arguments, validates the receiver and invokes the matching method on its concrete type. Calling a method on an uninitialized interface or an expired reference traps.

An interface value can be used where a subset of its method signatures is required. Methods are matched by name and signature, independent of declaration order. Converting a value of type `any` to `I?` yields null if the stored value cannot provide the requested contract. The non-optional assertion requires a matching implementation.

### Sum Types / Tagged Unions

```
type State = .loading | .ready(Data) | .error(string)

switch state {
    .loading :: show_spinner(),
    .ready(data) :: render(data),
    .error(msg) :: show_error(msg),
}
```

- First-class pattern matching via `switch`

### Nullable Types

```
var x int? = null
var y int? = 42

switch x {
    .some(val) :: use(val),
    .null :: handle_missing(),
}
```

- Compile-time null safety (Kotlin-style)
- `Type?` denotes a nullable type
- Must handle null explicitly before use

Assigning an `any` value to a nullable scalar or string checks the dynamic
type and numeric width. A mismatch yields `null`. Assigning to a required
scalar or string checks the same tag and stops the program on a mismatch.
Converting a nullable scalar or string back to `any` preserves its value
or its absence.

```run
fun asInt(value any) int? { return value }
// asInt(42) holds 42. Both asInt("42") and asInt(null) return null.
```

### Newtype

```
type UserID = int    // distinct type, not an alias
type Email = string
```

- Creates a new type that is **not interchangeable** with the underlying type

## Control Flow

### For (unified loop)

```
for { }                          // infinite loop
for condition { }                // while loop
for i in 0..10 { }              // range iteration
for item in slice { }           // element
for i, item in slice { }        // zero-based index and element
for key in table { }            // map key
for key, value in table { }     // map key and value
```

- `break` and `continue` supported

### Switch (pattern matching)

```
switch value {
    1 :: do_one(),
    2, 3 :: do_two_or_three(),
    .variant(x) :: use(x),
    _ :: default(),
}
```

- No fallthrough
- Exhaustive matching on sum types

### Defer

```
fun process() ! {
    file := try os.open("data.txt")
    defer file.close()

    // file.close() runs when function exits
}
```

- Go-style defer for cleanup

## Concurrency

### Green Threads

```
run my_function()
run fun() { do_work() }
```

- `run` spawns a green thread (goroutine-style)
- Lightweight, multiplexed onto OS threads by runtime

### Channels

```
var ch chan int
ch := alloc(chan[int])      // unbuffered
ch := alloc(chan[int], 100) // buffered

ch <- 42                    // send
val := <-ch                 // receive
```

### The `unsafe` Package

The `unsafe` package is a standard library package providing low-level operations
that bypass Run's safety guarantees. Like Go's `import "unsafe"`, its presence in
a file's imports is the signal that dangerous operations are in use.

```
use "unsafe"

var alignment int = unsafe.alignof(v4f32)  // 16 bytes
```

Native applications can call `unsafe.alignof(T)` for SIMD types. For
supported pointer operations, see [Raw memory operations](/stdlib/packages/#raw-memory-operations).
The following general pointer and layout operations are proposed.

- `unsafe.Pointer` — raw pointer type, convertible to/from any `&T` or `@T`
- `unsafe.ptr(p)` — convert a typed pointer to `unsafe.Pointer`
- `unsafe.cast(&T, p)` — convert `unsafe.Pointer` back to a typed pointer
- `unsafe.sizeof(T)` — size of type `T` in bytes
- `unsafe.alignof(T)` — alignment for additional types
- `unsafe.offsetof(T, field)` — byte offset of a field within a struct
- `unsafe.slice(p, len)` — create a slice from a raw pointer and length

No special keyword or block syntax — `use "unsafe"` is a regular use statement and
`grep "unsafe"` finds every file that uses low-level operations.

## Assembly Language

Run provides a universal, portable assembly language for very low-level optimizations — similar
to Go's Plan9 assembly. This gives developers an escape hatch below `unsafe` for performance-critical
code paths without sacrificing portability.

### Inline Assembly

Inline assembly blocks can appear inside any function using the `asm` keyword:

```go
fun fast_add(a u64, b u64) u64 {
    return asm(a -> r0, b -> r1) u64 {
        add r0, r0, r1
    }
}
```

- `asm(inputs) return_type { instructions }` — inline assembly expression
- **Inputs**: `expr -> register` binds a Run expression to an abstract register using the `->` (arrow right) operator
- **Return type**: the type of the value produced (read from `r0` by convention); optional for void assembly
- **Clobber list**: `asm(inputs; clobber: r2, r3, memory) { ... }` declares side effects — the `;` separates inputs from the clobber clause
- **No-input form**: `asm() { instructions }` for assembly with no inputs or outputs
- **Platform conditionals**: Inside the assembly body, `#platform_name { ... }` selects instructions for a specific target (e.g., `#x86_64`, `#arm64`). The `#` token introduces the platform selector

### Abstract Register Model

Run assembly uses **abstract register names** that map to platform registers at compile time:

| Abstract   | x86-64 (System V)        | ARM64 (AAPCS)       |
| ---------- | ------------------------ | ------------------- |
| `r0`–`r15` | `rax`, `rbx`, `rcx`, ... | `x0`–`x15`          |
| `f0`–`f15` | `xmm0`–`xmm15`           | `v0`–`v15` (scalar) |
| `sp`       | `rsp`                    | `sp`                |
| `fp`       | `rbp`                    | `x29`               |

This allows writing assembly that is structurally portable while still mapping to
efficient native instructions. For platform-specific instructions, use conditional
sections:

```go
asm(data -> r0) {
    #x86_64 {
        popcnt r0, r0
    }
    #arm64 {
        cnt v0.8b, v0.8b
        addv b0, v0.8b
        fmov r0, s0
    }
}
```

### External Assembly Files

For larger assembly routines, use external `.rasm` files with platform suffixes:

- `fast_math.rasm` — portable assembly (abstract registers only)
- `fast_math_amd64.rasm` — x86-64 specific
- `fast_math_arm64.rasm` — ARM64 specific

The build system selects the correct file based on the target architecture. If a
platform-specific file exists, it takes priority over the portable version.

```
// fast_math_amd64.rasm
pub fun simd_dot_product(a @[]f32, b @[]f32, len int) f32 {
    // x86-64 native assembly using real register names
    vxorps ymm0, ymm0, ymm0
    // ...
}
```

External assembly functions are callable from Run code like any other function.

### Implementation

The native assembler encodes supported inline instructions and external
`.rasm` functions on x86-64 and AArch64. It checks operands and clobbers.
Unsupported instructions produce a diagnostic. The runtime emits the
register transitions for context switches directly. Explicit C exports
use the target's inline assembly syntax.

## SIMD Types and Operations

Run provides first-class SIMD vector and mask types as native primitives. The
`simd.*` namespace is compiler-recognized in this release, so these operations
do not rely on generic library overloading.

### Scalar and Vector Types

Lane access for integer vectors uses the scalar primitives `i8`, `i16`, and
`i32`.

128-bit vectors:

- `v4f32` — 4 × `f32` (SSE / NEON)
- `v2f64` — 2 × `f64`
- `v4i32` — 4 × `i32`
- `v8i16` — 8 × `i16`
- `v16i8` — 16 × `i8`

256-bit vectors (x86-64 AVX):

- `v8f32` — 8 × `f32`
- `v4f64` — 4 × `f64`
- `v8i32` — 8 × `i32`
- `v16i16` — 16 × `i16`
- `v32i8` — 32 × `i8`

Mask types:

- `v2bool`
- `v4bool`
- `v8bool`
- `v16bool`
- `v32bool`

### Operations

SIMD vectors support literal syntax, element-wise arithmetic, comparisons, and
lane access:

```go
a := v4f32{ 1.0, 2.0, 3.0, 4.0 }
b := v4f32{ 5.0, 6.0, 7.0, 8.0 }

c := a + b              // element-wise add: { 6.0, 8.0, 10.0, 12.0 }
d := a * b              // element-wise mul: { 5.0, 12.0, 21.0, 32.0 }
mask := c > a           // comparison result: v4bool

x := a[0]                     // read lane
a[2] = 9.0                    // write lane on a mutable local/parameter
```

The operands of `+`, `-`, `*`, `/` and comparisons must have the same numeric
vector type. Arithmetic preserves that type. Comparisons produce the mask
type with the same lane count. Masks can select lanes with `simd.select`.
Arithmetic and comparisons on masks, and `%` on any vector, are invalid.
Lane indexing returns the corresponding scalar element type.

### Builtins

The compiler recognizes these `simd.*` builtins:

- `simd.broadcast(T, x)` — fill every lane of vector type `T` with scalar `x`
- `simd.hadd(v)` — horizontal sum of a numeric vector, returning the scalar lane type
- `simd.dot(a, b)` — dot product of matching numeric vectors, returning the scalar lane type
- `simd.shuffle(v, idx0, ..., idxN)` — lane permutation; indices must be integer literals, and the call must provide exactly one index per lane
- `simd.min(a, b)`, `simd.max(a, b)`, `simd.clamp(v, lo, hi)` — element-wise operations on matching numeric vectors
- `simd.abs(v)`, `simd.sqrt(v)`, `simd.floor(v)`, `simd.ceil(v)`, `simd.round(v)` — element-wise operations on `f32` or `f64` vectors, preserving the vector type
- `simd.fma(a, b, c)` — multiply and add lanes of three matching floating-point vectors, preserving the vector type
- `simd.i32ToF32(v)`, `simd.f32ToI32(v)` — convert between `i32` and `f32` vectors in the named direction, preserving the lane count
- `simd.select(mask, a, b)` — choose lanes from `a` or `b` using the matching mask type
- `simd.load(ptr)` — aligned load from a pointer-to-vector
- `simd.loadUnaligned(ptr)` — unaligned load from a pointer-to-vector
- `simd.store(ptr, v)` — aligned store through a mutable pointer-to-vector
- `simd.map2(dst, a, b, kernel)` — apply a [portable slice kernel](#portable-slice-kernels) and return the count written
- `simd.preferredWidth()` — preferred width for portable slice kernels in bits, or zero for scalar execution
- `simd.loadPartial(T, src)` — load up to one numeric vector of type `T` from a slice and zero-fill missing lanes
- `simd.storePartial(dst, v)` — write the lanes that fit in the destination slice and return the number written as an `int`
- `simd.width()` — available fast-path width in bits, or `0` if unavailable

### Memory and Alignment

`simd.load`, `simd.loadUnaligned`, and `simd.store` operate on pointers to the
vector type itself, not pointers to slices or arrays:

```go
var data = v4f32{ 1.0, 2.0, 3.0, 4.0 }
let ptr = &data

let loaded = simd.load(ptr)
simd.store(ptr, loaded)
```

Use partial transfers for a slice whose length may be smaller than a
vector. The slice element type must match the numeric lane type exactly.
Each call starts at index zero and accesses at most one vector. An empty
input produces an all-zero vector. An empty destination receives no writes.
Stores require a writable slice. The usual slice lifetime checks apply.

```go
src := []f32{1, 2, 3}
dst := []f32{0, 0, 0}
x := simd.loadPartial(v4f32, src) // {1, 2, 3, 0}
n := simd.storePartial(dst, x + x) // n is 3, dst contains {2, 4, 6}
```

SIMD types are automatically aligned to their natural boundary:

- 128-bit types: 16-byte aligned
- 256-bit types: 32-byte aligned

The allocator respects SIMD alignment for heap allocations, stack locals are
emitted with matching alignment, and `unsafe.alignof(T)` reports the correct
SIMD alignment for these types.

### Platform Mapping

With the current SDK, the compiler uses NEON on ARM64 and SSE2 on
x86-64. For WebAssembly, `run build --target wasm32-wasi --wasm-simd`
requires an engine with SIMD128. The default WASI build uses scalar
instructions. The following mapping applies to all ten numeric types.

| Operation | NEON, SSE2 and SIMD128 |
| --- | --- |
| `+`, `-`, `*`, six comparisons, numeric `simd.select` | Packed |
| `/` on floating-point vectors | Packed |
| `/` on integer vectors | Scalar with a divisor check |
| Other builtins, including partial transfers and reductions | Scalar |

The compiler splits 256-bit values into two 128-bit parts. Each operand
is evaluated once. Integer arithmetic wraps at the lane width. A floating
point comparison involving NaN is false except for `!=`. A stored mask
uses boolean lanes and can select between vectors of any numeric type
with the matching lane count.

Use `run build --scalar-simd` to force scalar lowering. This option leaves
the native runtime capability reported by `simd.width()` unchanged. WASI
reports `128` with `--wasm-simd` and `0` otherwise. The two flags are
mutually exclusive.

The C export uses SSE or AVX intrinsics on x86-64 and NEON intrinsics
on ARM64, with scalar helpers where needed.

SIMD types do **not** require the `unsafe` package — they are safe, first-class types.
For operations not covered by the built-in functions, use inline assembly (see Assembly Language).

### Portable Slice Kernels

`simd.map2(dst, a, b, kernel)` applies a binary expression to matching
elements of two slices and returns the number written as an `int`. It
stops at the shortest of the three slices. An empty slice gives zero.
Any remaining elements of `dst` keep their values.

```go
fun transform(x f32, y f32) f32 { return (x + y) * y }

fun apply(values []f32, weights []f32) int {
    return simd.map2(values, values, weights, transform)
}
```

All three slices must have the same element type, one of `f32`, `f64`,
`i8`, `i16` or `i32`. The destination must be writable. The arguments
are evaluated once in source order. Overlapping slices behave as if the
loop read both inputs and wrote the result at each index in increasing
order. In-place updates are allowed.

The compiler uses the named function as a template. Define it in the
same package with two parameters and a result of the element type.
Its body must be a single return expression using only the parameters,
parentheses, `+`, `-`, `*` and floating-point `/`. The compiler rejects
constants, calls, captures and expressions requiring more than four
simultaneous registers in left-to-right evaluation. Each operation
wraps or rounds at the element width, including intermediate `f32`
results. Scalar execution follows the same rules.

`simd.preferredWidth()` returns the preferred width in bits for these
kernels. The compiler selects the loop before processing the slice.
Short tails and overlaps that require sequential execution can still
use the scalar path.

| Target or mode | Preferred width |
| --- | --- |
| ARM64 with NEON | 128 |
| x86-64 with runtime AVX2 and OS support for YMM registers | 256 |
| Other x86-64 with SSE2 | 128 |
| WASI with `--wasm-simd` | 128 |
| Default WASI, C export, `--scalar-simd` or an SDK without portable kernels | 0 |

`run build --simd-width=128` omits the wider loop. The default ceiling
of `--simd-width=256` allows AVX2 where supported. A ceiling cannot be
combined with `--scalar-simd`. These ceilings leave fixed-width vector
types, their ABI and `simd.width()` unchanged.

### Standard Library: `simd` Package

The `simd` namespace exposes the compiler-recognized builtins listed above. The
older per-type helper names such as `sum_f32` and `blend_f32` are not part of
this API.

## NUMA Awareness

Import `numa` for topology queries, task placement and region allocation.

```go
package main

use "fmt"
use "numa"

pub fun main() {
    fmt.println(numa.nodeCount(), numa.currentNode())
    fmt.println(numa.cpuCount(0), numa.distance(0, 0))
}
```

The Linux runtime reads node information from `/sys/devices/system/node`.
If it cannot discover a topology, or the platform uses a single memory
domain, it reports one node with local distance 10. This is also the current
behavior on Apple platforms, Windows and WASI.

`numa.bindGreenThread(node)` records a scheduling preference.
`numa.preferredNode()` returns the preference or −1.
`numa.bindThread(node)` applies CPU affinity to the calling OS thread on
Linux. The `numa.setMemoryPolicy(policy, node)` API uses Linux memory
policies where available. These calls do not guarantee physical placement
on platforms with a single logical node.

`numa.localAlloc(size)`, `numa.nodeAlloc(node, size)` and
`numa.interleaveAlloc(size)` return an optional byte reference. The last
operation rotates among nodes across allocations. A rejected Linux
`mbind` request leaves the allocated region usable. To release the region
early, call `numa.free(ptr, size)` with its original size. This invalidates
all aliases. The runtime checks the allocation kind, generation and size
before unmapping the region.

## Visibility and Modules

- **`pub`** keyword marks items as public; everything is **private by default**
- File = module, directory = package (Go-style)
- No semicolons; statements are newline-terminated

```
// math/vector.run
pub type Vec3 struct { x f64, y f64, z f64 }

// main.run
use "math"
v := math.Vec3{ x: 1.0, y: 2.0, z: 3.0 }
```

For an application (`package main`), `run check` verifies that direct calls
to SDK functions and methods have native implementations. This includes
calls in locally imported packages. A standalone library can type-check
against SDK declarations alone.

## No Generics

Deliberate choice for simplicity. Built-in types (slices, channels, maps) have
language-level support without requiring user-facing generics.

## Compilation

The Run compiler builds `.run` source files with its own machine-code
generator and linker. Its only initial build input outside the source
packages and target ABI data is the C seed. See [Compiler Status](/reference/compiler-status/)
for the target matrix and supported features.

## Testing

`run test` executes named test blocks and functions named `test_*` in a
native binary per package. See [Testing](/tour/35-testing/) for table
cases, benchmarks, fuzz inputs and command-line options.

## Standard Library

See the [package guide](/stdlib/packages/) for behavior and the [function and method reference](/stdlib/api/) for public declarations.

- `io` — readers, writers, buffered I/O
- `os` — file system, processes, environment
- `net` — TCP/UDP sockets, DNS
- `http` — HTTP server and client
- `json` — JSON encoding/decoding
- `crypto` — hashing, encryption, TLS
- `fmt` — string formatting
- `strings` — string manipulation
- `bytes` — byte slice utilities
- `math` — math functions
- `sync` — mutexes, atomics, wait groups
- `unsafe` — raw pointers, type layout, pointer arithmetic
- `testing` — test context and assertion operators
- `time` — time, duration, timers
- `log` — structured logging
