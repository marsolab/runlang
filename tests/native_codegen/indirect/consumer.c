#include <stdint.h>

extern int64_t get_callback(void);
extern void invoke_task(int64_t callback, int64_t payload);
extern int64_t invoke_weighted(int64_t callback);

typedef void (*task_fn)(int64_t);
static volatile int64_t observed;

void observe(int64_t value) { observed = value; }

static int64_t weighted(int64_t a, int64_t b, int64_t c, int64_t d, int64_t e, int64_t f,
                        int64_t g, int64_t h, int64_t i, int64_t j, int64_t k) {
    return a + 2 * b + 3 * c + 4 * d + 5 * e + 6 * f + 7 * g + 8 * h + 9 * i + 10 * j + 11 * k;
}

int main(void) {
    // This direction models the precompiled scheduler invoking a generated trampoline.
    task_fn task = (task_fn)(uintptr_t)get_callback();
    if (!task) return 1;
    task(INT64_MIN + 17);
    if (observed != INT64_MIN + 17) return 2;
    invoke_task((int64_t)(uintptr_t)observe, INT64_MAX - 83);
    if (observed != INT64_MAX - 83) return 3;
    if (invoke_weighted((int64_t)(uintptr_t)weighted) !=
        weighted(-4294967297LL, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1)) return 4;
    return 0;
}
