#include "bench_common.h"
#include "run_memory.h"

#include <string.h>

static void measure(size_t count, int iterations, const char *const names[4]) {
    uint8_t src[4096 + 3], dst[4096 + 3];
    for (size_t i = 0; i < sizeof(src); i++)
        src[i] = (uint8_t)(i * 131);
    struct timespec start, end;

    clock_gettime(CLOCK_MONOTONIC, &start);
    for (int i = 0; i < iterations; i++)
        run_memcpy(dst + 1, src + 3, count);
    clock_gettime(CLOCK_MONOTONIC, &end);
    bench_print_json(names[0], iterations, timespec_diff_ns(&start, &end) / iterations);

    // A right shift by two bytes forces the overlapping, backwards path.
    clock_gettime(CLOCK_MONOTONIC, &start);
    for (int i = 0; i < iterations; i++)
        run_memmove(dst + 3, dst + 1, count);
    clock_gettime(CLOCK_MONOTONIC, &end);
    bench_print_json(names[1], iterations, timespec_diff_ns(&start, &end) / iterations);

    clock_gettime(CLOCK_MONOTONIC, &start);
    for (int i = 0; i < iterations; i++)
        run_memset(dst + 1, i, count);
    clock_gettime(CLOCK_MONOTONIC, &end);
    bench_print_json(names[2], iterations, timespec_diff_ns(&start, &end) / iterations);

    // Equal inputs ensure every byte participates in the comparison.
    memcpy(dst + 1, src + 3, count);
    volatile int result;
    clock_gettime(CLOCK_MONOTONIC, &start);
    for (int i = 0; i < iterations; i++)
        result = run_memcmp(dst + 1, src + 3, count);
    clock_gettime(CLOCK_MONOTONIC, &end);
    (void)result;
    bench_print_json(names[3], iterations, timespec_diff_ns(&start, &end) / iterations);
}

void bench_memory(void) {
    const char *small[] = {"memcpy_31", "memmove_backward_31", "memset_31", "memcmp_equal_31"};
    const char *large[] = {"memcpy_4096", "memmove_backward_4096", "memset_4096",
                           "memcmp_equal_4096"};
    measure(31, 1000000, small);
    measure(4096, 32768, large);
}
