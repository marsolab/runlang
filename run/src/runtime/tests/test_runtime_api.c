#include "../run_alloc.h"
#include "../run_owner.h"
#include "../run_runtime.h"
#include "../run_scalar.h"
#include "../run_stacktrace.h"
#include "test_framework.h"

#include <string.h>

static void test_arithmetic_abi(void) {
    run_require_present(true);
    run_check_divisor(UINT64_MAX);
    RUN_ASSERT_EQ(run_int_div(INT64_MIN, -1), INT64_MIN);
    RUN_ASSERT_EQ(run_int_rem(INT64_MIN, -1), 0);
    RUN_ASSERT_EQ(run_int_div(-15, 7), -2);
    RUN_ASSERT_EQ(run_int_rem(-15, 7), -1);
    RUN_ASSERT_EQ(run_uint_div(UINT64_MAX, 2), INT64_MAX);
    RUN_ASSERT_EQ(run_uint_rem(UINT64_MAX, UINT64_MAX - 1), 1);
}

static void test_scalar_policy(void) {
    RUN_ASSERT_EQ(run_rtpolicy__sizeClass(0, 16, 17), 0);
    for (int i = 0; i < 17; i++) {
        int64_t block = 16LL << i;
        RUN_ASSERT_EQ(run_rtpolicy__sizeClass(block, 16, 17), i);
        RUN_ASSERT_EQ(run_rtpolicy__sizeClass(block + 1, 16, 17), i == 16 ? -1 : i + 1);
    }
    RUN_ASSERT_EQ(run_rtpolicy__sizeClass(INT64_MAX, 16, 17), -1);
    for (int64_t cap = 8; cap <= (INT64_C(1) << 59); cap *= 2) {
        int64_t threshold = cap / 4 * 3;
        RUN_ASSERT_EQ(run_rtpolicy__mapNeedsGrowth(threshold - 1, cap), 0);
        RUN_ASSERT_EQ(run_rtpolicy__mapNeedsGrowth(threshold, cap), 1);
    }
    RUN_ASSERT_EQ(run_rtpolicy__formatCapacity(0, 1, INT32_MAX), 64);
    RUN_ASSERT_EQ(run_rtpolicy__formatCapacity(64, 257, INT32_MAX), 512);
    RUN_ASSERT_EQ(run_rtpolicy__formatCapacity(64, INT32_MAX, INT32_MAX), -1);
    RUN_ASSERT_EQ(run_rtpolicy__formatCapacity(64, INT64_MAX, INT64_MAX), -1);
}

static void test_runtime_num_cpu(void) {
    int64_t n = run_runtime_num_cpu();
    RUN_ASSERT(n >= 1);
    long (*query)(void) = run_cpu_count;
#ifdef _WIN32
    SYSTEM_INFO info;
    GetSystemInfo(&info);
    long expected = (long)info.dwNumberOfProcessors;
#else
    long expected = sysconf(_SC_NPROCESSORS_ONLN);
#endif
    RUN_ASSERT_EQ(query(), expected);
    RUN_ASSERT_EQ(n, expected > 0 ? expected : 1);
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
    run_caller_info_t info = run_runtime_caller(0);
    RUN_ASSERT(info.ok);
    RUN_ASSERT(info.file.len > 0);
#ifdef _WIN32
    RUN_ASSERT_EQ(info.line, 0);
#else
    RUN_ASSERT(info.line > 0);
#endif
    run_owner_string_drop(&info.file);
}

static void test_trace_limits(void) {
    run_stack_entry_t frames[16] = {0};
    RUN_ASSERT_EQ(run_stacktrace_capture(NULL, 1, 0), 0);
    RUN_ASSERT_EQ(run_stacktrace_capture(frames, 0, 0), 0);
    RUN_ASSERT_EQ(run_stacktrace_capture(frames, 1, SIZE_MAX), 0);
    size_t n = run_stacktrace_capture(frames, 15, 0);
    RUN_ASSERT(n > 0 && n <= 15);
    for (size_t i = 0; i < n; ++i)
        RUN_ASSERT(frames[i].ip != NULL);
    RUN_ASSERT(frames[n].ip == NULL);
}

static void test_runtime_stack(void) {
    run_string_t s = run_runtime_stack();
    RUN_ASSERT(s.ptr != NULL);
    RUN_ASSERT(s.len > 0);
#ifdef _WIN32
    RUN_ASSERT(strstr(s.ptr, "0x") != NULL);
    RUN_ASSERT(strstr(s.ptr, ".exe") != NULL);
#else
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
    RUN_TEST(test_arithmetic_abi);
    RUN_TEST(test_scalar_policy);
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
    RUN_TEST(test_trace_limits);
}
