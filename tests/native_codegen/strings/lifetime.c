/* Linked to a real native object and an instrumented run_native_string.c.
 * Only allocations made by the native string runtime enter this ledger.
 * Formatting can also return storage owned by the ordinary fmt runtime. */
#include <assert.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

static struct {
    void *ptr;
    size_t size;
} live[256];
static size_t slots, bytes, peak, allocations;

static void *record(void *ptr, size_t size) {
    assert(ptr && slots < sizeof(live) / sizeof(live[0]));
    live[slots].ptr = ptr;
    live[slots++].size = size;
    bytes += size;
    if (peak < bytes)
        peak = bytes;
    ++allocations;
    return ptr;
}

void *probe_malloc(size_t size) {
    return record(malloc(size), size);
}
void *probe_calloc(size_t n, size_t size) {
    return record(calloc(n, size), n * size);
}
void probe_free(void *ptr) {
    for (size_t i = 0; i < slots; ++i) {
        if (live[i].ptr == ptr) {
            bytes -= live[i].size;
            live[i] = live[--slots];
            break;
        }
    }
    free(ptr);
}

extern int64_t run_main__probe(int64_t);
extern int64_t run_main__scalar(int64_t);

int main(void) {
    assert(run_main__scalar(INT64_C(9007199254740992)) == INT64_C(9007199254740993));
    assert(allocations == 0);
    assert(run_main__probe(10) == 8);
    assert(!slots && !bytes && allocations > 0);
    size_t small_peak = peak;
    peak = 0;
    for (int i = 0; i < 3; ++i) {
        assert(run_main__probe(10000) == 9998);
        assert(!slots && !bytes);
    }
    assert(peak == small_peak);
    printf("%zu native string allocations released, peak %zu bytes at both loop counts\n",
           allocations, peak);
}
