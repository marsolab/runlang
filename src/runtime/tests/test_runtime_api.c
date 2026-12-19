#include "../run_alloc.h"
#include "../run_runtime_api.h"
#include "../run_owner.h"
#include "test_framework.h"

#include <string.h>

static void test_runtime_num_cpu(void) {
    int64_t n = run_runtime_num_cpu();
    RUN_ASSERT(n >= 1);
    RUN_ASSERT_EQ(run_runtime_policy_normalize_cpu_count(INT64_MIN), 1);
    RUN_ASSERT_EQ(run_runtime_policy_normalize_cpu_count(-1), 1);
    RUN_ASSERT_EQ(run_runtime_policy_normalize_cpu_count(0), 1);
    RUN_ASSERT_EQ(run_runtime_policy_normalize_cpu_count(1), 1);
    RUN_ASSERT_EQ(run_runtime_policy_normalize_cpu_count(64), 64);
    RUN_ASSERT_EQ(run_runtime_policy_normalize_cpu_count(INT64_MAX), INT64_MAX);
}

static void test_runtime_num_goroutine(void) {
    /* Scheduler is initialized but no goroutines spawned in test context */
    int64_t n = run_runtime_num_goroutine();
    RUN_ASSERT(n >= 0);
}

static void test_runtime_gomaxprocs_get(void) {
    /* n < 1 returns current value without changing it */
    int64_t prev = run_runtime_gomaxprocs(0);
    RUN_ASSERT(prev >= 1);
}

static void test_runtime_gomaxprocs_set(void) {
    int64_t prev = run_runtime_gomaxprocs(0);
    int64_t ret = run_runtime_gomaxprocs(4);
    RUN_ASSERT_EQ(ret, prev);
    int64_t curr = run_runtime_gomaxprocs(0);
    RUN_ASSERT_EQ(curr, prev);
}

static void test_runtime_mem_stats(void) {
    /* Allocate and free to get non-zero stats */
    void *p = run_gen_alloc(64);
    run_gen_free(p);

    run_mem_stats_t stats = run_runtime_mem_stats();
    RUN_ASSERT(stats.alloc_count > 0);
    RUN_ASSERT(stats.free_count > 0);
    RUN_ASSERT(stats.bytes_allocated > 0);
    RUN_ASSERT(stats.bytes_freed > 0);
}

static void test_runtime_version(void) {
    run_string_t v = run_runtime_version();
    RUN_ASSERT(v.len > 0);
    RUN_ASSERT(v.ptr != NULL);
}

static void test_runtime_gc_disable_enable(void) {
    run_runtime_gc_disable();
    run_runtime_gc_enable();
    /* If we get here without crashing, it works */
    RUN_ASSERT(1);
}

static void test_runtime_yield(void) {
    /* Should not crash even without an active scheduler loop */
    run_runtime_yield();
    RUN_ASSERT(1);
}

static void test_runtime_caller(void) {
#ifdef _WIN32
    /* Windows stacktrace capture is not implemented yet. */
    RUN_ASSERT(1);
#else
    run_caller_info_t info = run_runtime_caller(0);
    /* On macOS and Linux, libunwind should resolve the caller. */
    RUN_ASSERT(info.ok);
    RUN_ASSERT(info.file.len > 0);
    RUN_ASSERT(info.line > 0);
#endif
}

static void test_runtime_stack(void) {
#ifdef _WIN32
    /* Windows stacktrace capture is not implemented yet. */
    run_string_t s = run_runtime_stack();
    RUN_ASSERT(s.ptr != NULL);
    RUN_ASSERT(s.len > 0);
#else
    run_string_t s = run_runtime_stack();
    RUN_ASSERT(s.ptr != NULL);
    RUN_ASSERT(s.len > 0);
    /* The trace should name the exported suite dispatcher. dladdr on Linux
     * only resolves symbols in the dynamic table, so static test functions
     * show as <unknown> — but run_test_runtime_api is exported. */
    RUN_ASSERT(strstr(s.ptr, "run_test_runtime_api") != NULL);
    RUN_ASSERT(strstr(s.ptr, "test_runtime_api.c:") != NULL);
#endif
    run_owner_string_drop(&s);
}

void run_test_runtime_api(void) {
    TEST_SUITE("runtime_api");
    RUN_TEST(test_runtime_num_cpu);
    RUN_TEST(test_runtime_num_goroutine);
    RUN_TEST(test_runtime_gomaxprocs_get);
    RUN_TEST(test_runtime_gomaxprocs_set);
    RUN_TEST(test_runtime_mem_stats);
    RUN_TEST(test_runtime_version);
    RUN_TEST(test_runtime_gc_disable_enable);
    RUN_TEST(test_runtime_yield);
    RUN_TEST(test_runtime_caller);
    RUN_TEST(test_runtime_stack);
}
