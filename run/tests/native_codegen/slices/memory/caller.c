#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>

#include "run_alloc.h"

#if defined(_WIN32)
#include <windows.h>
#include <psapi.h>
#elif !defined(__wasi__)
#include <sys/resource.h>
#endif

extern int64_t run_main__probe(int64_t count);

static uint64_t high_water_bytes(void) {
#if defined(__wasi__)
    return (uint64_t)__builtin_wasm_memory_size(0) * 65536;
#elif defined(_WIN32)
    PROCESS_MEMORY_COUNTERS usage;
    if (!GetProcessMemoryInfo(GetCurrentProcess(), &usage, sizeof(usage)))
        return 0;
    return usage.PeakWorkingSetSize;
#else
    struct rusage usage;
    if (getrusage(RUSAGE_SELF, &usage))
        return 0;
#if defined(__APPLE__)
    return (uint64_t)usage.ru_maxrss;
#else
    return (uint64_t)usage.ru_maxrss * 1024;
#endif
#endif
}

static int check_calls(int64_t n) {
    int64_t blocks = run_alloc_get_count() - run_alloc_get_free_count();
    int64_t bytes = run_alloc_get_bytes_allocated() - run_alloc_get_bytes_freed();
    /* UTF-8 "slice λ!" occupies 9 bytes. */
    if (run_main__probe(n) != n * (n - 1) / 2 + n * 9) {
        fprintf(stderr, "wrong sum for %" PRId64 " iterations\n", n);
        return 1;
    }
    if (run_alloc_get_count() - run_alloc_get_free_count() != blocks ||
        run_alloc_get_bytes_allocated() - run_alloc_get_bytes_freed() != bytes) {
        fprintf(stderr, "slice probe leaked Run allocations\n");
        return 1;
    }
    return 0;
}

int main(void) {
    if (check_calls(128))
        return 1;
    uint64_t warm = high_water_bytes();
    if (!warm)
        return 2;
    /* Each batch requests 128 MiB of backing storage cumulatively.
       Keep process high-water growth after warm-up within 16 MiB. */
    for (int i = 0; i < 3; ++i) {
        if (check_calls(8192))
            return 1;
        uint64_t peak = high_water_bytes();
        if (!peak || peak > warm + 16 * 1024 * 1024) {
            fprintf(stderr, "memory high-water grew from %" PRIu64 " to %" PRIu64 "\n", warm, peak);
            return 3;
        }
    }
    printf("balanced after 3 x 8192 iterations\n");
    return 0;
}
