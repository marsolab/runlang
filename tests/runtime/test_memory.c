#include "run_core.h"
#include "run_map.h"
#include "run_memory.h"
#include "run_string.h"
#include "run_vmem.h"
#include "test_framework.h"

#include <stdlib.h>

static bool same_string(const uint8_t *a, const uint8_t *b, size_t n) {
    return run_string_eq(run_string_from_parts((const char *)a, n),
                         run_string_from_parts((const char *)b, n));
}

static void test_empty_memory(void) {
    RUN_ASSERT(run_memcpy(NULL, NULL, 0) == NULL);
    RUN_ASSERT(run_memmove(NULL, NULL, 0) == NULL);
    RUN_ASSERT(run_memset(NULL, -1, 0) == NULL);
    RUN_ASSERT_EQ(run_memcmp(NULL, NULL, 0), 0);
    RUN_ASSERT(run_eq_int(NULL, NULL, 0));
    RUN_ASSERT(same_string(NULL, NULL, 0));
    // The word ABI takes a signed length. Even a wrapped subtraction in a
    // short-size dispatch must not make an empty range look readable.
    const int64_t counts[] = {0, -1, -16, INT64_MIN};
    for (size_t i = 0; i < sizeof(counts) / sizeof(*counts); ++i) {
        int64_t n = counts[i];
        RUN_ASSERT_EQ(run_rtcore__memcpy(1, 0, n), 1);
        RUN_ASSERT_EQ(run_rtcore__memmove(0, 1, n), 0);
        RUN_ASSERT_EQ(run_rtcore__memset(1, 0, n), 1);
        RUN_ASSERT_EQ(run_rtcore__memcmp(1, 0, n), 0);
        RUN_ASSERT_EQ(run_native_memcmp(0, 1, n), 0);
    }
}

static void test_unaligned_words(void) {
    uint8_t bytes[24];
    uint8_t expected[sizeof(bytes)];
    int64_t word = INT64_C(-72057594037927935);
    for (size_t i = 0; i < 16; ++i) {
        memset(bytes, 0xa5, sizeof(bytes));
        memset(expected, 0xa5, sizeof(expected));
        memcpy(expected + i, &word, sizeof(word));
        run_store_word(run_address(bytes + i), word);
        RUN_ASSERT_EQ(memcmp(bytes, expected, sizeof(bytes)), 0);
        RUN_ASSERT_EQ(run_load_word(run_address(bytes + i)), word);
    }
}

static void test_copy_and_fill(void) {
    uint8_t input[384], actual[384], expected[384];
    for (size_t i = 0; i < sizeof(input); ++i)
        input[i] = (uint8_t)(i * 131 + 17);
    const int values[] = {-257, -1, 0, 0x7f, 0x80, 0x1234, 0x100};
    for (size_t n = 0; n <= 257; ++n) {
        for (size_t dst = 1; dst <= 8; ++dst) {
            for (size_t src = 1; src <= 8; ++src) {
                memset(expected, 0x5a, sizeof(expected));
                memset(actual, 0x5a, sizeof(actual));
                memcpy(expected + dst, input + src, n);
                RUN_ASSERT(run_memcpy(actual + dst, input + src, n) == actual + dst);
                RUN_ASSERT_EQ(memcmp(actual, expected, sizeof(actual)), 0);
                RUN_ASSERT_EQ(run_memcmp(actual + dst, input + src, n), 0);
                int value = values[src % (sizeof(values) / sizeof(*values))];
                memset(expected + dst, value, n);
                RUN_ASSERT(run_memset(actual + dst, value, n) == actual + dst);
                RUN_ASSERT_EQ(memcmp(actual, expected, sizeof(actual)), 0);
            }
        }
    }
}

