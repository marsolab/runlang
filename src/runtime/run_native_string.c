#include "run_native_string.h"

#include "run_fmt.h"
#include "run_native_slice.h"
#include "run_native_value.h"

#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    _Atomic size_t refs;
    size_t len;
    unsigned char bytes[];
} native_string;

typedef struct {
    size_t count;
    native_string *slots[];
} string_frame;

_Static_assert(sizeof(uintptr_t) <= sizeof(int64_t),
               "native string handles require at most 64-bit pointers");

static native_string *string_ptr(int64_t value) {
    return (native_string *)(uintptr_t)value;
}

static int64_t handle(const void *ptr) {
    return (int64_t)(uintptr_t)ptr;
}

static void fail(const char *message) {
    fprintf(stderr, "run: %s\n", message);
    abort();
}

static void release(native_string *s) {
    if (s && atomic_fetch_sub_explicit(&s->refs, 1, memory_order_acq_rel) == 1)
        free(s);
}

void run_native_str_drop(int64_t value) {
    release(string_ptr(value));
}

void run_native_str_retain(int64_t value) {
    native_string *s = string_ptr(value);
    if (s) {
        if (atomic_fetch_add_explicit(&s->refs, 1, memory_order_relaxed) == SIZE_MAX)
            fail("native string reference count overflow");
    }
}

int64_t run_native_str_frame_open(int64_t slots) {
    if (slots < 0 || (uint64_t)slots > (SIZE_MAX - sizeof(string_frame)) / sizeof(native_string *))
        fail("invalid native string frame size");
    string_frame *f = calloc(1, sizeof(*f) + (size_t)slots * sizeof(*f->slots));
    if (!f)
        fail("out of memory allocating native string frame");
    f->count = (size_t)slots;
    return handle(f);
}

void run_native_str_frame_close(int64_t frame) {
    string_frame *f = (string_frame *)(uintptr_t)frame;
    for (size_t i = 0; i < f->count; ++i)
        release(f->slots[i]);
    free(f);
}

void run_native_str_adopt(int64_t frame, int64_t slot, int64_t owned) {
    string_frame *f = (string_frame *)(uintptr_t)frame;
    if ((uint64_t)slot >= f->count)
        fail("invalid native string frame slot");
    release(f->slots[slot]);
    f->slots[slot] = string_ptr(owned);
}

void run_native_str_store(int64_t frame, int64_t slot, int64_t borrowed) {
    run_native_str_retain(borrowed);
    run_native_str_adopt(frame, slot, borrowed);
}

int64_t run_native_str_new(int64_t size) {
    if (!size)
        return 0;
    if (size < 0 || (uint64_t)size > SIZE_MAX - sizeof(native_string))
        fail("native string too large");
    native_string *s = malloc(sizeof(*s) + (size_t)size);
    if (!s)
        fail("out of memory allocating native string");
    atomic_init(&s->refs, 1);
    s->len = (size_t)size;
    return handle(s);
}

int64_t run_native_str_from_bytes(const char *bytes, size_t size) {
    if ((uint64_t)size > INT64_MAX)
        fail("native string too large");
    int64_t result = run_native_str_new((int64_t)size);
    if (size)
        memcpy(string_ptr(result)->bytes, bytes, size);
    return result;
}

void run_native_str_chunk(int64_t value, int64_t offset, int64_t word, int64_t count) {
    native_string *s = string_ptr(value);
    if (!s || atomic_load_explicit(&s->refs, memory_order_relaxed) != 1 ||
        (uint64_t)offset > s->len || (uint64_t)count > 8 ||
        (uint64_t)count > s->len - (size_t)offset)
        fail("invalid native string literal chunk");
    uint64_t bits = (uint64_t)word;
    for (int64_t i = 0; i < count; ++i) {
        s->bytes[(size_t)offset + (size_t)i] = (unsigned char)bits;
        bits >>= 8;
    }
}

int64_t run_native_str_concat(int64_t left, int64_t right) {
    if (!left || !right) {
        int64_t result = left ? left : right;
        run_native_str_retain(result);
        return result;
    }
    native_string *a = string_ptr(left), *b = string_ptr(right);
    if ((uint64_t)a->len + (uint64_t)b->len > INT64_MAX)
        fail("native string too large");
    int64_t result = run_native_str_new((int64_t)a->len + (int64_t)b->len);
    unsigned char *dest = string_ptr(result)->bytes;
    memcpy(dest, a->bytes, a->len);
    memcpy(dest + a->len, b->bytes, b->len);
    return result;
}

int64_t run_native_str_equal(int64_t left, int64_t right) {
    if (left == right)
        return 1;
    native_string *a = string_ptr(left), *b = string_ptr(right);
    return a && b && a->len == b->len && memcmp(a->bytes, b->bytes, a->len) == 0;
}

int64_t run_native_str_len(int64_t value) {
    return value ? (int64_t)string_ptr(value)->len : 0;
}

int64_t run_native_str_range(int64_t value, int64_t lo, int64_t hi) {
    int64_t len = run_native_str_len(value);
    if (lo < 0 || hi < lo || hi > len)
        fail("string range out of bounds");
    if (lo == 0 && hi == len) {
        run_native_str_retain(value);
        return value;
    }
    int64_t result = run_native_str_new(hi - lo);
    if (result)
        memcpy(string_ptr(result)->bytes, string_ptr(value)->bytes + lo, (size_t)(hi - lo));
    return result;
}

