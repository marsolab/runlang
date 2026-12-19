#ifndef RUN_RUNTIME_API_H
#define RUN_RUNTIME_API_H

#include "run_string.h"

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    int64_t alloc_count;
    int64_t free_count;
    int64_t bytes_allocated;
    int64_t bytes_freed;
    int64_t generation_checks;
    int64_t generation_failures;
} run_mem_stats_t;

typedef struct {
    run_string_t file;
    int64_t line;
    bool ok;
} run_caller_info_t;

/* These predicates describe the generated C target, including cross-builds. */
#if defined(__x86_64__) || defined(_M_X64)
#define run_is_x86_64() true
#else
#define run_is_x86_64() false
#endif
#if defined(__aarch64__) || defined(_M_ARM64)
#define run_is_aarch64() true
#else
#define run_is_aarch64() false
#endif
#if defined(__riscv) && __riscv_xlen == 64
#define run_is_riscv64() true
#else
#define run_is_riscv64() false
#endif
#if defined(__wasm32__)
#define run_is_wasm32() true
#else
#define run_is_wasm32() false
#endif

int64_t run_native_udiv(int64_t a, int64_t b);
int64_t run_native_urem(int64_t a, int64_t b);
int64_t run_native_div(int64_t a, int64_t b);
int64_t run_native_rem(int64_t a, int64_t b);
int64_t run_runtime_num_cpu(void);
/* Implemented by the Run policy module, linked through run_policy_bridge.c. */
int64_t run_runtime_policy_normalize_cpu_count(int64_t count);
int64_t run_runtime_num_goroutine(void);
int64_t run_runtime_gomaxprocs(int64_t n);
run_mem_stats_t run_runtime_mem_stats(void);
run_string_t run_runtime_version(void);
void run_runtime_gc_disable(void);
void run_runtime_gc_enable(void);
void run_runtime_yield(void);
run_caller_info_t run_runtime_caller(int64_t skip);
run_string_t run_runtime_stack(void);

#endif
