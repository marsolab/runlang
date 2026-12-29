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

- [ ] Extend packed lowering to the remaining numeric types, comparisons,
  masks and selection. Support WebAssembly SIMD128 and a scalar build for
  engines without SIMD. Record which operations each target accelerates.
- [ ] Add partial slice loads and stores alongside the pointer API. Zero-fill
  missing input lanes and write only valid output lanes. Test empty slices,
  every short length, exact multiples and a final partial vector.
- [ ] Extend the [SIMD execution tests](../../tests/native_codegen/simd/run.py)
  with independent expected results. Cover integer overflow, NaNs, signed
  zero, rounding, reduction order, alignment, bounds and stale references.
  Retain the C export as a compatibility check.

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
