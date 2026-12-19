#include "run_string.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

run_string_t run_string_from_cstr(const char *s) {
    return (run_string_t){
        .ptr = s,
        .len = s ? strlen(s) : 0,
    };
}

run_string_t run_string_from_parts(const char *ptr, size_t len) {
    return (run_string_t){
        .ptr = ptr,
        .len = len,
    };
}

run_string_t run_string_from_bytes(run_slice_t bytes) {
    if (bytes.len == 0)
        return run_string_from_parts("", 0);
    const char *src = run_slice_get(&bytes, 0);
    char *copy = malloc(bytes.len);
    if (!copy) {
        fprintf(stderr, "run: out of memory converting bytes to string\n");
        abort();
    }
    memcpy(copy, src, bytes.len);
    return run_string_from_parts(copy, bytes.len);
}

run_slice_t run_string_to_bytes(run_string_t s) {
    run_slice_t bytes = run_slice_new_aligned(1, _Alignof(uint8_t), s.len);
    if (s.len > 0)
        memcpy(bytes.ptr, s.ptr, s.len);
    bytes.len = s.len;
    return bytes;
}

run_string_t run_string_range(run_string_t s, uint64_t start, uint64_t end) {
    if (start > end || end > s.len) {
        fprintf(stderr, "run: string range out of bounds\n");
        abort();
    }
    return run_string_from_parts(start ? s.ptr + start : s.ptr, (size_t)(end - start));
}

uint8_t run_string_byte_at(run_string_t s, size_t index) {
    if (index >= s.len) {
        fprintf(stderr, "run: string index out of bounds (%zu >= %zu)\n", index, s.len);
        abort();
    }
    return (uint8_t)s.ptr[index];
}

bool run_string_eq(run_string_t a, run_string_t b) {
    if (a.len != b.len)
        return false;
    if (a.len == 0 || a.ptr == b.ptr)
        return true;
    return memcmp(a.ptr, b.ptr, a.len) == 0;
}

run_string_t run_string_concat(run_string_t a, run_string_t b) {
    if (b.len > SIZE_MAX - a.len) {
        fprintf(stderr, "run: string length overflow\n");
        abort();
    }
    size_t total = a.len + b.len;
    char *buf = malloc(total ? total : 1);
    if (!buf) {
        fprintf(stderr, "run: out of memory in string concat\n");
        abort();
    }
    if (a.len)
        memcpy(buf, a.ptr, a.len);
    if (b.len)
        memcpy(buf + a.len, b.ptr, b.len);
    return (run_string_t){
        .ptr = buf,
        .len = total,
    };
}

void run_string_print(run_string_t s) {
    if (s.len > 0) {
        fwrite(s.ptr, 1, s.len, stdout);
    }
}
