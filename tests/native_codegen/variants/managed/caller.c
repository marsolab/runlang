#include "run_alloc.h"

#include <stdint.h>
#include <stdio.h>

extern int64_t run_main__probe(int64_t count);

int main(void) {
    int64_t blocks = run_alloc_get_count() - run_alloc_get_free_count();
    int64_t bytes = run_alloc_get_bytes_allocated() - run_alloc_get_bytes_freed();
    for (int i = 0; i < 3; ++i) {
        // Each group returns len("input: error"), 0, len("hello") and 7.
        if (run_main__probe(4096) != (12 + 0 + 5 + 7) * 1024)
            return 1;
        if (run_alloc_get_count() - run_alloc_get_free_count() != blocks ||
            run_alloc_get_bytes_allocated() - run_alloc_get_bytes_freed() != bytes) {
            fprintf(stderr, "unbalanced Run allocations after tagged return\n");
            return 2;
        }
    }
    return 0;
}
