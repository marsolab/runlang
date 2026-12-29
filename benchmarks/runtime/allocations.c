// Link the unmodified Run program as an object and record changes in the
// generational allocator across its entry point. This run is never timed.
#include "run_runtime.h"

#include <inttypes.h>
#include <stdio.h>

#ifdef RUN_TRACE_HEAP
#include "heap.h"
#endif

extern void run_main__main(void);

static void measure(void *unused) {
    (void)unused;
    int64_t count = run_alloc_get_count(), freed = run_alloc_get_free_count();
    int64_t bytes = run_alloc_get_bytes_allocated(), released = run_alloc_get_bytes_freed();
#ifdef RUN_TRACE_HEAP
    recording = 1;
#endif
    run_main__main();
#ifdef RUN_TRACE_HEAP
    recording = 0;
    print_heap();
#endif
    printf("allocs %" PRId64 "\nfrees %" PRId64 "\nbytes %" PRId64 "\nreleased %" PRId64 "\n",
           run_alloc_get_count() - count, run_alloc_get_free_count() - freed,
           run_alloc_get_bytes_allocated() - bytes, run_alloc_get_bytes_freed() - released);
}

int main(int argc, char **argv) {
    run_os_init_args(argc, argv);
    run_scheduler_init();
    run_spawn(measure, NULL);
    run_scheduler_run();
    return 0;
}
