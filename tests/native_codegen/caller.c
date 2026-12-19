#include <stdint.h>
#include <stdio.h>

extern void run_main__ping(void);
extern int64_t run_main__relation(int64_t, int64_t);
extern int64_t run_main__countdown(int64_t);
extern int64_t run_main__compute(int64_t);
extern int64_t run_main__weighted(int64_t, int64_t, int64_t, int64_t,
                                  int64_t, int64_t, int64_t, int64_t);

int main(void) {
    run_main__ping();
    if (run_main__relation(INT64_MIN, INT64_MAX) != 14 ||
        run_main__relation(INT64_MAX, INT64_MIN) != 50 ||
        run_main__relation(INT64_MIN, INT64_MIN) != 41)
        return 1;
    if (run_main__countdown(6) != 16 || run_main__countdown(-1) != 0)
        return 2;
    if (run_main__compute(8) != INT64_C(4294967455))
        return 3;
    if (run_main__weighted(1, -2, 3, -4, 5, -6, INT64_C(4294967296), -8) !=
        INT64_C(30064770987))
        return 4;
    puts("ABI OK");
    return 0;
}
