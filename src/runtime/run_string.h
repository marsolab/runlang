#ifndef RUN_STRING_H
#define RUN_STRING_H

#include "run_slice.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct {
    const char *ptr;
    size_t len;
    bool managed; /* Stage 1 owns these immutable bytes when true. */
} run_string_t;

run_string_t run_string_from_cstr(const char *s);
run_string_t run_string_from_parts(const char *ptr, size_t len);
run_string_t run_string_from_bytes(run_slice_t bytes);
run_slice_t run_string_to_bytes(run_string_t s);
/* Half-open byte range over the same backing storage. */
run_string_t run_string_range(run_string_t s, uint64_t start, uint64_t end);
uint8_t run_string_byte_at(run_string_t s, size_t index);
/* Decode at *offset and advance it. An invalid encoding consumes one byte as U+FFFD. */
int64_t run_string_next_codepoint(run_string_t s, int64_t *offset);
bool run_string_eq(run_string_t a, run_string_t b);
run_string_t run_string_concat(run_string_t a, run_string_t b);
void run_string_print(run_string_t s);

#endif
