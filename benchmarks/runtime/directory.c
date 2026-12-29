// Measure directory enumeration with both public result layouts. Verify order
// and ownership outside the timed interval, using the same on-disk fixture.
#include "run_native_os.h"
#include "run_native_slice.h"
#include "run_native_string.h"
#include "run_native_value.h"
#include "run_os.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint64_t nanos(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static void check_name(int index, const char *name, size_t length) {
    char expected[80];
    int n = snprintf(expected, sizeof(expected), "run-file-%05d-%02d.run", index, index % 97);
    if (length != (size_t)n || memcmp(name, expected, length))
        abort();
}

int main(int argc, char **argv) {
    if (argc != 3)
        return 2;
    int count = atoi(argv[2]);
    int rounds = count >= 1000 ? 16 : 80;
    run_string_t path = run_string_from_cstr(argv[1]);
    int64_t handle = run_native_str_from_bytes(path.ptr, path.len);
    uint64_t names = 0, entries = 0;
    for (int round = 0; round <= rounds; ++round) {
        uint64_t start = nanos();
        run_err_run_slice_t result = run_os_read_dir_file_names(path);
        if (round)
            names += nanos() - start;
        if (result.is_error || result.value.len != (size_t)count)
            abort();
        run_string_t *list = result.value.ptr;
        for (int i = 0; i < count; ++i) {
            check_name(i, list[i].ptr, list[i].len);
            free((void *)list[i].ptr);
        }
        run_slice_drop(&result.value);
        start = nanos();
        int64_t tagged = run_native_os_read_dir(handle);
        if (round)
            entries += nanos() - start;
        if (run_native_object_get(tagged, 0))
            abort();
        int64_t objects = run_native_object_get(tagged, 1);
        if (run_native_slice_len(objects) != count)
            abort();
        for (int i = 0; i < count; ++i) {
            int64_t entry = run_native_slice_get(objects, i);
            int64_t text = run_native_object_get(entry, 0);
            check_name(i, run_native_str_bytes(text), (size_t)run_native_str_len(text));
        }
        run_native_object_drop(tagged);
    }
    run_native_str_drop(handle);
    printf("dir_names_%d %.5f\ndir_entries_%d %.5f\n", count, (double)names / rounds, count,
           (double)entries / rounds);
}
