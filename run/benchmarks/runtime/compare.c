// Build the identical caller against each installed runtime. A Zig archive
// may supply private copies of libc symbols. Link an independent executable
// with the system compiler to measure the host implementation as well.
#ifdef RUN_BENCH_LIBC
#include <stdint.h>
#include <stdio.h>
#else
#include "run_native_slice.h"
#include "run_native_string.h"
#include "run_runtime.h"
#endif

#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifdef RUN_CPU_REFERENCE
extern int64_t historical_num_cpu(void);
#define CPU_COUNT historical_num_cpu
#else
#define CPU_COUNT run_runtime_num_cpu
#endif

#if defined(RUN_HOSTED) || defined(RUN_FREESTANDING)
#ifdef RUN_HOSTED
extern int64_t run_main__copy(int64_t, int64_t, int64_t);
extern int64_t run_main__move(int64_t, int64_t, int64_t);
extern int64_t run_main__fill(int64_t, int64_t, int64_t);
extern int64_t run_main__compare(int64_t, int64_t, int64_t);
#else
#include "run_core.h"
#define run_main__copy run_rtcore__memcpy
#define run_main__move run_rtcore__memmove
#define run_main__fill run_rtcore__memset
#define run_main__compare run_rtcore__memcmp
#endif
#define run_memcpy(d, s, n) run_main__copy((uintptr_t)(d), (uintptr_t)(s), (n))
#define run_memmove(d, s, n) run_main__move((uintptr_t)(d), (uintptr_t)(s), (n))
#define run_memset(d, v, n) run_main__fill((uintptr_t)(d), (v), (n))
#define run_memcmp(d, s, n) run_main__compare((uintptr_t)(d), (uintptr_t)(s), (n))
#elif !defined(RUN_MEMORY_H)
#define run_memcpy memcpy
#define run_memmove memmove
#define run_memset memset
#define run_memcmp memcmp
#endif

