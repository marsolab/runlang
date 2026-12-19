#ifndef RUN_NATIVE_SIMD_H
#define RUN_NATIVE_SIMD_H

#include <stdint.h>

// Single-lane math entry points. Arguments and results use the native
// backend's i64 slots, with f32 values in the low 32 bits.
int64_t run_native_simd_sqrt_f32(int64_t x);
int64_t run_native_simd_sqrt_f64(int64_t x);
int64_t run_native_simd_floor_f32(int64_t x);
int64_t run_native_simd_floor_f64(int64_t x);
int64_t run_native_simd_ceil_f32(int64_t x);
int64_t run_native_simd_ceil_f64(int64_t x);
int64_t run_native_simd_round_f32(int64_t x, int64_t lanes);
int64_t run_native_simd_round_f64(int64_t x);
int64_t run_native_simd_fma_f32(int64_t x, int64_t y, int64_t z);
int64_t run_native_simd_fma_f64(int64_t x, int64_t y, int64_t z);
int64_t run_native_simd_f32_to_i32(int64_t x, int64_t lanes);

#endif
