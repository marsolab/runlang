#include "run_native_slice.h"

#include "run_native_string.h"
#include "run_native_value.h"
#include "run_os.h"
#include "run_slice.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Descriptor ownership and backing ownership have different lifetimes. A frame
 * owns its boxes unconditionally; run_slice_t alone owns or borrows storage. */
typedef struct {
    run_slice_t slice;
    int64_t kind;
} slice_box;

static void fail(const char *reason) {
    fprintf(stderr, "run: %s\n", reason);
    abort();
}

static int64_t handle(const void *p) {
    return (int64_t)(uintptr_t)p;
}

static slice_box *box(int64_t value) {
    if (!value)
        fail("missing native slice descriptor");
    return (slice_box *)(uintptr_t)value;
}

static slice_box *new_box(int64_t kind, run_slice_t slice) {
    slice_box *b = malloc(sizeof(*b));
    if (!b)
        fail("out of memory allocating native slice descriptor");
    *b = (slice_box){.kind = kind, .slice = slice};
    return b;
}

static slice_box *copy_header(int64_t src) {
    slice_box *b = box(src);
    return new_box(b->kind, run_slice_borrow(b->slice));
}

run_slice_t *run_native_slice_ptr(int64_t value) {
    return &box(value)->slice;
}

int64_t run_native_slice_kind(int64_t value) {
    return box(value)->kind;
}

int64_t run_native_slice_owned(run_slice_t slice, int64_t kind) {
    return handle(new_box(kind, slice));
}

int64_t run_native_slice_copy(int64_t value, bool read_only) {
    slice_box *b = copy_header(value);
    if (read_only)
        b->slice = run_slice_readonly(b->slice);
    return handle(b);
}

void run_native_slice_drop(int64_t value) {
    if (!value)
        return;
    slice_box *b = box(value);
    run_slice_drop(&b->slice);
    free(b);
}

int64_t run_native_slice_new(int64_t kind, int64_t capacity) {
    if (kind < RUN_NATIVE_SLICE_WORD || kind > RUN_NATIVE_SLICE_CHANNEL)
        fail("invalid native slice element kind");
    if ((uint64_t)capacity > (uint64_t)PTRDIFF_MAX)
        fail("slice capacity overflow");
    size_t width = kind == RUN_NATIVE_SLICE_BYTE ? sizeof(uint8_t) : sizeof(int64_t);
    size_t align = kind == RUN_NATIVE_SLICE_BYTE ? _Alignof(uint8_t) : _Alignof(int64_t);
    return handle(new_box(kind, run_slice_new_aligned(width, align, (size_t)capacity)));
}

int64_t run_native_slice_range(int64_t src, int64_t lo, int64_t hi) {
    slice_box *b = box(src);
    return handle(new_box(b->kind, run_slice_range(b->slice, (uint64_t)lo, (uint64_t)hi)));
}

int64_t run_native_slice_to_string(int64_t src) {
    slice_box *b = box(src);
    if (b->kind != RUN_NATIVE_SLICE_BYTE)
        fail("native string conversion requires a byte slice");
    const char *bytes = run_slice_data(&b->slice);
    return run_native_str_from_bytes(bytes, b->slice.len);
}

int64_t run_native_slice_from_string(int64_t src) {
    int64_t length = run_native_str_len(src);
    int64_t result = run_native_slice_new(RUN_NATIVE_SLICE_BYTE, length);
    run_slice_t *s = &box(result)->slice;
    if (length) {
        memcpy(run_slice_data(s), run_native_str_bytes(src), (size_t)length);
        s->len = (size_t)length;
    }
    return result;
}

int64_t run_native_slice_len(int64_t src) {
    return run_slice_len(&box(src)->slice);
}

static size_t element_index(int64_t index) {
    // An out-of-range i64 must not truncate to a live element on a 32-bit target.
    return (uint64_t)index > SIZE_MAX ? SIZE_MAX : (size_t)index;
}

int64_t run_native_slice_value_kind(int64_t kind) {
    switch (kind) {
    case RUN_NATIVE_SLICE_OBJECT:
        return RUN_NATIVE_OBJECT;
    case RUN_NATIVE_SLICE_REF:
        return RUN_NATIVE_REF;
    case RUN_NATIVE_SLICE_SLICE:
        return RUN_NATIVE_SLICE;
    case RUN_NATIVE_SLICE_STRING:
        return RUN_NATIVE_STRING;
    case RUN_NATIVE_SLICE_CHANNEL:
        return RUN_NATIVE_CHANNEL;
    default:
        return RUN_NATIVE_WORD;
    }
}

