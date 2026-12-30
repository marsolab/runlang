# Run Language Specification v0.1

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
- Collections use the default global allocator. The syntax for custom allocators is reserved.
- No borrow checker, no GC, no reference counting

### Pointer Types

- `&T` — read/write pointer (default, Go-like semantics)
- `@T` — read-only pointer (compiler-enforced immutability on pointee)

### Allocation Expressions

Run provides a built-in `alloc` expression for collection and channel allocation:

```run
s := alloc([]int, 64)
m := alloc(map[string]string, 32)
c := alloc(chan[int])
```

Valid allocation targets are
- slices (`[]T`)
- maps (`map[K]V`)
- channels (`chan T` or `chan[T]`)
- fixed arrays (`[N]T`), which return a reference to a zero-initialized array

Map keys must be `int`, `string` or `any`. A map cannot store a direct
`&T` or `@T` reference as its value, including through a named type.
The checker enforces these rules in declarations and nested types as well
as in calls to `alloc`.

`alloc` arguments:
- `alloc(type)` — use type defaults
- `alloc(type, capacity)` — set initial capacity or buffer size with an integer.
  A fixed array already declares its length and takes no capacity argument.

Default behavior when capacity is omitted:
- slice: empty slice with capacity 0 (grows on append)
- map: map with runtime default buckets
- channel: unbuffered channel

The parser recognizes `allocator: expr` with or without a capacity argument.
`run check` and `run build` reject explicit allocators until the runtime
supports them. Omit the named argument to use the default allocator.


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

Module-level `let` and `var` bindings are shared by functions in their package. Initialization runs once before `main`, with imported packages initialized first. Within each package, the first declaration in source order whose dependencies are ready is initialized next. References through called functions and methods count as dependencies. An initialization cycle is a compile error.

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

A final parameter declared `values ...T` binds a slice of type `[]T` in the function body. A call can supply zero or more elements of type `T`. It can also forward a single matching slice in that position. For example, `path.join("src", "main.run")` and `path.join([]string{"src", "main.run"})` supply the same two elements.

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

In a native application, use `errors.new("message")` where an error union
is expected or as the payload of `.err(...)`. The compiler lowers it to the
message carried by the error result. It cannot construct a standalone
`errors.Error` value with this call.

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

### Range indexing

`source[start..end]` selects a half-open range. Omitted bounds default to zero
and the source length. The base and explicit bounds are evaluated once, left to
right. Both bounds must be integers and satisfy `0 <= start <= end <= len(source)`.
An invalid range traps, and equal bounds produce an empty view.

String ranges return strings and count bytes, so a lexer can use byte offsets
directly. String bytes are read-only. A slice range returns a borrowed `[]T`
over the same elements. Element writes are visible through the owner and other
views. Growing or destroying the backing allocation invalidates its views and
element references. A borrowed view cannot append. An owning local rebound to
a range of its own allocation retains ownership and can grow again.

A slice range taken through a read-only reference retains read-only element
access across assignment, calls, returns, and nested ranges. The range header is a value.
Assignment to a range or taking its address is invalid.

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

### Newtype

```
type UserID = int    // distinct type, not an alias
type Email = string
```

- Creates a new type that is **not interchangeable** with the underlying type

Newtypes can implement interfaces using a block syntax that mirrors structs:

```
type Email string {
    implements(
        Stringer,
    )
}

fun (e @Email) describe() string {
    return string(e)
}
```

- The `implements(...)` block inside braces declares which interfaces the newtype satisfies
- Methods are declared outside with a Go-style receiver, same as structs
- Simple newtypes without interfaces need no block: `type UserID int`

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

var p unsafe.Pointer = unsafe.ptr(&x)     // raw pointer
var n int = unsafe.sizeof(MyStruct)       // type size in bytes
var off int = unsafe.offsetof(MyStruct, "field")  // field byte offset
```

- `unsafe.Pointer` — raw pointer type, convertible to/from any `&T` or `@T`
- `unsafe.ptr(p)` — convert a typed pointer to `unsafe.Pointer`
- `unsafe.cast(&T, p)` — convert `unsafe.Pointer` back to a typed pointer
- `unsafe.sizeof(T)` — size of type `T` in bytes
- `unsafe.alignof(T)` — target alignment of a scalar, reference, SIMD vector, mask or record
- `unsafe.offsetof(T, field)` — byte offset of a field within a struct
- `unsafe.slice(p, len)` — create a slice from a raw pointer and length

The current native implementation exposes byte slices and mutable scalar
storage, including individual scalar fields. Managed aggregate references
cannot be reinterpreted as contiguous ABI records. Use `cast(@T, p)` for a
read-only scalar view. The original forms `cast(p)` (boxed byte reference or
null) and `slice(p, len, cap)` (borrowed byte view) remain available.
Layout operations take type expressions and use the target ABI. The field
argument to `offsetof` must be a string literal.

No special keyword or block syntax — `use "unsafe"` is a regular use statement and
`grep "unsafe"` finds every file that uses low-level operations.

## Assembly Language

Run provides a universal, portable assembly language for very low-level optimizations — similar
to Go's Plan9 assembly. This gives developers an escape hatch below `unsafe` for performance-critical
code paths without sacrificing portability.

### Inline Assembly

Inline assembly blocks can appear inside any function using the `asm` keyword:

```run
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

