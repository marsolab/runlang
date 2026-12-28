#include <stdio.h>
#include <stdlib.h>

// A client with its own initializer must replace the archive's weak default.
static int initialized;
void run_init_globals(void) { initialized = 42; }
void run_main__main(void) {
    if (initialized != 42) abort();
    puts("initialized");
    fflush(stdout);
}
