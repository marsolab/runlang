#include <stdint.h>

extern uint64_t run_main__identity(uint64_t);
extern uint64_t run_main__bits(int64_t);
extern int64_t run_main__arch(void);

int main(void) {
#if defined(__x86_64__) || defined(_M_X64)
    const int arch = 1;
#elif defined(__aarch64__) || defined(_M_ARM64)
    const int arch = 2;
#elif defined(__riscv) && __riscv_xlen == 64
    const int arch = 4;
#elif defined(__wasm32__)
    const int arch = 8;
#else
    const int arch = 0;
#endif
    return run_main__identity(UINT64_MAX) != UINT64_MAX || run_main__bits(INT64_MIN) != (UINT64_C(1) << 63) ||
           run_main__arch() != arch;
}
