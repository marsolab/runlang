#undef NDEBUG
#include "run_alloc.h"
#include <assert.h>
#include <stdint.h>

extern int64_t run_main__replace(int64_t);

int main(void) {
    int64_t blocks = run_alloc_get_count() - run_alloc_get_free_count();
    int64_t bytes = run_alloc_get_bytes_allocated() - run_alloc_get_bytes_freed();
    for (int i = 0; i < 3; ++i) {
        assert(run_main__replace(1) == 286);
        assert(run_main__replace(128) == 286);
        assert(run_alloc_get_count() - run_alloc_get_free_count() == blocks);
        assert(run_alloc_get_bytes_allocated() - run_alloc_get_bytes_freed() == bytes);
    }
    return 0;
}
