#include <stdbool.h>
#include <stdio.h>

__declspec(dllimport) extern _Atomic(bool) run_gen_checks_enabled;
__declspec(dllimport) void run_runtime_gc_enable(void);
__declspec(dllimport) void run_runtime_gc_disable(void);

int main(void) {
    run_runtime_gc_enable();
    if (!run_gen_checks_enabled) return 1;
    run_runtime_gc_disable();
    if (run_gen_checks_enabled) return 2;
    run_runtime_gc_enable();
    puts("imports ok");
    return 0;
}
