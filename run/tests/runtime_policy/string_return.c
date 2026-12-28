#include "run_owner.h"
#include <assert.h>

// Observe the generated translation unit at the ABI boundary. A fresh
// dynamic result can pass through both returns with a single final drop.
static int concatenations, copies, drops;

static run_string_t counted_concat(run_string_t a, run_string_t b) {
    ++concatenations;
    return run_string_concat(a, b);
}

static run_string_t counted_copy(run_string_t value) {
    copies += value.managed;
    return run_owner_string_copy(value);
}

static void counted_drop(run_string_t *value) {
    drops += value->managed;
    run_owner_string_drop(value);
}

#define run_string_concat counted_concat
#define run_owner_string_copy counted_copy
#define run_owner_string_drop counted_drop
#include "string_return.inc"

int main(void) {
    for (int i = 1; i <= 4096; ++i) {
        assert(run_main__width() == 4 + 'c');
        assert(concatenations == i);
        assert(copies == 0);
        assert(drops == i);
    }
    return 0;
}
