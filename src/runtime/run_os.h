#ifndef RUN_OS_H
#define RUN_OS_H

#include "run_slice.h"
#include "run_string.h"

/* Shared with generated C for !void and ![]T. All Run slices have one ABI. */
typedef struct {
    bool is_error;
    run_string_t error_msg;
} run_err_void;

typedef struct {
    bool is_error;
    run_string_t error_msg;
    run_slice_t value;
} run_err_run_slice_t;

typedef struct {
    bool is_error;
    run_string_t error_msg;
    run_string_t value;
} run_err_run_string_t;

void run_os_init_args(int argc, char **argv);
run_slice_t run_os_args(void);
run_err_void run_os_fill_random(run_slice_t buf);
_Noreturn void run_os_exit(int64_t status);
run_err_run_slice_t run_os_read_file(run_string_t path);
run_err_void run_os_write_file(run_string_t path, run_slice_t data);
run_err_void run_os_write_string(run_string_t path, run_string_t data);

bool run_os_is_file(run_string_t path);
/* Bytewise sorted basenames of regular files, excluding symlinks. */
run_err_run_slice_t run_os_read_dir_file_names(run_string_t path);
run_err_run_slice_t run_os_read_dir_directory_names(run_string_t path);
run_err_run_string_t run_os_cwd(void);
run_err_void run_os_mkdir(run_string_t path);
int64_t run_os_monotonic_millis(void);
run_err_run_string_t run_os_cache_native_input(run_string_t content, bool assembly);
run_err_void run_os_require_outside_cache(run_string_t path);
/* Write all bytes to a unique temporary file and return its path. */
run_err_run_string_t run_os_write_temp_file(run_string_t data);
run_err_void run_os_remove(run_string_t path);
/* Accept existing regular files or new names under existing directories. */
run_err_void run_os_require_distinct_files(run_string_t a, run_string_t b);

#endif
