// Exercise the optimized and baseline AArch64 implementations on the same
// Linux host. Compile the system unit here to control its feature selection.
#include "run_system_snapshot.inc"
#include "tests/test_chan.c"
#include "tests/test_scheduler.c"

int _test_total, _test_passed, _test_failed;
const char *_test_current;

int main(int argc, char **argv) {
    int repeats = argc == 2 ? atoi(argv[1]) : 1;
    if (repeats < 1 || atomic_load(&g_useLse))
        return 1;
    run_scheduler_init();
#ifdef RUN_DISABLE_LSE
    bool enabled = false;
#else
    bool enabled = (getauxval(AT_HWCAP) & HWCAP_ATOMICS) != 0;
#endif
    if (atomic_load(&g_useLse) != enabled)
        return 1;
    printf("LSE=%d\n", enabled);
    for (int i = 0; i < repeats; i++) {
        RUN_TEST(test_concurrent_last_release);
        RUN_TEST(test_local_queue_wrap_and_steal);
        RUN_TEST(test_local_queue_concurrent_wrap);
        if (_test_failed)
            return 1;
    }
    TEST_SUMMARY();
}
