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

- [ ] Offer an opt-in API for portable kernels. Specialize functions for
  supported widths and scalar execution. Select the implementation before
  entering the loop. Keep fixed-width types and their ABI stable.
- [ ] Force each supported variant in tests and compare results. Report
  binary size and compile time alongside throughput. Use [Go's SIMD
  experiment](https://go.dev/blog/simd-experiment) as a design reference.

## Performance evidence

Benchmark array addition and the transform above before and after each
backend change. Compare against equivalent scalar Run loops on the same
hardware, consume the results and verify them before timing. Record CPU,
compiler revision, flags, input sizes, repeated timings and median throughput.
Require a repeatable speedup beyond measurement noise on both native
architectures for the large-array kernels. Report short-input regressions
separately. Track cross-compilation, execution and timing as separate results.
