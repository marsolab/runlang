// Zig's UBSan handlers have hidden visibility. Export ABI-preserving tail
// calls for instrumented application objects linked against the shared runtime.
.text
.p2align 2
.macro handler name
#ifdef __APPLE__
.globl _run_link_ubsan_handle_\name
_run_link_ubsan_handle_\name:
#define UBSAN_TARGET ___ubsan_handle_
#else
.globl run_link_ubsan_handle_\name
run_link_ubsan_handle_\name:
#define UBSAN_TARGET __ubsan_handle_
#endif
#if defined(__aarch64__)
    b UBSAN_TARGET\name
#elif defined(__x86_64__)
    jmp UBSAN_TARGET\name
#endif
.endmacro
.macro pair name
handler \name
handler \name\()_abort
.endmacro
pair add_overflow
pair alignment_assumption
handler builtin_unreachable
pair divrem_overflow
pair float_cast_overflow
pair invalid_builtin
pair load_invalid_value
handler missing_return
pair mul_overflow
pair negate_overflow
pair nonnull_arg
pair nonnull_return_v1
pair out_of_bounds
pair pointer_overflow
pair shift_out_of_bounds
pair sub_overflow
pair type_mismatch_v1
pair vla_bound_not_positive
#ifdef __MINGW32__
// _GNU_SOURCE selects MinGW ANSI stdio in generated C. A tail branch to
// the actual MinGW formatter preserves the caller's complete variadic frame
// and its FILE *, including formats that differ from UCRT's printf family.
.globl run_link_mingw_fprintf
run_link_mingw_fprintf:
#if defined(__aarch64__)
    b __mingw_fprintf
#elif defined(__x86_64__)
    jmp __mingw_fprintf
#endif
#endif
#ifdef __APPLE__
.subsections_via_symbols
#elif defined(__ELF__)
.section .note.GNU-stack,"",@progbits
#endif
