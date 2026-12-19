#ifndef RUN_NATIVE_OS_H
#define RUN_NATIVE_OS_H

#include <stdint.h>

/* Private word ABI. Inputs borrow, managed results transfer one owner.
 * os.args uses run_native_slice_args; os.exit and os.monotonicMillis
 * already have the word ABI. */
int64_t run_native_os_read_file(int64_t path);
int64_t run_native_os_write_file(int64_t path, int64_t bytes);
int64_t run_native_os_write_string(int64_t path, int64_t text);
int64_t run_native_os_fill_random(int64_t bytes);
int64_t run_native_os_is_file(int64_t path);
int64_t run_native_os_read_dir_file_names(int64_t path);
int64_t run_native_os_read_dir_directory_names(int64_t path);
int64_t run_native_os_stat(int64_t path);
int64_t run_native_os_lstat(int64_t path);
int64_t run_native_os_read_dir(int64_t path);
int64_t run_native_os_cwd(void);
int64_t run_native_os_mkdir(int64_t path);
int64_t run_native_os_remove(int64_t path);
int64_t run_native_os_write_temp_file(int64_t text);
int64_t run_native_os_require_distinct_files(int64_t left, int64_t right);
int64_t run_native_os_cache_native_input(int64_t text, int64_t assembly);
int64_t run_native_os_require_outside_cache(int64_t path);

int64_t run_native_exec_owned_command(int64_t name);
int64_t run_native_exec_find_path(int64_t name);
void run_native_exec_cmd_add_arg(int64_t cmd, int64_t arg);
void run_native_exec_cmd_set_dir(int64_t cmd, int64_t dir);
void run_native_exec_cmd_set_env(int64_t cmd, int64_t env);
int64_t run_native_exec_cmd_run(int64_t cmd);
int64_t run_native_exec_cmd_start(int64_t cmd);
int64_t run_native_exec_cmd_wait(int64_t cmd);
int64_t run_native_exec_cmd_output(int64_t cmd);
int64_t run_native_exec_cmd_combined_output(int64_t cmd);
int64_t run_native_exec_cmd_stdin_pipe(int64_t cmd);
int64_t run_native_exec_cmd_stdout_pipe(int64_t cmd);
int64_t run_native_exec_cmd_stderr_pipe(int64_t cmd);
int64_t run_native_exec_cmd_state(int64_t cmd);
int64_t run_native_exec_cmd_exit_status(int64_t cmd);
void run_native_exec_cmd_free(int64_t cmd);

#endif