static void test_overlapping_moves(void) {
    uint8_t input[256], actual[256], expected[256];
    for (size_t i = 0; i < sizeof(input); ++i)
        input[i] = (uint8_t)(i * 37);
    for (size_t n = 0; n <= 128; ++n) {
        for (size_t dst = 1; dst < 128; ++dst) {
            memcpy(actual, input, sizeof(input));
            memcpy(expected, input, sizeof(input));
            memmove(expected + dst, expected + 64, n);
            RUN_ASSERT(run_memmove(actual + dst, actual + 64, n) == actual + dst);
            RUN_ASSERT_EQ(memcmp(actual, expected, sizeof(actual)), 0);
        }
    }
}

// Exercise every relative position of a short store across the alignment
// boundary, including the bytes immediately outside the destination.
static void test_split_blocks(void) {
    static uint8_t space[3 * 4096];
    uint8_t *boundary = space + 8192 - (uintptr_t)space % 4096;
    uint8_t expected[2304];
    for (unsigned shift = 0; shift <= 129; ++shift) {
        uint8_t *p = boundary - shift;
        for (size_t n = 0; n <= 130; ++n) {
            memset(p - 16, 0xac, n + 32);
            memset(expected, 0xac, n + 32);
            int value = shift & 1 ? -257 : 0x100;
            memset(expected + 16, value, n);
            RUN_ASSERT(run_memset(p, value, n) == p);
            RUN_ASSERT_EQ(memcmp(p - 16, expected, n + 32), 0);
        }
        const size_t lengths[] = {129, 255, 320, 383, 384, 385, 1025, 2047, 2048, 2049};
        for (size_t j = 0; j < sizeof(lengths) / sizeof(*lengths); ++j) {
            size_t n = lengths[j], gap = (j * 17 + shift) % 32 + 1;
            for (size_t i = 0; i < n + 128; ++i)
                expected[i] = (uint8_t)(i * 37 + i / 31);
            memcpy(p - 64, expected, n + 128);
            memmove(expected + 64 - gap, expected + 64, n);
            RUN_ASSERT(run_memmove(p - gap, p, n) == p - gap);
            RUN_ASSERT_EQ(memcmp(p - 64, expected, n + 128), 0);
            memmove(expected + 64, expected + 64 - gap, n);
            RUN_ASSERT(run_memmove(p, p - gap, n) == p);
            RUN_ASSERT_EQ(memcmp(p - 64, expected, n + 128), 0);
        }
    }
}

// One operand can cross a page before the other or remain entirely on
// one page. Check the exact unsigned difference at either split, with a
// later difference of opposite sign that must not affect the result.
static void test_split_comparisons(void) {
    static uint8_t space[5 * 4096];
    uint8_t *left = space + 8192 - (uintptr_t)space % 4096;
    uint8_t *right = left + 8192;
    const size_t lengths[] = {63, 64, 79, 80, 95, 96, 97, 127, 128, 129, 255, 256, 511, 512, 513};
    memset(space, 0x80, sizeof(space));
    for (size_t i = 0; i <= 40; ++i) {
        for (size_t j = 0; j <= 40; ++j) {
            uint8_t *a = left - i, *b = right - j;
            for (size_t k = 0; k < sizeof(lengths) / sizeof(*lengths); ++k) {
                size_t n = lengths[k];
                RUN_ASSERT_EQ(run_memcmp(a, b, n), 0);
                RUN_ASSERT_EQ(run_rtcore__memcmp(run_address(a), run_address(b), n), 0);
                const size_t offsets[] = {0, i ? i - 1 : i, i, j ? j - 1 : j, j, 31, 32, n - 1};
                for (size_t m = 0; m < sizeof(offsets) / sizeof(*offsets); ++m) {
                    size_t pos = offsets[m];
                    b[pos] = 0xff;
                    b[pos + 1] = 0x00;
                    RUN_ASSERT_EQ(run_memcmp(a, b, n), -127);
                    RUN_ASSERT_EQ(run_native_memcmp(run_address(b), run_address(a), n), 127);
                    RUN_ASSERT_EQ(run_rtcore__memcmp(run_address(a), run_address(b), n), -127);
                    b[pos] = b[pos + 1] = 0x80;
                }
            }
        }
    }
}

