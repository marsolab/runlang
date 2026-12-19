#include "run_native_simd.h"

#include <math.h>
#include <string.h>

static float unpack_f32(int64_t word) {
    uint32_t bits = (uint32_t)word;
    float value;
    memcpy(&value, &bits, sizeof(value));
    return value;
}

static int64_t pack_f32(float value) {
    uint32_t bits;
    memcpy(&bits, &value, sizeof(bits));
    return bits;
}

static double unpack_f64(int64_t word) {
    double value;
    memcpy(&value, &word, sizeof(value));
    return value;
}

static int64_t pack_f64(double value) {
    int64_t bits;
    memcpy(&bits, &value, sizeof(bits));
    return bits;
}

int64_t run_native_simd_sqrt_f32(int64_t x) {
    return pack_f32(sqrtf(unpack_f32(x)));
}

int64_t run_native_simd_sqrt_f64(int64_t x) {
    return pack_f64(sqrt(unpack_f64(x)));
}

int64_t run_native_simd_floor_f32(int64_t x) {
    return pack_f32(floorf(unpack_f32(x)));
}

int64_t run_native_simd_floor_f64(int64_t x) {
    return pack_f64(floor(unpack_f64(x)));
}

int64_t run_native_simd_ceil_f32(int64_t x) {
    return pack_f32(ceilf(unpack_f32(x)));
}

int64_t run_native_simd_ceil_f64(int64_t x) {
    return pack_f64(ceil(unpack_f64(x)));
}

// Match run_simd.h. Native round-to-nearest instructions break ties to
// even, while the portable implementation rounds ties away from zero.
int64_t run_native_simd_round_f32(int64_t x, int64_t lanes) {
    float value = unpack_f32(x);
    (void)lanes;
#if defined(__aarch64__) || defined(__SSE4_1__)
    if (lanes == 4)
        return pack_f32(nearbyintf(value));
#endif
#if defined(__AVX__)
    if (lanes == 8)
        return pack_f32(nearbyintf(value));
#endif
    return pack_f32(roundf(value));
}

int64_t run_native_simd_round_f64(int64_t x) {
    return pack_f64(round(unpack_f64(x)));
}

int64_t run_native_simd_fma_f32(int64_t x, int64_t y, int64_t z) {
    float a = unpack_f32(x), b = unpack_f32(y), c = unpack_f32(z);
#if defined(__aarch64__) || defined(__FMA__)
    return pack_f32(fmaf(a, b, c));
#else
    return pack_f32(a * b + c);
#endif
}

int64_t run_native_simd_fma_f64(int64_t x, int64_t y, int64_t z) {
    return pack_f64(unpack_f64(x) * unpack_f64(y) + unpack_f64(z));
}

// The SSE/AVX converters honor the rounding mode and return INT32_MIN
// on overflow. NEON truncates and saturates. Guard portable casts too.
int64_t run_native_simd_f32_to_i32(int64_t x, int64_t lanes) {
    float value = unpack_f32(x);
#if defined(__AVX__)
    const int converted_lanes = 8;
#elif defined(__SSE2__)
    const int converted_lanes = 4;
#else
    const int converted_lanes = 0;
#endif
    if (lanes <= converted_lanes) {
        value = nearbyintf(value);
        if (!(value >= -0x1p31f && value < 0x1p31f))
            return INT32_MIN;
    }
    if (isnan(value))
        return 0;
    if (value >= 0x1p31f)
        return INT32_MAX;
    if (value <= -0x1p31f)
        return INT32_MIN;
    return (int32_t)value;
}