| Abstract | x86-64 (System V) | ARM64 (AAPCS) |
|----------|-------------------|---------------|
| `r0`–`r15` | `rax`, `rbx`, `rcx`, ... | `x0`–`x15` |
| `f0`–`f15` | `xmm0`–`xmm15` | `v0`–`v15` (scalar) |
| `sp` | `rsp` | `sp` |
| `fp` | `rbp` | `x29` |

This allows writing assembly that is structurally portable while still mapping to
efficient native instructions. For platform-specific instructions, use conditional
sections:

```run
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

```run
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

```run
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

```run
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

```run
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

```run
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

When checking an application (`package main`), `run check` checks direct
SDK function and method calls in the application and its local imports
against the native implementations. Standalone libraries can be checked
against SDK declarations alone. See the [type-checking tests](docs/design/type-checking.md).

### Embedding files

Place `#embed` immediately above a package-level `var` with an explicit
type and no initializer. The directive takes quoted, slash-separated
patterns relative to the declaring source file.

```run
use "embed"

#embed "assets/index.html"
var index string

#embed "templates" "assets/*.css"
var content embed.Dir
```

For `string`, `[]byte` and `embed.File`, one pattern must match one
regular file. An `embed.Dir` can select several disjoint sets of files.
Each pattern component uses `path.match`. Matching a directory selects
its descendants, skipping names starting with `.` or `_` during recursive
descent unless the pattern starts with `all:`. An explicit pattern
component such as `*` can match such names directly.

Empty components, `.`, `..`, absolute paths, unmatched patterns, duplicate
files, selected symlinks and other non-regular inputs are compile errors.
The combined file payload limit per compilation is 256 MiB. Embedded bytes
are read-only, including byte views returned from `embed.File`. Copy them
into a new allocation before modifying them. Virtual projects resolve
patterns using only the files supplied to the project.

## No Generics

Deliberate choice for simplicity. Built-in types (slices, channels, maps) have
language-level support without requiring user-facing generics.

## Compilation

- The compiler, native generators, linker and runtime are written in Run.
- A host C compiler builds [the initial compiler](bootstrap/README.md) from
  `bootstrap/run.c`. Later generations rebuild the compiler and runtime
  from Run sources and target ABI declarations.
- File extension: `.run`
- Newlines are statement separators (no semicolons)
- Rust-style diagnostics with source context, caret annotations, and contextual help
- Ordering comparisons (`<`, `>`, `<=`, `>=`) require numeric operands
- Equality comparisons (`==`, `!=`) work on any compatible type pair

## Testing

`run test [path]` builds a native test executable per package. It runs
named blocks and functions named `test_*` with zero parameters or one
`&testing.T` parameter. `--filter` matches a substring of the case name.
`--verbose` includes passing tests and their logs. A failing test, syntax
error, compilation error, crash or timeout gives a nonzero exit status.

### Test Blocks

```
use "testing"

test "addition works" (t) {
    t.expect(add(2, 3), t.eq(5))
    t.expect(add(-1, 1), t.eq(0))
}
```

- `test` blocks are top-level declarations
- String description is human-readable (not an identifier)
- `(t)` receives the test context `&T` explicitly (like Go)
- `t.expect(got, operator)` records a failure and continues
- Failed `t.assert*`, `t.fatal`, `t.failNow` and `t.skip` end the current body
- Operators (`t.eq`, `t.gt`, `t.contains`, etc.) are methods on `T`
- Tests are stripped from production builds

### Table-Driven Tests

```
for test "parseInt" in [
    "simple"   :: { input: "42",  want: 42 },
    "negative" :: { input: "-7",  want: -7 },
    "zero"     :: { input: "0",   want: 0  },
] (t) {
    result := try parseInt(row.input)
    t.expect(result, t.eq(row.want))
}
```

- `for test` / `for bench` introduces a table-driven variant
- Each case is `"name" :: { fields }` — reuses `::` from `switch`
- Row fields accessed via `row` binding, or destructured with `as { fields }`

### Fuzzing

```
test "json roundtrip" fuzz(data []byte) (t) {
    switch parseJson(data) {
        .ok(parsed) :: { t.expect(try parseJson(toJson(parsed)), t.eq(parsed)) },
        .err(_) :: { return },
    }
}
```

- `fuzz(params)` declares fuzz inputs (`[]byte`, `string`, `int`, `f64`, `bool`)
- Optional `seed [...]` provides a seed corpus
- Return early to skip inputs that do not meet preconditions
- `--fuzz regex` enables mutation. A normal run replays seeds and saved inputs

### Benchmarks

```
bench "sort 1000" (b) {
    data := generateRandomSlice(1000)
    b.resetTimer()
    for i in 0..b.n {
        sort(data)
    }
}
```

- `bench` blocks receive `(b)` — the benchmark context `&B`, explicitly
- `b.n` is the iteration count set by the framework
- Table-driven benchmarks via `for bench "name" in ["case" :: {}, ...]`

### Lifecycle Hooks

```
test beforeAll { }    // once before all tests in file
test afterAll { }     // once after all tests in file
test beforeEach { }   // before each test
test afterEach { }    // after each test
```

## Standard Library (Go-level comprehensive)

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
- `testing` — test framework
- `time` — time, duration, timers
- `log` — structured logging
