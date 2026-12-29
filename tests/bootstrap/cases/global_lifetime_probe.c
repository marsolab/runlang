/* Call the generated entry point without run_user_main's immediate process exit.
 * Keep the scheduler alive so an outstanding Run peer can finish its read. */
#include "global_lifetime_generated.c"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void invoke(void *arg) {
    const char *mode = arg;
    int64_t live = run_alloc_get_count() - run_alloc_get_free_count();
    run_main__main();
    if (strcmp(mode, "unjoined") == 0 || strcmp(mode, "host-unjoined") == 0) {
        if (!g_gate) {
            fputs("main destroyed the peer's gate\n", stderr);
            exit(1);
        }
        f_releasePeer();
    } else if (run_alloc_get_count() - run_alloc_get_free_count() != live) {
        fputs("main retained allocations after quiescence\n", stderr);
        exit(1);
    }
}

int main(int argc, char **argv) {
    run_os_init_args(argc, argv);
    run_scheduler_init();
    if (strncmp(argv[1], "host", 4) == 0)
        invoke(argv[1]);
    else
        run_spawn(invoke, argv[1]);
    run_scheduler_run();
    return 0;
}