static void test_large_fills(void) {
    static _Alignas(64) uint8_t bytes[524288 + 256], expected[sizeof(bytes)];
    const size_t lengths[] = {16383,  16384,  16385,  32767,  32768,  32769,  65535,  65536,
                              65537,  131071, 131072, 131073, 163839, 163840, 163841, 196607,
                              196608, 196609, 262143, 262144, 262145, 524287};
    for (size_t i = 0; i < sizeof(lengths) / sizeof(*lengths); ++i) {
        for (unsigned off = 0; off < 64; ++off) {
            memset(bytes, 0xff, sizeof(bytes));
            memset(expected, 0xff, sizeof(expected));
            uint8_t *dst = bytes + 64 + off;
            size_t len = lengths[i];
            int fill = off & 1 ? 256 : 0;
            memset(expected + 64 + off, fill, len);
            RUN_ASSERT(run_memset(dst, fill, len) == dst);
            RUN_ASSERT(memcmp(bytes, expected, sizeof(bytes)) == 0);
            memset(expected + 64 + off, -31, len);
            RUN_ASSERT(run_memset(dst, -31, len) == dst);
            RUN_ASSERT(memcmp(bytes, expected, sizeof(bytes)) == 0);
        }
    }
}

static void test_large_moves(void) {
    const size_t lengths[] = {63,   64,   65,   127,  128,   129,   255,   256,   257,   383,
                              384,  385,  511,  512,  513,   1023,  1024,  1025,  2047,  2048,
                              2049, 4095, 4096, 4097, 16383, 16384, 16385, 65535, 65536, 65537};
    const size_t capacity = 2 * 65537 + 128;
    uint8_t *input = malloc(capacity), *actual = malloc(capacity), *expected = malloc(capacity);
    RUN_ASSERT(input && actual && expected);
    for (size_t i = 0; i < capacity; ++i)
        input[i] = (uint8_t)(i * 137 + i / 53);
    for (size_t i = 0; i < sizeof(lengths) / sizeof(*lengths); ++i) {
        size_t n = lengths[i];
        // At distance n - 1 the first forward store can destroy the last
        // byte of the source. Also test a partial and a complete edge block.
        const size_t distances[] = {0,   1,   2,      3,      7,      8,      15,    16,  31,
                                    32,  33,  63,     64,     65,     127,    128,   129, 255,
                                    256, 257, n - 33, n - 32, n - 31, n - 16, n - 1, n,   n + 1};
        for (size_t j = 0; j < sizeof(distances) / sizeof(*distances); ++j) {
            size_t delta = distances[j], offset = (i * 43 + j * 13) % 64;
            size_t size = offset + delta + n + 64;
            RUN_ASSERT(size <= capacity);
            for (int right = 0; right <= 1; ++right) {
                size_t dst = offset + (right ? delta : 0), src = offset + (right ? 0 : delta);
                memcpy(expected, input, size);
                run_memcpy(actual, input, size);
                memmove(expected + dst, expected + src, n);
                RUN_ASSERT(run_memmove(actual + dst, actual + src, n) == actual + dst);
                RUN_ASSERT_EQ(memcmp(actual, expected, size), 0);
                memcpy(actual, input, size);
                int64_t to = run_address(actual + dst);
                RUN_ASSERT_EQ(run_rtcore__memmove(to, run_address(actual + src), n), to);
                RUN_ASSERT_EQ(memcmp(actual, expected, size), 0);
                memset(expected + src, 0x8c, n);
                run_memset(actual + src, 0x8c, n);
                RUN_ASSERT_EQ(memcmp(actual, expected, size), 0);
                run_memcpy(actual + dst, input + src, n);
                memcpy(expected + dst, input + src, n);
                RUN_ASSERT_EQ(memcmp(actual, expected, size), 0);
            }
        }
    }
    free(expected);
    free(actual);
    free(input);
}

