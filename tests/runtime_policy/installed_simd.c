// Include the installed header in a second object as an external C client.
#include <run_simd.h>

#ifdef f_runSimdV4i32Add
#error "Run header leaked an internal alias"
#endif

run_simd_v4i32_t add_vector(run_simd_v4i32_t a, run_simd_v4i32_t b) {
    return run_simd_v4i32_add(a, b);
}
