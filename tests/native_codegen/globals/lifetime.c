#include "run_native_globals.h"
#include "run_native_value.h"
#include "run_scheduler.h"

#include <stdio.h>
#include <stdlib.h>

static void unused(void *arg) {
    (void)arg;
}

static int64_t init(int64_t key) {
    if (!run_native_globals_begin(key, 1))
        exit(1);
    int64_t obj = run_native_globals_storage(key);
    run_native_object_set(obj, 0, RUN_NATIVE_WORD, 42);
    run_native_globals_publish(key);
    return obj;
}

int main(void) {
    int64_t blocks = run_alloc_get_count() - run_alloc_get_free_count();
    int64_t bytes = run_alloc_get_bytes_allocated() - run_alloc_get_bytes_freed();
    for (int i = 0; i < 256; ++i) {
        int64_t obj = init(1);
        if (run_native_globals_begin(1, 1))
            return 2;
        run_native_globals_leave(1, 1);
        if (run_native_globals_storage(1) != obj || run_native_object_get(obj, 0) != 42)
            return 3;
        run_native_globals_leave(1, 1);
    }
    if (run_alloc_get_count() - run_alloc_get_free_count() != blocks ||
        run_alloc_get_bytes_allocated() - run_alloc_get_bytes_freed() != bytes)
        return 4;

    /* No current G here. Even one queued peer keeps storage live. */
    run_scheduler_init();
    int64_t obj = init(2);
    run_spawn(unused, NULL);
    run_native_globals_leave(2, 1);
    if (run_native_globals_storage(2) != obj || run_native_object_get(obj, 0) != 42)
        return 5;
    puts("balanced retained");
    return 0;
}
