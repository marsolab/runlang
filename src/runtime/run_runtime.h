#ifndef RUN_RUNTIME_H
#define RUN_RUNTIME_H

#include "run_alloc.h"
#include "run_any.h"
#include "run_chan.h"
#include "run_debug_api.h"
#include "run_error.h"
#include "run_exec.h"
#include "run_fmt.h"
#include "run_map.h"
#include "run_numa.h"
#include "run_os.h"
#include "run_runtime_api.h"
#include "run_scheduler.h"
#include "run_signal.h"
#include "run_simd.h"
#include "run_slice.h"
#include "run_string.h"
#include "run_vmem.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

static inline void run_require_present(bool present) {
    if (!present) {
        fputs("run: cannot unwrap null\n", stderr);
        abort();
    }
}

/* Keep exceptional divisors out of the C operators on every target. */
static inline void run_check_divisor(uint64_t divisor) {
    if (divisor == 0) {
        fputs("run: division by zero\n", stderr);
        abort();
    }
}

static inline int64_t run_int_div(int64_t a, int64_t b) {
    run_check_divisor((uint64_t)b);
    return a == INT64_MIN && b == -1 ? INT64_MIN : a / b;
}

static inline int64_t run_int_rem(int64_t a, int64_t b) {
    run_check_divisor((uint64_t)b);
    return a == INT64_MIN && b == -1 ? 0 : a % b;
}

static inline uint64_t run_uint_div(uint64_t a, uint64_t b) {
    run_check_divisor(b);
    return a / b;
}

static inline uint64_t run_uint_rem(uint64_t a, uint64_t b) {
    run_check_divisor(b);
    return a % b;
}

#endif