static volatile uint64_t sink;
static uint64_t now(void) {
    struct timespec ts;
#ifdef CLOCK_MONOTONIC_RAW
    clock_gettime(CLOCK_MONOTONIC_RAW, &ts);
#else
    clock_gettime(CLOCK_MONOTONIC, &ts);
#endif
    return (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

#ifndef RUN_BENCH_LIBC
static void format_float(run_string_t spec, double value) {
    run_any_t arg = run_any_float(value);
    run_string_t result = run_fmt_sprintf_args(spec, &arg, 1);
    if (!result.len)
        abort();
    sink = result.len;
    free((void *)result.ptr);
}
#endif

#define TIME(name, n, ...)                                                                         \
    do {                                                                                           \
        uint64_t start = now();                                                                    \
        for (int i = 0; i < (n); i++) {                                                            \
            __VA_ARGS__;                                                                           \
        }                                                                                          \
        printf("%s %.5f\n", name, (double)(now() - start) / (n));                                  \
    } while (0)

// Different archives change the location of .bss. A cache-line alignment
// alone can put just one executable's 65th byte on a different page.
// Keep page offsets identical on hosts with 4, 16 or 64 KiB pages.
enum { boundary = 65536, max_buffer = 4194304 };
static unsigned char storage[2][max_buffer + boundary + 512];

static unsigned char *page_start(unsigned char *base) {
    return base + (boundary - (uintptr_t)base % boundary);
}

static void buffers(size_t len, size_t offset, int count) {
    unsigned char *a = page_start(storage[0]), *b = page_start(storage[1]);
    unsigned char *dst = a + offset, *src = b + 256 + offset * 3;
    if (offset == 2) {
        // Both ranges straddle an actual page boundary, at different lanes.
        dst = a + boundary - 17;
        src = b + boundary - 13;
    }
    char label[64];
    for (size_t k = 0; k < len; k++)
        src[k] = k * 131;
    /* Check the selected implementation independently of the timed loop. */
    if ((uintptr_t)run_memcpy(dst, src, len) != (uintptr_t)dst || memcmp(dst, src, len))
        abort();
    if ((uintptr_t)run_memmove(dst + 2, dst, len) != (uintptr_t)(dst + 2) ||
        memcmp(dst + 2, src, len))
        abort();
    if ((uintptr_t)run_memmove(dst, dst + 2, len) != (uintptr_t)dst ||
        run_memcmp(dst, src, len) != 0 || memcmp(dst, src, len))
        abort();
    if (len) {
        dst[len - 1] = src[len - 1] == 0 ? 1 : 0;
        if ((run_memcmp(dst, src, len) < 0) != (dst[len - 1] < src[len - 1]) ||
            run_memcmp(dst, src, len) == 0)
            abort();
    }
    if ((uintptr_t)run_memset(dst, 0x1a5, len) != (uintptr_t)dst)
        abort();
    for (size_t k = 0; k < len; k++)
        if (dst[k] != 0xa5)
            abort();
#define BUFFER(name, expr)                                                                         \
    do {                                                                                           \
        snprintf(label, sizeof(label), "%s_%zu_%zu", name, len, offset);                           \
        TIME(label, count, expr);                                                                  \
    } while (0)
    BUFFER("copy", run_memcpy(dst, src, len));
    BUFFER("move_right", run_memmove(dst + 2, dst, len));
    BUFFER("move_left", run_memmove(dst, dst + 2, len));
    BUFFER("fill", run_memset(dst, i, len));
    BUFFER("zero", run_memset(dst, 0, len));
    for (size_t k = 0; k < len; k++)
        if (dst[k])
            abort();
    memcpy(dst, src, len);
    BUFFER("compare", sink = run_memcmp(dst, src, len));
    if (!len)
        return;
    dst[len - 1] ^= 1;
    BUFFER("last", sink = run_memcmp(dst, src, len));
    dst[len - 1] ^= 1;
    dst[0] ^= 1;
    if (count < 500000)
        count = 500000;
    BUFFER("first", sink = run_memcmp(dst, src, len));
#undef BUFFER
}

static void edges(void) {
    static const size_t sizes[] = {32,  63,  64,  65,  127,  128,  129,  255,
                                   256, 257, 384, 512, 1024, 4096, 65536};
    unsigned char *dst = page_start(storage[0]) + 1, *src = page_start(storage[1]) + 259;
    for (size_t j = 0; j < sizeof sizes / sizeof *sizes; ++j) {
        size_t len = sizes[j];
        int count = len < 128 ? 200000 : (int)(33554432 / len);
        buffers(len, 2, count);
        for (size_t k = 0; k < len; ++k)
            src[k] = (unsigned char)(k * 131 + k / 256);
        const size_t gaps[] = {0, 1, 3, 8, 16, 31, 32, 63, 64, 255, len - 1, len};
        size_t gap_count = sizeof gaps / sizeof *gaps;
        for (size_t i = 0; i < gap_count; ++i) {
            size_t gap = gaps[i];
            if (i < gap_count - 2 && gap >= len - 1)
                continue;
            char label[64];
            memcpy(dst, src, len);
            if ((uintptr_t)run_memmove(dst + gap, dst, len) != (uintptr_t)(dst + gap) ||
                memcmp(dst + gap, src, len))
                abort();
            if ((uintptr_t)run_memmove(dst, dst + gap, len) != (uintptr_t)dst ||
                memcmp(dst, src, len))
                abort();
            snprintf(label, sizeof label, "shift_right_%zu_%zu", len, gap);
            // Identical pointers can take constant time even for large buffers.
            int iterations = gap == 0 && count < 500000 ? 500000 : count;
            TIME(label, iterations, run_memmove(dst + gap, dst, len));
            if (gap) {
                memcpy(dst + gap, src, len);
                snprintf(label, sizeof label, "shift_left_%zu_%zu", len, gap);
                TIME(label, count, run_memmove(dst, dst + gap, len));
            }
        }
    }
}

// Repeating a single length trains the branch predictor and reuses exactly
// the same cache lines. Also run a deterministic trace of variable requests.
static uint32_t sample(uint32_t *state) {
    uint32_t x = *state;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    *state = x;
    return x;
}

static void mixed(uint32_t limit, uint32_t state) {
    enum { trace = 2048 };
    struct request {
        uint32_t len, mismatch;
        uint8_t dst, src, gap;
    } requests[trace];
    for (int i = 0; i < trace; i++) {
        struct request *r = &requests[i];
        r->len = 1 + sample(&state) % limit;
        r->mismatch = sample(&state) % r->len;
        r->dst = sample(&state) % 64;
        r->src = sample(&state) % 64;
        r->gap = 1 + sample(&state) % (r->len < 64 ? r->len : 64);
    }

    unsigned char *a = page_start(storage[0]), *b = page_start(storage[1]) + 256;
    unsigned char *different = b + 3 * boundary + 731;
    // Equal bytes would hide incorrect overlap handling. Check each
    // distinct request with a nonuniform source before timing this trace.
    for (size_t i = 0; i < limit + 128; i++)
        b[i] = (unsigned char)(i * 131 + i / 256);
    for (int i = 0; i < trace; i++) {
        struct request r = requests[i];
        unsigned char *dst = a + r.dst, *src = b + r.src;
        run_memcpy(dst, src, r.len);
        if (memcmp(dst, src, r.len))
            abort();
        run_memmove(dst + r.gap, dst, r.len);
        if (memcmp(dst + r.gap, src, r.len))
            abort();
        run_memmove(dst, dst + r.gap, r.len);
        if (memcmp(dst, src, r.len))
            abort();
        run_memset(dst, i, r.len);
        if (dst[0] != (unsigned char)i || dst[r.len - 1] != (unsigned char)i)
            abort();
    }
    memset(a, 0x5a, limit + 128);
    memset(b, 0x5a, limit + 128);
    memset(different - limit, 0x5a, 2 * limit);
    *different = 0x5b;
    for (int i = 0; i < trace; i++) {
        struct request r = requests[i];
        if (run_memcmp(a + r.dst, b + r.src, r.len) != 0 ||
            run_memcmp(a + r.dst, different - r.mismatch, r.len) >= 0)
            abort();
    }

    int count = limit <= 512 ? 524288 : (int)(268435456 / limit);
    char label[64];
#define MIXED(name, expr)                                                                          \
    do {                                                                                           \
        snprintf(label, sizeof label, "mixed_" name "_%u", limit);                                 \
        TIME(label, count, struct request r = requests[i % trace]; expr);                          \
    } while (0)
    MIXED("equal", sink = run_memcmp(a + r.dst, b + r.src, r.len));
    MIXED("unequal", sink = run_memcmp(a + r.dst, different - r.mismatch, r.len));
    MIXED("copy", run_memcpy(a + r.dst, b + r.src, r.len));
    MIXED("disjoint", run_memmove(a + r.dst, b + r.src, r.len));
    MIXED("right", run_memmove(a + r.dst + r.gap, a + r.dst, r.len));
    MIXED("left", run_memmove(a + r.dst, a + r.dst + r.gap, r.len));
    MIXED("fill", run_memset(a + r.dst, i, r.len));
    MIXED("zero", run_memset(a + r.dst, 0, r.len));
    // Start 1..64 bytes short of a page on each side, independently.
    // This samples split loads at many offsets, including one operand
    // crossing a boundary while the other stays within a page.
    if (limit >= 128) {
        a = page_start(storage[0]) + 2 * boundary - 64;
        b = page_start(storage[1]) + 2 * boundary - 64;
        memset(a, 0x5a, limit + 128);
        memset(b, 0x5a, limit + 128);
        for (int i = 0; i < trace; ++i) {
            struct request r = requests[i];
            unsigned char *left = a + r.dst, *right = b + r.src;
            if (run_memcmp(left, right, r.len) != 0)
                abort();
            left[r.mismatch] = 0x80;
            if (run_memcmp(left, right, r.len) <= 0)
                abort();
            left[r.mismatch] = 0x5a;
        }
        MIXED("edge_equal", sink = run_memcmp(a + r.dst, b + r.src, r.len));
        MIXED("edge_copy", run_memcpy(a + r.dst, b + r.src, r.len));
        MIXED("edge_right", run_memmove(a + r.dst + r.gap, a + r.dst, r.len));
        MIXED("edge_left", run_memmove(a + r.dst, a + r.dst + r.gap, r.len));
        MIXED("edge_fill", run_memset(a + r.dst, i, r.len));
        MIXED("edge_zero", run_memset(a + r.dst, 0, r.len));
    }
#undef MIXED
}

#ifndef RUN_BENCH_LIBC
static void floats(void) {
    run_string_t fixed = run_string_from_cstr("%+.6f");
    run_string_t general = run_string_from_cstr("%g");
    run_string_t scientific = run_string_from_cstr("%.16e");
    run_string_t long_fixed = run_string_from_cstr("%.80f");
    static const double numbers[] = {0.0,      -0.0,     1.25,       -3.141592653589793,
                                     0.000011, 999999.5, 1234.56789, -0.625};
    static const double wide[] = {
        5e-324,       -7.01e-302, 3.141592653589793, -1.0018e-107,
        9.8888971e45, -1.22e110,  6.02e23,           1.7976931348623157e308};
    TIME("format_f", 100000, format_float(fixed, numbers[i % 8]));
    TIME("format_g", 100000, format_float(general, numbers[i % 8]));
    TIME("format_e", 50000, format_float(scientific, wide[i % 8]));
    TIME("format_precise", 20000, format_float(long_fixed, numbers[i % 8]));
}

static void map_and_touch(size_t size) {
    volatile unsigned char *p = run_vmem_alloc(size);
    if (!p)
        abort();
    p[0] = 1;
    p[size - 1] = 2;
    run_vmem_free((void *)p, size);
}

static void reserve_and_commit(size_t size, size_t page) {
    volatile unsigned char *p = run_vmem_reserve(size);
    if (!p)
        abort();
    run_vmem_protect((void *)p, page, RUN_VMEM_READWRITE);
    p[page - 1] = 1;
    run_vmem_release((void *)p, page);
    run_vmem_free((void *)p, size);
}

static void virtual_memory(void) {
    size_t page = run_vmem_page_size();
    if (page < 1024 || (page & (page - 1)))
        abort();
    TIME("vm_map_touch_free", 4096, map_and_touch(16 * page));
    TIME("vm_reserve_commit_release", 4096, reserve_and_commit(128 * page, page));
    void *p = run_vmem_alloc(page);
    if (!p)
        abort();
    TIME("vm_protect_pair", 8192, run_vmem_protect(p, page, RUN_VMEM_NONE);
         run_vmem_protect(p, page, RUN_VMEM_READWRITE));
    run_vmem_free(p, page);
}
#endif

int main(int argc, char **argv) {
    if (argc > 1 && !strcmp(argv[1], "--mixed")) {
        uint32_t seed = argc > 2 ? (uint32_t)strtoul(argv[2], NULL, 10) : 1337;
        if (!seed)
            abort();
        for (uint32_t len = 8; len <= 512; len *= 4)
            mixed(len, seed);
        mixed(4096, seed);
        mixed(16384, seed);
        mixed(32768, seed);
        mixed(65536, seed);
        return 0;
    }
    if (argc > 1 && !strcmp(argv[1], "--edges")) {
        edges();
        return 0;
    }
#ifndef RUN_BENCH_LIBC
    if (argc > 1 && !strcmp(argv[1], "--floats")) {
        floats();
        return 0;
    }
#endif
    if (argc > 1 && !strcmp(argv[1], "--kernels")) {
        buffers(8, 0, 300000);
        buffers(31, 1, 300000);
        buffers(256, 0, 50000);
        buffers(4096, 1, 4096);
        buffers(65536, 0, 256);
        return 0;
    }
    if (argc > 1 && !strcmp(argv[1], "--extended")) {
        const size_t sizes[] = {
            0,     1,     2,     3,      4,      5,      6,      7,       8,      9,    15,
            16,    17,    24,    31,     32,     33,     48,     63,      64,     65,   80,
            96,    97,    127,   128,    129,    160,    192,    255,     256,    257,  320,
            383,   384,   385,   448,    512,    1023,   1024,   1025,    4095,   4096, 4097,
            16384, 32768, 65536, 131072, 163840, 196608, 262144, 1048576, 4194304};
        for (size_t i = 0; i < sizeof(sizes) / sizeof(*sizes); ++i) {
            size_t size = sizes[i];
            int iterations = size < 128 ? 400000 : (int)(67108864 / size);
            buffers(size, 0, iterations);
            buffers(size, 1, iterations);
        }
    } else {
        buffers(8, 0, 1000000);
        buffers(31, 1, 1000000);
        buffers(256, 0, 200000);
        buffers(4096, 1, 32768);
        buffers(65536, 0, 2048);
    }
#ifndef RUN_BENCH_LIBC
    TIME("alloc_free_64", 500000, run_gen_free(run_gen_alloc(64)));
    TIME("alloc_free_4096", 250000, run_gen_free(run_gen_alloc(4096)));
    TIME("alloc_free_65536", 16000, run_gen_free(run_gen_alloc(65536)));
    TIME("alloc_free_1048576", 1500, run_gen_free(run_gen_alloc(1048576)));
    virtual_memory();
    TIME("alloc_mix", 300000, size_t size = 16u << (i % 9); uint8_t *ptr = run_gen_alloc(size);
         if (ptr[size - 1]) abort(); ptr[size - 1] = 1; run_gen_free(ptr));
    TIME("alloc_aligned_64", 300000, void *ptr = run_gen_alloc_aligned(160, 64);
         if ((uintptr_t)ptr % 64) abort(); run_gen_free(ptr));
    void *p = run_gen_alloc(64);
    uint64_t gen = run_gen_get(p);
    TIME("generation", 4000000, run_gen_check(p, gen));
    run_gen_free(p);
    if (CPU_COUNT() < 1)
        abort();
    TIME("cpu_count", 100000, sink = CPU_COUNT());
    const char text[] = "A\xc3\xa9\xe2\x82\xac\xf0\x9f\x8c\x8d\xff";
    run_string_t utf8 = run_string_from_parts(text, sizeof(text) - 1);
    TIME("utf8_five", 200000, int64_t pos = 0; int64_t total = 0;
         while (pos < (int64_t)utf8.len) total += run_string_next_codepoint(utf8, &pos);
         if (total != 65 + 0xe9 + 0x20ac + 0x1f30d + 0xfffd) abort(); sink = total);
    char a[1025], b[1025];
    memset(a, 'x', 1024);
    a[1024] = 0;
    memcpy(b, a, sizeof(b));
    run_string_t left = run_string_from_parts(a, 1024), right = run_string_from_parts(b, 1024);
    run_string_t small = run_string_from_parts(a, 16), other = run_string_from_parts(b, 16);
    TIME("c_string_16", 500000, sink = run_string_from_cstr(a + 1008).len);
    TIME("eq_16", 500000, sink = run_string_eq(small, other));
    TIME("concat_32", 200000, free((void *)run_string_concat(small, other).ptr));
    TIME("c_string_1024", 200000, sink = run_string_from_cstr(a).len);
    TIME("eq_1024", 200000, sink = run_string_eq(left, right));
    TIME("concat_2048", 100000, free((void *)run_string_concat(left, right).ptr));
    TIME("bytes_1024", 100000, run_slice_t bytes = run_string_to_bytes(left);
         free((void *)run_string_from_bytes(bytes).ptr); run_slice_free(&bytes));
    int64_t s = run_native_str_from_bytes(a, 1024);
    TIME("native_retain_drop", 500000, run_native_str_retain(s); run_native_str_drop(s));
    TIME("native_concat", 100000, run_native_str_drop(run_native_str_concat(s, s)));
    run_native_str_drop(s);
    int64_t allocs = run_alloc_get_count(), bytes = run_alloc_get_bytes_allocated();
    TIME("slice_1024", 2000, run_slice_t list = run_slice_new(sizeof(int), 0);
         for (int j = 0; j < 1024; j++) run_slice_append(&list, &j);
         sink = *(int *)run_slice_get(&list, 1023); run_slice_free(&list));
    printf("slice_allocs %.1f\nslice_bytes %.1f\n", (run_alloc_get_count() - allocs) / 2000.0,
           (run_alloc_get_bytes_allocated() - bytes) / 2000.0);
    /* Compare the same checked element access plus bulk move on all three
     * revisions. Older revisions have no source-level copy builtin. */
    run_slice_t from = run_slice_new(sizeof(int), 1024), to = run_slice_new(sizeof(int), 1024);
    for (int i = 0; i < 1024; i++) {
        int zero = 0;
        run_slice_append(&from, &i);
        run_slice_append(&to, &zero);
    }
    TIME(
        "slice_transfer_4096", 50000,
        run_memmove(run_slice_get_mut(&to, 0), run_slice_get(&from, 0), from.len * from.elem_size));
    if (*(int *)run_slice_get(&to, 1023) != 1023)
        abort();
    run_slice_free(&from);
    run_slice_free(&to);
    s = run_native_str_from_bytes(a, 1024);
    int64_t ns = run_native_slice_from_string(s);
    run_native_str_drop(s);
    TIME("slice_header_copy", 200000, run_native_slice_drop(run_native_slice_copy(ns, true)));
    run_native_slice_drop(ns);
    enum { entries = 65536 };
    run_map_t *map = run_map_new(8, 8, NULL, NULL);
    TIME("map_insert", entries, int64_t key = i; run_map_set(map, &key, &key));
    TIME("map_get", entries * 16, int64_t key = i % entries; int64_t v;
         if (!run_map_get(map, &key, &v) || v != key) abort(); sink = v);
    TIME("map_update", entries * 8, int64_t key = i % entries; run_map_set(map, &key, &key));
    TIME("map_delete", entries, int64_t key = i; if (!run_map_delete(map, &key)) abort());
    run_map_free(map);
    enum { words = 8192 };
    static char names[words][24];
    static run_string_t keys[words];
    map = run_map_new_typed(sizeof(run_string_t), 8, RUN_MAP_KEY_STRING);
    for (int64_t i = 0; i < words; i++) {
        int n = snprintf(names[i], sizeof names[i], "name.%08x", (unsigned)i);
        keys[i] = run_string_from_parts(names[i], (size_t)n);
        run_map_set(map, &keys[i], &i);
    }
    TIME("map_string_get", words * 64, int64_t out; int index = (i * 101) % words;
         if (!run_map_get(map, &keys[index], &out) || out != index) abort(); sink = out);
    run_map_free(map);
    run_string_t spec = run_string_from_cstr("%d %s %x");
    run_any_t args[] = {run_any_int(123456), run_any_string(run_string_from_cstr("value")),
                        run_any_int(0xfeed)};
    TIME("format", 100000, free((void *)run_fmt_sprintf_args(spec, args, 3).ptr));
    floats();
#endif
    return 0;
}
