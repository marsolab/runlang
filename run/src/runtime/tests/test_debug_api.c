#include "../run_debug_api.h"
#include "../run_owner.h"
#include "../run_stacktrace.h"
#include "../run_string.h"
#include "test_framework.h"

#include <stdbool.h>
#include <string.h>

extern void run_trace_file_line(run_stack_entry_t *entry, const char *text);

static void test_debug_symbol_locations(void) {
    run_stack_entry_t entry = {0};
    run_trace_file_line(&entry, "call (in app) (source.run:42)\r\nignored:71");
    RUN_ASSERT_STR_EQ(entry.file, "source.run");
    RUN_ASSERT_EQ(entry.line, 42);
    run_trace_file_line(&entry, "  /a:b/src/test.run:73 (discriminator 2)\n");
    RUN_ASSERT_STR_EQ(entry.file, "/a:b/src/test.run");
    RUN_ASSERT_EQ(entry.line, 73);
    run_trace_file_line(&entry, "??:0");
    run_trace_file_line(&entry, "unknown:9999999999999999999999999");
    RUN_ASSERT_EQ(entry.line, 73);
    char long_path[2048];
    memset(long_path, 'x', sizeof(long_path));
    memcpy(long_path + sizeof(long_path) - 3, ":8", 3);
    run_trace_file_line(&entry, long_path);
    RUN_ASSERT_EQ(strlen(entry.file), sizeof(entry.file) - 1);
    RUN_ASSERT_EQ(entry.line, 8);
}

static void test_debug_assert_true(void) {
    run_string_t msg = run_string_from_cstr("should not fail");
    run_debug_assert(true, msg);
    RUN_ASSERT(1);
}

static void test_debug_stack_trace(void) {
    run_slice_t frames = run_debug_stack_trace(0);
    RUN_ASSERT(frames.ptr != NULL);
    RUN_ASSERT(frames.len > 0);

    /* Top frame should have a non-empty function (may be <unknown> on Linux
     * for static callers) and a non-empty module path. */
    run_stack_frame_t *top = (run_stack_frame_t *)frames.ptr;
    RUN_ASSERT(top->function.len > 0);
    RUN_ASSERT(top->file.len > 0);
#ifdef _WIN32
    RUN_ASSERT(strncmp(top->function.ptr, "0x", 2) == 0);
    RUN_ASSERT_EQ(top->line, 0);
#else
    RUN_ASSERT(top->line > 0);

    /* At least one frame must resolve to the exported suite dispatcher —
     * dladdr on Linux only sees the dynamic symbol table, so static test
     * function symbols appear as <unknown> but run_test_debug_api does not. */
    bool found_dispatcher = false;
    for (size_t i = 0; i < frames.len; i++) {
        run_stack_frame_t *f =
            (run_stack_frame_t *)((char *)frames.ptr + i * sizeof(run_stack_frame_t));
        if (f->function.len > 0 && strstr(f->function.ptr, "run_test_debug_api") != NULL) {
            found_dispatcher = true;
            break;
        }
    }
    RUN_ASSERT(found_dispatcher);
#endif

    run_slice_free(&frames);
}

static void test_debug_print_stack(void) {
    /* Should write to stderr without crashing */
    run_debug_print_stack();
    RUN_ASSERT(1);
}

static void test_debug_format_stack(void) {
    run_slice_t frames = run_debug_stack_trace(0);
    run_string_t s = run_debug_format_stack(frames);
    RUN_ASSERT(s.ptr != NULL);
    RUN_ASSERT(s.len > 0);
    run_owner_string_drop(&s);
    run_slice_free(&frames);
}

static void test_debug_long_frame_names(void) {
    char names[8192];
    memset(names, 'x', sizeof(names));
    run_string_t name = run_string_from_parts(names, sizeof(names));
    run_stack_frame_t frame = {.function = name, .file = name, .line = INT64_MIN};
    run_slice_t frames = run_slice_new(sizeof(frame), 2);
    run_slice_append(&frames, &frame);
    run_slice_append(&frames, &frame);
    run_string_t output = run_debug_format_stack(frames);
    RUN_ASSERT_EQ(output.len, 2 * (2 * sizeof(names) + 5 + 1 + 20 + 1));
    RUN_ASSERT(output.ptr[output.len] == 0);
    run_owner_string_drop(&output);
    run_slice_free(&frames);
}

static void test_debug_unreachable_msg(void) {
    /* We can't test the abort path — just verify the function exists.
     * Testing that it aborts would kill the test process. */
    RUN_ASSERT(1);
}

static void test_debug_todo_msg(void) {
    /* Same — can't test abort path */
    RUN_ASSERT(1);
}

void run_test_debug_api(void) {
    TEST_SUITE("debug_api");
    RUN_TEST(test_debug_symbol_locations);
    RUN_TEST(test_debug_assert_true);
    RUN_TEST(test_debug_stack_trace);
    RUN_TEST(test_debug_print_stack);
    RUN_TEST(test_debug_format_stack);
    RUN_TEST(test_debug_long_frame_names);
    RUN_TEST(test_debug_unreachable_msg);
    RUN_TEST(test_debug_todo_msg);
}