static size_t checked_index(int64_t value, int64_t index) {
    size_t len = (size_t)run_native_str_len(value);
    if ((uint64_t)index >= len) {
        fprintf(stderr, "run: string index out of bounds (%zu >= %zu)\n", (size_t)index, len);
        abort();
    }
    return (size_t)index;
}

int64_t run_native_str_index(int64_t value, int64_t index) {
    size_t i = checked_index(value, index);
    return string_ptr(value)->bytes[i];
}

void run_native_str_write(int64_t err, int64_t value) {
    native_string *s = string_ptr(value);
    if (s)
        fwrite(s->bytes, 1, s->len, err ? stderr : stdout);
}

typedef struct {
    size_t count;
    size_t filled;
    run_any_t args[];
} format_args;

const char *run_native_str_bytes(int64_t value) {
    return value ? (const char *)string_ptr(value)->bytes : "";
}

static run_string_t view(int64_t value) {
    return (run_string_t){.ptr = run_native_str_bytes(value),
                          .len = (size_t)run_native_str_len(value)};
}

int64_t run_native_str_decode(int64_t value, int64_t offset) {
    int64_t next = (int64_t)checked_index(value, offset);
    int64_t scalar = run_string_next_codepoint(view(value), &next);
    return scalar * 8 + (next - offset);
}

int64_t run_native_str_fmt_open(int64_t count) {
    if (count < 0 || (uint64_t)count > (SIZE_MAX - sizeof(format_args)) / sizeof(run_any_t))
        fail("invalid native formatting argument count");
    format_args *args = malloc(sizeof(*args) + sizeof(run_any_t) * (size_t)count);
    if (!args)
        fail("out of memory formatting native strings");
    args->count = (size_t)count;
    args->filled = 0;
    return handle(args);
}

void run_native_str_fmt_arg(int64_t list, int64_t kind, int64_t value) {
    format_args *args = (format_args *)(uintptr_t)list;
    if (args->filled >= args->count)
        fail("invalid native formatting argument count");
    if (kind == 11) {
        const int64_t tag = run_native_object_get(value, 0);
        if (tag >= 256) {
            kind = 2;
            value = run_native_dynamic_name(value);
        } else {
            kind = tag ? tag - 1 : 12;
            value = run_native_object_get(value, 1);
        }
    }
    run_any_t *arg = &args->args[args->filled++];
    switch (kind) {
    case 0:
        *arg = run_any_int(value);
        break;
    case 1:
        *arg = run_any_bool(value != 0);
        break;
    case 2:
        *arg = run_any_string(view(value));
        break;
    case 3:
        *arg = run_any_byte((uint8_t)value);
        break;
    case 4:
        *arg = run_any_i8((int8_t)value);
        break;
    case 5:
        *arg = run_any_i16((int16_t)value);
        break;
    case 6:
        *arg = run_any_i32((int32_t)value);
        break;
    case 7:
        *arg = run_any_u32((uint32_t)value);
        break;
    case 8:
        *arg = run_any_uint((uint64_t)value);
        break;
    case 9: {
        double d;
        memcpy(&d, &value, sizeof(d));
        *arg = run_any_float(d);
        break;
    }
    case 10: {
        uint32_t bits = (uint32_t)value;
        float f;
        memcpy(&f, &bits, sizeof(f));
        *arg = run_any_f32(f);
        break;
    }
    case 12:
        *arg = run_any_null();
        break;
    default:
        fail("invalid native formatting argument type");
    }
}

int64_t run_native_str_fmt_slice(int64_t slice) {
    run_slice_t *s = run_native_slice_ptr(slice);
    if (run_native_slice_kind(slice) != RUN_NATIVE_SLICE_OBJECT)
        fail("invalid native format slice");
    int64_t list = run_native_str_fmt_open((int64_t)s->len);
    for (size_t i = 0; i < s->len; ++i)
        run_native_str_fmt_arg(list, 11, *(const int64_t *)run_slice_get(s, i));
    return list;
}

int64_t run_native_str_fmt_finish(int64_t list, int64_t mode, int64_t format) {
    format_args *args = (format_args *)(uintptr_t)list;
    if (args->filled != args->count)
        fail("incomplete native formatting arguments");
    run_string_t text = {0};
    switch (mode) {
    case 0:
        text = run_fmt_sprintf_args(view(format), args->args, args->count);
        break;
    case 1:
        text = run_fmt_sprint_args(args->args, args->count);
        break;
    case 2:
        text = run_fmt_sprintln_args(args->args, args->count);
        break;
    case 3:
        run_fmt_printf_args(view(format), args->args, args->count);
        break;
    case 4:
        run_fmt_print_args(args->args, args->count);
        break;
    case 5:
        run_fmt_println_args(args->args, args->count);
        break;
    case 6:
        run_fmt_eprintln_args(args->args, args->count);
        break;
    default:
        fail("invalid native formatting mode");
    }
    free(args);
    int64_t owned = run_native_str_from_bytes(text.ptr, text.len);
    free((void *)text.ptr);
    return owned;
}
