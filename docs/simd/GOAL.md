# Native SIMD in the Run compiler

Make existing Run vector expressions execute faster than equivalent scalar
code on ARM64 and x86-64. The installed compiler must diagnose invalid SIMD
expressions during `run check`, emit packed instructions where supported,
and preserve the same observable behavior on the scalar fallback.

This extends [M8](https://github.com/marsolab/runlang/milestone/8) to the
self-hosted compiler. Preserve the [fixed-width vector and mask API](../../SPEC.md#simd-types-and-operations).

## Baseline

At `0e86a06`, the [native backend](../../src/compiler/native_simd_ops.run)
evaluated vector arithmetic one lane at a time. For `v4f32` addition and
multiplication, ARM64 emitted scalar `fadd` and `fmul`. Cross-compiling for
x86-64 produced `addss` and `mulss`.

Across 15 vector and mask types and 24 operations, `run check` and
`run build -c` both accepted 178 programs and both rejected 81. The checker
accepted 101 programs that failed to build. These comprised 55 operations on
masks, 36 calls to floating-point functions on integers and 10 uses of `%`
on numeric vectors.

To reproduce the matrix, declare `var v T` for each of the ten numeric
types and five masks. Compile one expression per program, using `v` for
every operand.

| Expression | Operations |
| --- | --- |
| Binary operator | `+`, `-`, `*`, `/`, `%`, `==`, `!=`, `<`, `>`, `<=`, `>=` |
| `simd.*(v)` | `sqrt`, `abs`, `floor`, `ceil`, `round`, `hadd`, `i32ToF32`, `f32ToI32` |
| `simd.*(v, v)` | `min`, `max`, `dot` |
| `simd.*(v, v, v)` | `fma`, `clamp` |

## P0 · Type checking and native instructions

- [x] Define operand types, results and target support in one operation
  table shared by the [checker](../../src/compiler/check_simd.run) and code
  generator. Distinguish invalid expressions from valid operations that
  need scalar emulation. Document ambiguous cases in the specification.
- [x] Add the 360 cases to CI. With the installed SDK and an empty `PATH`,
  require both commands to match independently specified outcomes. Report
  invalid operations at their source locations. Require zero mismatches.
- [x] Carry element type and lane count through the IR. Keep intermediate
  results in vector registers across operations. Start with this kernel
  using runtime inputs.

  ```run
  pub fun transform(a v4f32, b v4f32) v4f32 {
      return (a + b) * b
  }
  ```

- [x] Inspect the kernel in native objects. Require packed add and multiply
  on ARM64 NEON and x86-64 SSE or AVX, with no per-lane runtime calls or
  intermediate heap allocation. Gate optional instructions on CPU and OS
  support. Test the forced scalar path on the same inputs.

### Reproducing P0

After `zig build`, run [type checking](../../tests/bootstrap/simd_parity.py)
and [execution and object checks](../../tests/bootstrap/simd_codegen.py)
with the installed compiler.

```sh
python3 tests/bootstrap/simd_parity.py
python3 tests/bootstrap/simd_codegen.py
python3 benchmarks/simd/run.py zig-out/bin/run --revision "$(git rev-parse HEAD)" --rounds 11
```

The initial packed operations are `+`, `-`, `*` and `/` for `v4f32` and
`v2f64` on ARM64 NEON and x86-64 SSE2. The [benchmark](../../benchmarks/simd/kernels.run)
times loops over prepacked slices. It excludes setup and validates the
output before and after timing. Its speedups include avoided object
copies and bounds checks shared by the lanes of each vector. Repeat
with `--scalar-simd` to measure the fallback on the same vector source.

### Initial results

The checker and native build now agree on all 360 cases, with 178 accepted
and 182 rejected. An additional six tests cover mixed operands and masks.

Median elapsed time in milliseconds over 11 runs on an Apple M5 Pro
(macOS ARM64, `--backend=native`). Each row processes 65,536 elements in
total. The scalar column measures a loop over `[]f32` with the updated
compiler. The other columns use the same `[]v4f32` source.

| Expression | Elements × repeats | Scalar loop | Before (`0e86a06`) | Forced scalar SIMD | Packed SIMD |
| --- | ---: | ---: | ---: | ---: | ---: |
| `a + b` | 64 × 1,024 | 7.240 | 13.734 | 14.206 | 1.264 |
| `(a + b) * b` | 64 × 1,024 | 9.062 | 21.574 | 21.978 | 1.717 |
| `a + b` | 65,536 × 1 | 7.411 | 13.800 | 14.036 | 1.333 |
| `(a + b) * b` | 65,536 × 1 | 9.364 | 21.527 | 22.276 | 1.793 |

The x86-64 Linux binaries passed execution checks under emulation.
Throughput on physical x86-64 hardware remains unmeasured.

## P1 · Coverage and portability

**Goal.** Run the same numeric vector program on ARM64, x86-64 and
WebAssembly with identical lane values and memory safety checks. Keep
existing programs portable to WebAssembly engines without SIMD128.

- [x] Cover all ten numeric types with packed addition, subtraction,
  multiplication, all six comparisons and selection. Preserve signed
  narrowing. Keep floating-point division packed and integer division
  scalar. A zero integer divisor in any lane reports `division by zero`.
- [x] Emit NEON, SSE2 and optional WebAssembly SIMD128. Split 256-bit
  values into two 128-bit parts without reevaluating either operand.
  Keep the default WASI build scalar. See the
  [operation table](../../SPEC.md#platform-mapping).
- [x] Add `simd.loadPartial(T, src)` and `simd.storePartial(dst, v)` for
  slices of the lane type. Zero-fill missing input lanes, write only
  valid output lanes and return the count written.
- [x] Check overflow, NaNs, signed zero, rounding, reduction order,
  alignment, bounds and stale references. Test all lengths from zero
  through two full vectors plus one with sentinels at both ends.
  Execute the C export against the same expected results.

### Reproducing P1

Run the P0 checks above and then the following commands. The comparison
SDK supplies the headers and libraries for the exported C programs. Node
runs the WASI modules.

```sh
zig build comparison-sdk
python3 tests/bootstrap/simd_coverage.py --comparison-prefix zig-out/comparison
python3 tests/bootstrap/simd_partial.py --comparison-prefix zig-out/comparison
python3 tests/bootstrap/simd_wasm.py
python3 benchmarks/simd/run.py zig-out/bin/run --element i32 --rounds 11 --revision "$(git rev-parse HEAD)"
```

The [numeric tests](../../tests/bootstrap/simd_coverage.py) compare
every lane with a Python calculation and inspect 20 ARM64 and x86-64
objects. Each function computes `simd.select(a > b, a + b, a * b)`.
The [WASI tests](../../tests/bootstrap/simd_wasm.py) check instructions,
local types and output with the default flags, `--scalar-simd` and
`--wasm-simd`. ARM64 ran on hardware and Linux x86-64 under emulation.

### P1 measurements

Median milliseconds over 11 runs of the same prepacked slice benchmark on
an Apple M5 Pro, macOS ARM64, `--backend=native`. Each row processes
65,536 elements. The compiler before P1 is `eff1782`. The P1 compiler
binary has SHA-256 prefix `52a4447d306c`. The scalar loop uses P1 and
one scalar per slice element. The last column gives P1 throughput in
millions of elements per second.

| Type | Expression | Elements × repeats | Scalar loop | Before P1 | P1 | M elements/s |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `v4i32` | `a + b` | 64 × 1,024 | 7.169 | 14.429 | 1.199 | 54.66 |
| `v4i32` | `(a + b) * b` | 64 × 1,024 | 8.686 | 22.710 | 1.663 | 39.41 |
| `v4i32` | `a + b` | 65,536 × 1 | 7.169 | 14.793 | 1.371 | 47.80 |
| `v4i32` | `(a + b) * b` | 65,536 × 1 | 8.586 | 22.930 | 1.779 | 36.84 |
| `v4f32` | `a + b` | 64 × 1,024 | 6.971 | 1.213 | 1.129 | 58.05 |
| `v4f32` | `(a + b) * b` | 64 × 1,024 | 8.861 | 1.617 | 1.664 | 39.38 |
| `v4f32` | `a + b` | 65,536 × 1 | 7.130 | 1.303 | 1.304 | 50.26 |
| `v4f32` | `(a + b) * b` | 65,536 × 1 | 8.924 | 1.631 | 1.672 | 39.20 |

On large inputs, the two integer kernels ran 5.23× and 4.83× as fast
as the scalar loops. With `--scalar-simd`, the same integer vector source
took 14.915 and 23.395 ms. These differences include avoided copies and
shared bounds checks. The floating-point transform took 0.047 ms longer
on short inputs and 0.041 ms longer on large ones in this run. Both
compilers emitted byte-identical AArch64 Linux objects for the floating
point benchmark. Other builds were running during these measurements.
Physical x86-64 and WebAssembly throughput remain unmeasured.

## P2 · Automatic width selection

- [x] Offer an opt-in API for portable kernels. Specialize for each
  supported width and scalar execution, then select the implementation
  before the loop. Keep fixed-width types and their ABI stable.
- [x] Exercise each variant and compare results. Report binary size
  and compile time alongside throughput.

The [portable slice API](../../SPEC.md#portable-slice-kernels) takes
a width-independent expression, following the idea of specialization
in [Go's SIMD experiment](https://go.dev/blog/simd-experiment).
In Run, the caller passes ordinary numeric slices. The compiler emits
inline loops for the selected target. This [example](../../examples/simd/main.run)
uses the same slice as input and output.

```run
fun transform(x f32, y f32) f32 { return (x + y) * y }

fun apply(dst []f32, a []f32, b []f32) int {
    return simd.map2(dst, a, b, transform)
}
```

### Reproducing P2

```sh
zig build
zig build test
zig-out/bin/run run examples/simd
python3 tests/bootstrap/simd_dispatch.py --comparison-prefix zig-out/comparison --wasm
python3 tests/bootstrap/simd_dispatch_codegen.py
# On Linux with qemu-user and x86-64 glibc
python3 tests/bootstrap/simd_dispatch_codegen.py --qemu qemu-x86_64
for t in f32 i32; do
    python3 benchmarks/simd/run.py zig-out/bin/run --portable --element "$t" --rounds 11 --builds 3 --revision "$(git rev-parse HEAD)"
    python3 benchmarks/simd/run.py zig-out/bin/run --portable --element "$t" --rounds 11 --builds 3 --revision "$(git rev-parse HEAD)" --scalar-simd
done
```

The tests exercise five element types, overlapping inputs, partial groups,
slice traps, intermediate rounding, previous SDKs, exported C, scalar WASI
and SIMD128. They reject 19 invalid programs during both checking and
building. Under QEMU, the same x86-64 Linux executable selected 256 bits
on `max` and 128 on `Nehalem`, `max,-avx2` and `max,-xsave`. The object
test checks which instructions are present and where CPU selection occurs.

### P2 measurements

Apple M5 Pro, macOS ARM64, native compiler SHA-256 prefix `4defda3b3f1b`,
`--backend=native`. Each time is the median of 11 runs in milliseconds.
The scalar loop and the NEON loop use the same scalar slice layout.
The fallback column uses the same `simd.map2` source with `--scalar-simd`.
The repeat column shows a second series of 11 NEON runs. Throughput
is in millions of elements per second for the first NEON series.

| Type | Expression | Elements × repeats | Scalar loop | Fallback | NEON | Repeat | M elements/s |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `f32` | `a + b` | 64 × 1,024 | 7.028 | 6.024 | 0.273 | 0.296 | 240.1 |
| `f32` | `(a + b) * b` | 64 × 1,024 | 9.240 | 6.158 | 0.273 | 0.276 | 240.1 |
| `f32` | `a + b` | 65,536 × 1 | 7.618 | 5.999 | 0.058 | 0.061 | 1,129.9 |
| `f32` | `(a + b) * b` | 65,536 × 1 | 9.436 | 6.030 | 0.062 | 0.065 | 1,057.0 |
| `i32` | `a + b` | 64 × 1,024 | 5.873 | 6.841 | 0.221 | 0.267 | 296.5 |
| `i32` | `(a + b) * b` | 64 × 1,024 | 7.184 | 7.237 | 0.219 | 0.273 | 299.3 |
| `i32` | `a + b` | 65,536 × 1 | 5.894 | 6.519 | 0.047 | 0.057 | 1,394.4 |
| `i32` | `(a + b) * b` | 65,536 × 1 | 7.199 | 6.966 | 0.050 | 0.062 | 1,310.7 |

These are whole-loop measurements. The packed path checks three slices
and polls once per block of up to 1,024 elements. It avoids per-element
runtime calls and keeps the expression in registers. The timing difference
includes all these effects. The linked Mach-O files occupied 1,359,147
bytes in both modes. Median compile and link times over three builds were
4.547 s for NEON and 3.827 s for scalar `f32`, and 3.732 s and 3.688 s
respectively for `i32`. Concurrent builds affected wall-clock measurements.

The `apply` probe above shows the code size cost more directly. These are
bytes of function code in Linux objects, excluding the runtime and headers.

| Target | Scalar | 128-bit ceiling | Automatic |
| --- | ---: | ---: | ---: |
| AArch64 | 524 | 1,116 | 1,116 |
| x86-64 | 722 | 1,709 | 2,745 |

The earlier fixed-width benchmark produced byte-identical AArch64 Linux
objects for both element types with P1 (`1b3e0db`) and P2. In separate
runs the short `v4f32` transform took 1.560 and 1.758 ms respectively,
while its scalar loop also rose from 8.365 to 9.270 ms. These runs do
not isolate a change in fixed-width performance. Physical x86-64 and
WebAssembly throughput remain unmeasured. The Linux and macOS CI jobs
record native timings on pushes to `main`.

## P3 · Automatic loop vectorization

- [x] Recognize an ordinary range loop with one indexed assignment. Share
  the packed loop and width selection with `simd.map2`. Keep the original
  scalar loop for the tail and for dependencies between elements.
- [x] Accept constants and loop-invariant locals. Preserve promotions,
  evaluation order, bounds errors, read-only checks and generation checks.
- [x] Combine signed `i32` sums, minima and maxima in vector registers.
  Preserve the initial accumulator and fold each block before a poll.
- [x] Explain accepted and skipped loops with `run build --report-simd`.
  Check native objects, CPU selection, WASI SIMD128 and scalar execution.

The native compiler can vectorize ordinary range loops over numeric
slices. No import or vector type is required.

```run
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

For reductions the initial implementation recognizes these forms with
`i32` accumulators. Each loop has its own accumulator.

```run
for i in 0..len(a) { sum = sum + a[i] }
for i in 0..len(a) { if a[i] < low { low = a[i] } }
for i in 0..len(a) { if high < a[i] { high = a[i] } }
```

### Reproducing P3

```sh
zig build
zig-out/bin/run build --report-simd -c -o /tmp/loops.o benchmarks/simd/portable.run
python3 tests/bootstrap/simd_auto.py --wasm
# Linux with qemu-user and x86-64 glibc
python3 tests/bootstrap/simd_auto.py --wasm --qemu qemu-x86_64
for t in f32 i32; do
    python3 benchmarks/simd/run.py zig-out/bin/run --portable --element "$t" --rounds 11 --builds 3 --revision "$(git rev-parse HEAD)"
done
```

### P3 measurements

The benchmark runs the same ordinary loop and explicit `simd.map2`
on identical inputs. The harness also builds a separate executable with
`--scalar-simd` to keep the scalar reference independent of loop
optimization. Each run verifies both results. The JSON fields `scalar_ns`,
`loop_ns` and `vector_ns` record the reference, ordinary loop and explicit
kernel respectively.

Median milliseconds for 11 runs on Apple M5 Pro, macOS ARM64,
`--backend=native`. Before is the ordinary loop on `bac694f`. P3 was measured
on the same base before the environment ownership fix in `915315d`. The
compiler had SHA-256 prefix `e952fe22d946` and selected NEON. The last column
shows ordinary loop throughput in millions of elements per second.

| Type | Expression | Elements × repeats | Before | Forced scalar | P3 loop | Explicit map2 | M elements/s |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `f32` | `a + b` | 64 × 1,024 | 6.343 | 7.082 | 0.121 | 0.286 | 541.6 |
| `f32` | `(a + b) * b` | 64 × 1,024 | 7.979 | 8.669 | 0.126 | 0.289 | 520.1 |
| `f32` | `a + b` | 65,536 × 1 | 6.567 | 7.083 | 0.052 | 0.055 | 1,260.3 |
| `f32` | `(a + b) * b` | 65,536 × 1 | 8.043 | 8.762 | 0.054 | 0.064 | 1,213.6 |
| `i32` | `a + b` | 64 × 1,024 | 6.188 | 6.864 | 0.122 | 0.284 | 537.2 |
| `i32` | `(a + b) * b` | 64 × 1,024 | 7.547 | 8.534 | 0.130 | 0.286 | 504.1 |
| `i32` | `a + b` | 65,536 × 1 | 6.265 | 7.040 | 0.053 | 0.056 | 1,236.5 |
| `i32` | `(a + b) * b` | 65,536 × 1 | 7.561 | 8.682 | 0.058 | 0.059 | 1,129.9 |

The gain includes removing per-element runtime calls and sharing checks
over blocks of up to 1,024 elements. These numbers describe the complete
loops on this host. Other builds ran concurrently. The linked executables
occupied 1,546,347 bytes before and after. Median compile and link times
across three P3 builds were 5.395 s for `f32` and 5.878 s for `i32`.
Execution under x86-64 emulation checks results and instruction selection
only. The pull request CI measures the loops on its Linux and macOS hosts.

## Performance evidence

Benchmark array addition and the transform above before and after each
backend change. Compare against equivalent scalar Run loops on the same
hardware, consume the results and verify them before timing. Record CPU,
compiler revision, flags, input sizes, repeated timings and median throughput.
Require a repeatable speedup beyond measurement noise on both native
architectures for the large-array kernels. Report short-input regressions
separately. Track cross-compilation, execution and timing as separate results.
