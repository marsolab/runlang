#include "run_host_exec.h"
#include "run_host_os.h"
#include "run_native_os.h"
#include "run_native_slice.h"
#include "run_native_string.h"
#include "run_native_value.h"
#include "run_owner.h"
#include "test_framework.h"

#ifndef _WIN32
#include <fcntl.h>
#endif

static void test_owned_environment_value(void) {
    // The test runner sets this before starting the runtime. Each lookup must
    // survive freeing the other result without invalidating the environment.
    const char *name = "RUN_MAXPROCS";
    const char *original = getenv(name);
    RUN_ASSERT(original);
    run_string_t key = run_string_from_cstr(name);
    run_err_run_string_t a = run_os_lookup_env(key);
    run_err_run_string_t b = run_os_lookup_env(key);
    RUN_ASSERT(!a.is_error && !b.is_error);
    RUN_ASSERT(a.value.ptr != original && b.value.ptr != original && a.value.ptr != b.value.ptr);
    RUN_ASSERT_STR_EQ(a.value.ptr, original);
    run_owner_string_drop(&a.value);
    RUN_ASSERT_STR_EQ(b.value.ptr, original);
    run_owner_string_drop(&b.value);
    RUN_ASSERT_STR_EQ(getenv(name), original);

    int64_t native_key = run_native_str_from_bytes(name, strlen(name));
    int64_t result = run_native_sys_getenv(native_key);
    run_native_str_drop(native_key);
    RUN_ASSERT_EQ(run_native_object_get(result, 0), 1);
    int64_t text = run_native_object_get(result, 1);
    RUN_ASSERT_EQ(run_native_str_len(text), strlen(original));
    RUN_ASSERT(!memcmp(run_native_str_bytes(text), original, strlen(original)));
    run_native_object_drop(result);

    result = run_native_sys_getenv(0);
    RUN_ASSERT_EQ(run_native_object_get(result, 0), 0);
    run_native_object_drop(result);
}

static size_t record_width;

static int compare_records(const void *a, const void *b) {
    return memcmp(a, b, record_width);
}

static void test_entry_order(void) {
    const size_t widths[] = {1, 4, 7, 8, 12, 16, 24, 25};
    const size_t counts[] = {1, 2, 7, 8, 9, 31, 127, 256, 1025};
    unsigned char *records = malloc(1025 * 25 + 2);
    unsigned char *expected = malloc(1025 * 25 + 2);
    RUN_ASSERT(records && expected);
    uint32_t state = 17;
    run_sort_entries(NULL, 0, 0, NULL);
    for (size_t w = 0; w < sizeof(widths) / sizeof(*widths); w++) {
        record_width = widths[w];
        for (size_t n = 0; n < sizeof(counts) / sizeof(*counts); n++) {
            size_t bytes = counts[n] * record_width;
            for (int kind = 0; kind < 4; kind++) {
                records[0] = 0xab;
                records[bytes + 1] = 0xcd;
                for (size_t i = 0; i < bytes; i++) {
                    state = state * 1664525u + 1013904223u;
                    unsigned char rank = (unsigned char)(i / record_width * 255 / counts[n]);
                    records[1 + i] = kind == 0   ? rank
                                     : kind == 1 ? 255 - rank
                                     : kind == 2 ? 3
                                                 : state >> 24;
                }
                memcpy(expected, records, bytes + 2);
                qsort(expected + 1, counts[n], record_width, compare_records);
                run_sort_entries(records + 1, counts[n], record_width, compare_records);
                RUN_ASSERT(memcmp(expected, records, bytes + 2) == 0);
            }
        }
    }
    free(expected);
    free(records);
}

#ifndef _WIN32
static void test_directory_types(void) {
    char dir[] = "/tmp/run-directory-XXXXXX";
    RUN_ASSERT(mkdtemp(dir));
    int fd = open(dir, O_RDONLY | O_DIRECTORY);
    RUN_ASSERT(fd >= 0);
    const char *names[] = {"a", "a1", "b", "broken", "dir", "link", "pipe"};
    int kinds[] = {REGULAR, REGULAR, REGULAR, SYMBOLIC_LINK, DIRECTORY, SYMBOLIC_LINK, PIPE_FILE};
    for (int i = 2; i >= 0; --i) {
        int file = openat(fd, names[i], O_WRONLY | O_CREAT | O_EXCL, 0600);
        RUN_ASSERT(file >= 0);
        RUN_ASSERT_EQ(close(file), 0);
    }
    RUN_ASSERT_EQ(mkdirat(fd, "dir", 0700), 0);
    RUN_ASSERT_EQ(symlinkat("absent", fd, "broken"), 0);
    RUN_ASSERT_EQ(symlinkat("dir", fd, "link"), 0);
    RUN_ASSERT_EQ(mkfifoat(fd, "pipe", 0600), 0);

    run_string_t path = run_string_from_cstr(dir);
    run_err_run_slice_t files = run_os_read_dir_file_names(path);
    run_err_run_slice_t dirs = run_os_read_dir_directory_names(path);
    RUN_ASSERT(!files.is_error && !dirs.is_error);
    RUN_ASSERT_EQ(files.value.len, 3);
    RUN_ASSERT_EQ(dirs.value.len, 1);
    for (size_t i = 0; i < files.value.len; ++i) {
        run_string_t file = ((run_string_t *)files.value.ptr)[i];
        RUN_ASSERT_STR_EQ(file.ptr, names[i]);
        free((void *)file.ptr);
    }
    run_string_t only = ((run_string_t *)dirs.value.ptr)[0];
    RUN_ASSERT_STR_EQ(only.ptr, "dir");
    free((void *)only.ptr);
    run_slice_drop(&files.value);
    run_slice_drop(&dirs.value);

    int64_t root = run_native_str_from_bytes(path.ptr, path.len);
    int64_t result = run_native_os_read_dir(root);
    run_native_str_drop(root);
    RUN_ASSERT_EQ(run_native_object_get(result, 0), 0);
    int64_t entries = run_native_object_get(result, 1);
    RUN_ASSERT_EQ(run_native_slice_len(entries), 7);
    for (int i = 0; i < 7; ++i) {
        int64_t entry = run_native_slice_get(entries, i);
        int64_t name = run_native_object_get(entry, 0);
        RUN_ASSERT_EQ(run_native_str_len(name), strlen(names[i]));
        RUN_ASSERT(!memcmp(run_native_str_bytes(name), names[i], strlen(names[i])));
        RUN_ASSERT_EQ(run_native_object_get(entry, 1), kinds[i] == DIRECTORY);
        RUN_ASSERT_EQ(run_native_object_get(run_native_object_get(entry, 2), 0), kinds[i]);
        run_native_object_drop(entry);
        RUN_ASSERT_EQ(unlinkat(fd, names[i], kinds[i] == DIRECTORY ? AT_REMOVEDIR : 0), 0);
    }
    run_native_object_drop(result);
    RUN_ASSERT_EQ(close(fd), 0);
    RUN_ASSERT_EQ(rmdir(dir), 0);
}
#endif

void run_test_files(void) {
    printf("\n=== files ===\n");
    RUN_TEST(test_owned_environment_value);
    RUN_TEST(test_entry_order);
#ifndef _WIN32
    RUN_TEST(test_directory_types);
#endif
}
