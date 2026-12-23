// Measure first access after pool reuse, checked slice transfers, byte
// equality and native map operations using the same caller on every SDK.

#include "run_native_maps.h"
#include "run_native_string.h"
#include "run_native_value.h"
#include "run_runtime.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifndef RUN_MEMORY_H
#define run_memmove memmove
#endif

static uint64_t now(void) {
    struct timespec t;
#ifdef CLOCK_MONOTONIC_RAW
    clock_gettime(CLOCK_MONOTONIC_RAW, &t);
#else
    clock_gettime(CLOCK_MONOTONIC, &t);
#endif
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static volatile uintptr_t result;

#define MEASURE(name, iterations, ...) \
    do { \
        int n = (iterations); \
        uint64_t start = now(); \
        for (int i = 0; i < n; ++i) { \
            __VA_ARGS__; \
        } \
        uint64_t elapsed = now() - start; \
        printf(name "_%zu %.5f\n", size, (double)elapsed / n); \
    } while (0)

static int passes(size_t size) {
    return size < 256 ? 250000 : (int)(67108864 / size);
}

static void reuse(size_t size) {
    unsigned char *p = run_gen_alloc(size);
    memset(p, 0xac, size);
    run_gen_free(p);
    p = run_gen_alloc(size);
    for (size_t i = 0; i < size; ++i)
        if (p[i])
            abort();
    run_gen_free(p);

    MEASURE("reuse", passes(size), run_gen_free(run_gen_alloc(size)));
    // Use one read per 64 bytes. A zeroing technique may
    // reduce allocation time but leave a costly first read.
    MEASURE("reuse_read", passes(size), unsigned char *a = run_gen_alloc(size);
         unsigned v = 0;
         for (size_t j = 0; j < size; j += 64) v |= a[j];
         if (v) abort(); run_gen_free(a));
    MEASURE("reuse_write", passes(size), unsigned char *a = run_gen_alloc(size);
         for (size_t j = 0; j < size; j += 64) a[j] = (unsigned char)(i + 1);
         run_gen_free(a));
    // Avoid calling a different archive's memset or memcpy in the caller.
    // Explicit volatile writes cover every word of this multiple of 8.
    MEASURE("reuse_overwrite", passes(size), uint64_t *a = run_gen_alloc(size);
         volatile uint64_t *words = a;
         for (size_t j = 0; j < size / sizeof(*a); ++j) words[j] = (uint64_t)i;
         run_gen_free(a));

    // Compare sustained churn with the first 64 MiB of reuse above.
    // Change the last byte on each cycle to force a dirty cache line.
    if (size >= 32768 && size <= 262144) {
        MEASURE("sustained", (int)(1073741824 / size), run_gen_free(run_gen_alloc(size)));
        MEASURE("sustained_edge", (int)(536870912 / size),
            unsigned char *block = run_gen_alloc(size);
            if (block[size - 1]) abort();
            block[size - 1] = (unsigned char)i;
            run_gen_free(block));
    }
}

static void equal(size_t size) {
    // A different archive changes the BSS layout. Match page offsets
    // across all measurements, including a page split at 4096 bytes.
    enum { page = 65536 };
    static char left[page + 4096 + 64], right[page + 4096 + 64];
    char *a = left + (page - (uintptr_t)left % page) + 1;
    char *b = right + (page - (uintptr_t)right % page) + 13;
    for (size_t j = 0; j < size; ++j)
        a[j] = b[j] = (char)(j * 131);
    run_string_t x = run_string_from_parts(a, size);
    run_string_t y = run_string_from_parts(b, size);
    if (!run_string_eq(x, y) || !run_eq_int(a, b, size))
        abort();
    MEASURE("string_equal", passes(size), result = run_string_eq(x, y));
    MEASURE("string_self", 250000, result = run_string_eq(x, x));
    MEASURE("key_equal", passes(size), result = run_eq_int(a, b, size));
    b[size - 1] ^= 1;
    if (run_string_eq(x, y) || run_eq_int(a, b, size))
        abort();
    MEASURE("string_last", passes(size), result = run_string_eq(x, y));
    b[size - 1] ^= 1;
    b[0] ^= 1;
    if (run_string_eq(x, y))
        abort();
    MEASURE("string_first", 250000, result = run_string_eq(x, y));
}

static void transfer(size_t size) {
    run_slice_t a = run_slice_new(1, size), b = run_slice_new(1, size);
    for (size_t j = 0; j < size; ++j) {
        unsigned char byte = (unsigned char)(j * 19), other = 0;
        run_slice_append(&a, &byte);
        run_slice_append(&b, &other);
    }
    unsigned char *src = run_slice_get(&a, 0), *dst = run_slice_get_mut(&b, 0);
    MEASURE("slice_access", 250000, result = (uintptr_t)run_slice_get(&a, 0);
         result = (uintptr_t)run_slice_get_mut(&b, 0));
    MEASURE("slice_data_move", passes(size), run_memmove(dst, src, size));
    if (memcmp(dst, src, size))
        abort();
    memset(dst, 0, size);
    MEASURE("slice_checked_move", passes(size),
         run_memmove(run_slice_get_mut(&b, 0), run_slice_get(&a, 0), size));
    if (memcmp(dst, src, size))
        abort();
    run_slice_free(&b);
    run_slice_free(&a);
}

static void native_maps(size_t size) {
    int64_t words = run_native_map_new(RUN_NATIVE_WORD, RUN_NATIVE_WORD, 0);
    int64_t text = run_native_map_new(RUN_NATIVE_STRING, RUN_NATIVE_WORD, 0);
    int64_t *keys = malloc(2 * size * sizeof(*keys));
    if (keys == NULL)
        abort();
    for (size_t i = 0; i < size; ++i) {
        char bytes[32];
        int len = snprintf(bytes, sizeof bytes, "field%zu", i);
        keys[i] = run_native_str_from_bytes(bytes, len);
        keys[i + size] = run_native_str_from_bytes(bytes, len);
    }
    MEASURE("map_native_insert", (int)size, run_native_map_set(0, words, i, i));
    MEASURE("map_native_str_insert", (int)size, run_native_map_set(0, text, keys[i], i));
    int mask = (int)size - 1;
    MEASURE("map_native_get", 250000, int pos = (i * 101) & mask;
        if (run_native_map_get(words, pos) != pos) abort());
    MEASURE("map_native_str_get", 250000, int pos = (i * 101) & mask;
        if (run_native_map_get(text, keys[pos + size]) != pos) abort());
    MEASURE("map_native_miss", 250000,
        if (run_native_map_has(words, i + size)) abort());
    MEASURE("map_native_update", 250000, int pos = (i * 101) & mask;
        run_native_map_set(0, words, pos, ~pos));
    MEASURE("map_native_str_update", 250000, int pos = (i * 101) & mask;
        run_native_map_set(0, text, keys[pos + size], ~pos));
    if (run_native_map_len(words) != (int64_t)size || run_native_map_len(text) != (int64_t)size)
        abort();
    for (int i = 0; i <= mask; ++i) {
        if (run_native_map_get(words, i) != ~i || run_native_map_get(text, keys[i]) != ~i)
            abort();
    }
    MEASURE("map_native_delete", (int)size, if (!run_native_map_delete(words, i)) abort());
    MEASURE("map_native_str_delete", (int)size, if (!run_native_map_delete(text, keys[i + size])) abort());
    for (size_t i = 0; i < 2 * size; ++i)
        run_native_str_drop(keys[i]);
    free(keys);
    run_native_object_drop(text);
    run_native_object_drop(words);
}

// Fresh processes keep previous size classes and peak RSS out of each trace.
// Track a single live block, alternating lifetimes, and a live batch.
// The old addresses remain readable by generation checks after a free.
static void large(const char *trace) {
    enum { limit = 64, mib = 1024 * 1024 };
    int growing = !strcmp(trace, "grow"), alternating = !strcmp(trace, "alternate");
    int read_all = !strcmp(trace, "read"), write_all = !strcmp(trace, "write");
    int shrink = !strcmp(trace, "shrink"), fixed = !strcmp(trace, "fixed");
    int wide = !strcmp(trace, "wide"), batch = !strcmp(trace, "batch");
    if (!growing && !alternating && !shrink && !fixed && !read_all && !write_all && !wide && !batch)
        abort();
    size_t count = wide ? 30 : limit;
    size_t stride = wide ? mib / 2 : 16 * 1024;
    size_t sizes[limit];
    uintptr_t address[limit];
    for (size_t i = 0; i < count; ++i) {
        size_t step = batch ? 1 : fixed ? count : shrink ? count - i : i + 1;
        sizes[i] = mib + step * stride;
    }

    unsigned char *previous = NULL;
    uint64_t start = now();
    for (size_t i = 0; i < count; ++i) {
        size_t size = sizes[i];
        unsigned char *p = run_gen_alloc(size);
        if (!p || p[0] || p[mib] || p[size - 1])
            abort();
        if (read_all || write_all) {
            unsigned seen = 0;
            for (size_t j = 0; j < size; j += 64) {
                seen |= p[j];
                if (write_all)
                    p[j] = (unsigned char)(i + 1);
            }
            if (seen)
                abort();
        }
        p[0] = p[mib] = p[size - 1] = (unsigned char)(i + 1);
        address[i] = (uintptr_t)p;
        if (alternating) {
            if (previous) {
                if (previous == p || previous[mib] != i)
                    abort();
                run_gen_free(previous);
            }
            previous = p;
        } else if (!batch) {
            run_gen_free(p);
        }
    }
    if (batch) {
        for (size_t i = 0; i < count; ++i) {
            unsigned char *p = (unsigned char *)address[i];
            if (p[0] != i + 1 || p[mib] != i + 1 || p[sizes[i] - 1] != i + 1)
                abort();
            run_gen_free(p);
        }
    }
    if (previous)
        run_gen_free(previous);
    uint64_t elapsed = now() - start;
    size_t distinct = 0;
    for (size_t i = 0; i < count; ++i) {
        size_t j = 0;
        while (j < i && address[j] != address[i])
            ++j;
        if (j == i)
            ++distinct;
    }
    printf("large_%s %.5f\n", trace, (double)elapsed / count);
    printf("large_%s_blocks %zu\n", trace, distinct);
}

int main(int argc, char **argv) {
    if (argc == 2) {
        large(argv[1]);
        return 0;
    }
    native_maps(1024);
    native_maps(32768);
    static const size_t blocks[] = {64, 256, 1024, 4096, 16384, 32768, 49152,
                                    65536, 98304, 131072, 163840, 196608, 262144, 1048576};
    static const size_t lengths[] = {1, 2, 3, 4, 7, 8, 15, 16, 17, 24, 31, 32, 33, 48, 63, 64,
                                     65, 127, 128, 129, 256, 1024, 4096};
    static const size_t copies[] = {16, 64, 129, 256, 512, 1024, 4096, 16384, 65536};
    for (size_t i = 0; i < sizeof blocks / sizeof *blocks; ++i)
        reuse(blocks[i]);
    for (size_t i = 0; i < sizeof lengths / sizeof *lengths; ++i)
        equal(lengths[i]);
    for (size_t i = 0; i < sizeof copies / sizeof *copies; ++i)
        transfer(copies[i]);
    return 0;
}