int64_t run_native_slice_get(int64_t src, int64_t index) {
    slice_box *b = box(src);
    const void *p = run_slice_get(&b->slice, element_index(index));
    if (b->kind == RUN_NATIVE_SLICE_BYTE)
        return *(const uint8_t *)p;
    return run_native_value_copy(run_native_slice_value_kind(b->kind), *(const int64_t *)p,
                                 b->slice.read_only);
}

static bool visit_slot(void *p, run_move_target_t *target, int64_t kind) {
    run_native_cell_t v = {kind, *(int64_t *)p};
    return run_native_cell_visit(&v, target);
}

static bool visit_object(void *p, run_move_target_t *target) {
    return visit_slot(p, target, RUN_NATIVE_OBJECT);
}

static bool visit_ref(void *p, run_move_target_t *target) {
    return visit_slot(p, target, RUN_NATIVE_REF);
}

static bool visit_slice(void *p, run_move_target_t *target) {
    return visit_slot(p, target, RUN_NATIVE_SLICE);
}

static bool visit_string(void *p, run_move_target_t *target) {
    return visit_slot(p, target, RUN_NATIVE_STRING);
}

static bool visit_channel(void *p, run_move_target_t *target) {
    return visit_slot(p, target, RUN_NATIVE_CHANNEL);
}

static run_visit_fn visitor(int64_t kind) {
    switch (kind) {
    case RUN_NATIVE_SLICE_OBJECT:
        return visit_object;
    case RUN_NATIVE_SLICE_REF:
        return visit_ref;
    case RUN_NATIVE_SLICE_SLICE:
        return visit_slice;
    case RUN_NATIVE_SLICE_STRING:
        return visit_string;
    case RUN_NATIVE_SLICE_CHANNEL:
        return visit_channel;
    default:
        return NULL;
    }
}

static void put_element(int64_t frame, int64_t kind, void *p, run_native_cell_t owned) {
    if (kind == RUN_NATIVE_SLICE_BYTE) {
        *(uint8_t *)p = (uint8_t)owned.word;
    } else {
        run_native_cell_t old = {owned.kind, *(int64_t *)p};
        run_native_cell_take(&old, &owned, p);
        run_native_cell_claim(frame, &owned, 0, p);
        run_native_cell_visit(&old, NULL);
        *(int64_t *)p = owned.word;
    }
}

void run_native_slice_set_value(int64_t frame, int64_t src, int64_t index, int64_t elem) {
    slice_box *b = box(src);
    void *p = run_slice_get_mut(&b->slice, element_index(index));
    int64_t kind = run_native_slice_value_kind(b->kind);
    put_element(frame, b->kind, p, run_native_cell_copy((run_native_cell_t){kind, elem}, false));
}

void run_native_slice_set(int64_t src, int64_t index, int64_t elem) {
    run_native_slice_set_value(0, src, index, elem);
}

static void append_owned(int64_t frame, slice_box *b, run_native_cell_t elem) {
    void *p = run_slice_append_slot(&b->slice, b->slice.elem_size, b->slice.elem_alignment,
                                    visitor(b->kind));
    if (b->kind == RUN_NATIVE_SLICE_STRING)
        run_gen_mark_drop_only(run_slice_owner(&b->slice));
    put_element(frame, b->kind, p, elem);
}

void run_native_slice_append_owned(int64_t slice, int64_t owned) {
    slice_box *b = box(slice);
    append_owned(0, b, (run_native_cell_t){run_native_slice_value_kind(b->kind), owned});
}

int64_t run_native_slice_append_value(int64_t frame, int64_t src, int64_t elem) {
    slice_box *result = copy_header(src);
    int64_t kind = run_native_slice_value_kind(result->kind);
    /* Copy before growth can invalidate the element's previous storage. */
    append_owned(frame, result, run_native_cell_copy((run_native_cell_t){kind, elem}, false));
    return handle(result);
}

int64_t run_native_slice_append(int64_t src, int64_t elem) {
    return run_native_slice_append_value(0, src, elem);
}

int64_t run_native_slice_args(void) {
    run_slice_t argv = run_os_args();
    int64_t result = run_native_slice_new(RUN_NATIVE_SLICE_STRING, run_slice_len(&argv));
    for (size_t i = 0; i < argv.len; ++i) {
        const run_string_t *arg = run_slice_get(&argv, i);
        int64_t text = run_native_str_from_bytes(arg->ptr, arg->len);
        run_native_slice_append_owned(result, text);
    }
    run_slice_drop(&argv);
    return result;
}