static void test_unsigned_comparison(void) {
    uint8_t a[260], b[260];
    for (size_t i = 0; i < sizeof(a) - 1; ++i) {
        memset(a, 0, sizeof(a));
        memset(b, 0, sizeof(b));
        // The next byte orders the other way. A numeric word comparison
        // or treating either byte as signed would give the wrong sign.
        a[i] = 0x80;
        b[i] = 0x7f;
        b[i + 1] = 0xff;
        RUN_ASSERT_EQ(run_memcmp(a, b, i), 0);
        RUN_ASSERT(run_memcmp(a, b, sizeof(a)) > 0);
        RUN_ASSERT(run_memcmp(b, a, sizeof(a)) < 0);
    }
}

static void test_first_difference(void) {
    // Overlapping tail windows must resolve the earliest mismatch, even
    // if the next byte points in the opposite direction. Vary alignment
    // independently and put a difference just outside the shorter view.
    uint8_t left[640], right[640];
    memset(left, 0x80, sizeof(left));
    memset(right, 0x80, sizeof(right));
    for (size_t n = 1; n <= 577; ++n) {
        // Exercise every alignment of the long-scan prefix and every
        // suffix length around the transition to the aligned loop.
        if (n > 320 && n < 511)
            continue;
        uint8_t *a = left + n % 32;
        for (size_t i = 0; i < n; ++i) {
            uint8_t *b = right + (i * 17 + n) % 32;
            b[i] = (i & 1) ? 0xff : 1;
            b[i + 1] = (i & 1) ? 0 : 0xff;
            int delta = (int)a[i] - b[i];
            RUN_ASSERT_EQ(run_memcmp(a, b, i), 0);
            RUN_ASSERT(same_string(a, b, i));
            RUN_ASSERT(!same_string(a, b, n));
            RUN_ASSERT(run_eq_int(b, a, i));
            RUN_ASSERT(!run_eq_int(b, a, n));
            RUN_ASSERT_EQ(run_memcmp(a, b, n), delta);
            RUN_ASSERT_EQ(run_native_memcmp(run_address(a), run_address(b), i), 0);
            RUN_ASSERT_EQ(run_native_memcmp(run_address(b), run_address(a), n), -delta);
            RUN_ASSERT_EQ(run_rtcore__memcmp(run_address(a), run_address(b), i), 0);
            RUN_ASSERT_EQ(run_rtcore__memcmp(run_address(b), run_address(a), n), -delta);
            b[i] = b[i + 1] = 0x80;
        }
    }
}

