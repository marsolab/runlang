#include "../run_exec.h"
#include "../run_host_exec.h"
#include "test_framework.h"

#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include <io.h>
#include <wchar.h>
#else
#include <unistd.h>
#endif

// Re-exec this binary so the tests need no installed shell, PATH entry
// or external fixture. The child never starts the scheduler.
static const char quoted[] = "a b\\\"c\\\\";
static const char *program;

int run_process_probe(int argc, char **argv) {
    if (argc != 5 || strcmp(argv[3], quoted) != 0 || argv[4][0] != 0)
        return 30;
    if (strcmp(argv[2], "environment") == 0) {
#ifdef _WIN32
        wchar_t value[64];
        if (!GetEnvironmentVariableW(L"RUN_CHILD", value, 64) ||
            wcscmp(value, L"\u03bb=\u266b") != 0)
            return 31;
#else
        const char *value = getenv("RUN_CHILD");
        if (!value || strcmp(value, "\u03bb=\u266b") != 0)
            return 31;
#endif
        if (!getenv("A_FIRST") || !getenv("Z_LAST"))
            return 32;
        fputs("stdout", stdout);
        fflush(stdout);
        fputs("stderr", stderr);
        return 0;
    }
    if (strcmp(argv[2], "streams") == 0) {
        if (getchar() != 'X' || getchar() != EOF)
            return 33;
        putchar('Y');
        fputc('Z', stderr);
        return 0;
    }
    if (strcmp(argv[2], "large") == 0) {
        for (int i = 0; i < 131073; ++i)
            putchar('a' + i % 26);
        return 23;
    }
    return 34;
}

#ifdef RUN_HAS_EXEC
static run_exec_cmd_t *probe(const char *mode) {
    run_exec_cmd_t *cmd = run_exec_command(run_string_from_cstr(program));
    run_string_t args[] = {run_string_from_cstr("--run-process-probe"), run_string_from_cstr(mode),
                           run_string_from_cstr(quoted), run_string_from_cstr("")};
    run_exec_add_args(cmd, args, 4);
    return cmd;
}

static void test_process_environment_and_combined_output(void) {
    run_exec_cmd_t *cmd = probe("environment");
    run_string_t env[] = {run_string_from_cstr("Z_LAST=z"),
                          run_string_from_cstr("RUN_CHILD=\u03bb=\u266b"),
                          run_string_from_cstr("A_FIRST=a")};
    run_exec_set_env(cmd, env, 3);
    run_error_t error = RUN_OK;
    run_slice_t data = run_exec_combined_output(cmd, &error);
    run_exec_process_state_t state = run_exec_process_state(cmd);
    RUN_ASSERT_EQ(state.exit_code, 0);
    RUN_ASSERT(!error.is_error && state.success && state.pid > 0);
    RUN_ASSERT_EQ(data.len, 12);
    RUN_ASSERT(!memcmp(data.ptr, "stdoutstderr", 12));
    run_slice_drop(&data);
    RUN_ASSERT(run_exec_start(cmd).is_error);
    RUN_ASSERT(run_exec_wait(cmd).is_error);
    run_exec_free(cmd);
}

static void close_descriptor(int fd) {
#ifdef _WIN32
    _close(fd);
#else
    close(fd);
#endif
}

static void test_process_streams(void) {
    run_exec_cmd_t *cmd = probe("streams");
    run_error_t error = RUN_OK;
    int input = (int)run_exec_stdin_pipe(cmd, &error);
    RUN_ASSERT(!error.is_error && input >= 0);
    int output = (int)run_exec_stdout_pipe(cmd, &error);
    RUN_ASSERT(!error.is_error && output >= 0);
    int errors = (int)run_exec_stderr_pipe(cmd, &error);
    RUN_ASSERT(!error.is_error && errors >= 0);
    RUN_ASSERT(!run_exec_start(cmd).is_error);
    RUN_ASSERT_EQ(run_fd_write(input, "X", 1), 1);
    close_descriptor(input);
    RUN_ASSERT(!run_exec_wait(cmd).is_error);
    char byte;
    RUN_ASSERT_EQ(run_fd_read(output, &byte, 1), 1);
    RUN_ASSERT_EQ(byte, 'Y');
    RUN_ASSERT_EQ(run_fd_read(output, &byte, 1), 0);
    RUN_ASSERT_EQ(run_fd_read(errors, &byte, 1), 1);
    RUN_ASSERT_EQ(byte, 'Z');
    RUN_ASSERT_EQ(run_fd_read(errors, &byte, 1), 0);
    close_descriptor(output);
    close_descriptor(errors);
    run_exec_free(cmd);
}

static void test_process_large_output_and_error(void) {
    run_exec_cmd_t *cmd = probe("large");
    run_error_t error = RUN_OK;
    run_slice_t data = run_exec_output(cmd, &error);
    run_exec_process_state_t state = run_exec_process_state(cmd);
    RUN_ASSERT(error.is_error && !state.success);
    RUN_ASSERT_EQ(state.exit_code, 23);
    RUN_ASSERT_EQ(data.len, 131073);
    for (int i = 0; i < 131073; ++i)
        RUN_ASSERT_EQ(((char *)data.ptr)[i], 'a' + i % 26);
    run_slice_drop(&data);
    run_exec_free(cmd);
}

static void test_process_look_path(void) {
    run_error_t error = RUN_OK;
    run_string_t path = run_exec_look_path(run_string_from_cstr(program), &error);
    RUN_ASSERT(!error.is_error && path.len > 0);
    free((void *)path.ptr);
    path = run_exec_look_path(run_string_from_cstr("___run_no_executable_06e30c___"), &error);
    RUN_ASSERT(error.is_error && !path.len);
}

static void test_process_failed_start(void) {
    run_exec_cmd_t *cmd = run_exec_command(run_string_from_cstr("___run_no_executable_06e30c___"));
    run_error_t error = RUN_OK;
    run_slice_t output = run_exec_combined_output(cmd, &error);
    RUN_ASSERT(error.is_error && !output.ptr);
    RUN_ASSERT(run_exec_wait(cmd).is_error);
    run_exec_free(cmd);
}
#endif

void run_test_process(const char *path) {
    program = path;
#ifdef RUN_HAS_EXEC
    printf("\n=== process ===\n");
    RUN_TEST(test_process_environment_and_combined_output);
    RUN_TEST(test_process_streams);
    RUN_TEST(test_process_large_output_and_error);
    RUN_TEST(test_process_look_path);
    RUN_TEST(test_process_failed_start);
#endif
}