#if !defined(__wasi__)
static void test_memory_guard_pages(void) {
    size_t page = run_vmem_page_size();
    uint8_t *base = run_vmem_reserve(5 * page);
    RUN_ASSERT(base != NULL);
    uint8_t *a = base + page, *b = base + 3 * page;
    run_vmem_protect(a, page, RUN_VMEM_READWRITE);
    run_vmem_protect(b, page, RUN_VMEM_READWRITE);
    for (size_t n = 0; n < page; ++n) {
        uint8_t *end = a + page - n;
        run_memset(end, 0xc5, n);
        run_memcpy(b, end, n);
        RUN_ASSERT_EQ(run_memcmp(end, b, n), 0);
        RUN_ASSERT_EQ(run_rtcore__indexByte(run_address(end), 255, n), -1);
        RUN_ASSERT_EQ(run_rtcore__countByte(run_address(end), 0xc5, n), n);
        RUN_ASSERT_EQ(run_rtcore__countByte(run_address(b), 0xc4, n), 0);
        RUN_ASSERT_EQ(run_rtcore__indexByte(run_address(b), 255, n), -1);
        if (n > 0) {
            end[n - 1] = 0xff;
            RUN_ASSERT_EQ(run_rtcore__countByte(run_address(end), 0xff, n), 1);
            RUN_ASSERT_EQ(run_rtcore__indexByte(run_address(end), -1, n), n - 1);
            RUN_ASSERT_EQ(run_memcmp(end, b, n), 0xff - 0xc5);
            RUN_ASSERT_EQ(run_memcmp(b, end, n), 0xc5 - 0xff);
        }
        run_memmove(end, end - 1, n);
        run_memmove(b, b + 1, n);
    }
    // End both operands immediately before inaccessible pages. Check
    // every disagreement position, including overlapping SIMD windows.
    for (size_t n = 1; n <= 129; ++n) {
        uint8_t *left = a + page - n, *right = b + page - n;
        memset(left, 0x7f, n);
        run_memcpy(right, left, n);
        RUN_ASSERT_EQ(run_memcmp(left, right, n), 0);
        RUN_ASSERT(same_string(left, right, n));
        RUN_ASSERT(same_string(left, left, n));
        RUN_ASSERT(run_eq_int(left, right, n));
        for (size_t i = 0; i < n; ++i) {
            right[i] = 0xff;
            RUN_ASSERT(!same_string(left, right, n));
            RUN_ASSERT(!run_eq_int(right, left, n));
            RUN_ASSERT_EQ(run_memcmp(left, right, n), -128);
            RUN_ASSERT_EQ(run_native_memcmp(run_address(right), run_address(left), n), 128);
            right[i] = 0x7f;
        }
        // Exercise backward copies that would under-read the left guard.
        run_memmove(a + 1, a, n);
        run_memmove(right - 1, right, n);
        RUN_ASSERT_EQ(run_memcmp(right - 1, left, n), 0);
    }
    // Place the source at the lower guard and the destination at the upper
    // guard, then reverse them. Exercise the direct core object too.
    for (size_t n = 1; n <= 257; ++n) {
        const size_t gap = 1 + n % 32;
        uint8_t *last = b + page - n;
        for (size_t i = 0; i < n; ++i)
            a[i] = (uint8_t)(i * 131 + n);
        RUN_ASSERT_EQ(run_rtcore__memcpy(run_address(last), run_address(a), n), run_address(last));
        RUN_ASSERT_EQ(memcmp(a, last, n), 0);
        RUN_ASSERT_EQ(run_rtcore__memmove(run_address(a + gap), run_address(a), n),
                      run_address(a + gap));
        RUN_ASSERT_EQ(memcmp(a + gap, last, n), 0);
        RUN_ASSERT_EQ(run_rtcore__memmove(run_address(last - gap), run_address(last), n),
                      run_address(last - gap));
        RUN_ASSERT_EQ(memcmp(a + gap, last - gap, n), 0);
        RUN_ASSERT_EQ(run_rtcore__memmove(run_address(last), run_address(last - gap), n),
                      run_address(last));
        RUN_ASSERT_EQ(memcmp(a + gap, last, n), 0);
        RUN_ASSERT(run_memcpy(a, last, n) == a);
        RUN_ASSERT_EQ(run_rtcore__memcmp(run_address(a), run_address(last), n), 0);
        RUN_ASSERT(same_string(last, a, n));
    }
    run_memset(a, 0xff, page);
    run_memcpy(b, a, page);
    RUN_ASSERT_EQ(run_memcmp(a, b, page), 0);
    RUN_ASSERT(same_string(a, b, page));
    RUN_ASSERT(run_eq_int(a, b, page));
    b[page - 1] = 0;
    RUN_ASSERT(!same_string(b, a, page));
    RUN_ASSERT(!run_eq_int(a, b, page));
    run_vmem_free(base, 5 * page);
}
#endif

void run_test_memory(void) {
    TEST_SUITE("Memory");
    RUN_TEST(test_empty_memory);
    RUN_TEST(test_unaligned_words);
    RUN_TEST(test_copy_and_fill);
    RUN_TEST(test_overlapping_moves);
    RUN_TEST(test_split_blocks);
    RUN_TEST(test_split_comparisons);
    RUN_TEST(test_large_moves);
    RUN_TEST(test_large_fills);
    RUN_TEST(test_unsigned_comparison);
    RUN_TEST(test_first_difference);
#if !defined(__wasi__)
    RUN_TEST(test_memory_guard_pages);
#endif
}
