#ifndef RUN_SLICE_H
#define RUN_SLICE_H

#include "run_alloc.h"

#include <stddef.h>
#include <stdint.h>

/*
 * A slice header. The backing array lives on the generational heap and the
 * header remembers the generation it was allocated with; every element
 * access verifies it, so a stale header copy (e.g. kept across an append
 * that grew the array) fails deterministically instead of touching freed
 * memory.
 */
typedef struct {
    void *ptr;
    uint64_t generation; /* generation of the backing allocation */
    size_t len;
    size_t cap;
    size_t elem_size;
    size_t elem_alignment;
    bool owns_storage;
    void *backing;  /* allocation base when ptr points into another slice */
    bool read_only; /* protects element storage across header copies */
    bool borrowed;  /* borrowed ranges alias elements and cannot grow or free the backing */
} run_slice_t;

run_slice_t run_slice_new(size_t elem_size, size_t initial_cap);
run_slice_t run_slice_new_aligned(size_t elem_size, size_t elem_alignment, size_t initial_cap);
/* Half-open element range over the same backing storage. */
run_slice_t run_slice_range(run_slice_t s, uint64_t start, uint64_t end);
run_slice_t run_slice_readonly(run_slice_t s);
void *run_slice_append_slot(run_slice_t *s, size_t elem_size, size_t elem_alignment,
                            run_visit_fn visit);
void run_slice_append(run_slice_t *s, const void *elem);
void *run_slice_get(run_slice_t *s, size_t index);
run_gen_ref_t run_slice_ref(run_slice_t *s, size_t index);
void *run_slice_get_mut(run_slice_t *s, size_t index);
run_gen_ref_t run_slice_ref_mut(run_slice_t *s, size_t index);
void *run_slice_data(const run_slice_t *s);
int64_t run_slice_len(const run_slice_t *s);
void run_slice_free(run_slice_t *s);

static inline void *run_slice_owner(const run_slice_t *slice) {
    return slice->backing ? slice->backing : slice->ptr;
}

static inline run_slice_t run_slice_borrow(run_slice_t slice) {
    slice.owns_storage = false;
    return slice;
}

static inline run_slice_t run_slice_take(run_slice_t *from, run_slice_t value) {
    if (from->owns_storage && run_slice_owner(from) == run_slice_owner(&value) &&
        from->generation == value.generation) {
        from->owns_storage = false;
        value.owns_storage = true;
        value.borrowed = false;
    }
    return value;
}

static inline void run_slice_drop(run_slice_t *slice) {
    if (slice->owns_storage) {
        /* Append through a header copy may already have released this
         * generation. Its replacement belongs to the append result. */
        if (slice->ptr && run_gen_get(run_slice_owner(slice)) == slice->generation)
            run_slice_free(slice);
        slice->owns_storage = false;
    }
}

static inline bool run_slice_visit_children(run_slice_t *slice, run_move_target_t *target) {
    void *base = run_slice_owner(slice);
    return slice->owns_storage && base && run_gen_get(base) == slice->generation &&
           run_gen_visit_elements(base, target);
}

static inline bool run_visit_run_slice_t(void *field, run_move_target_t *target) {
    if (!target) {
        run_slice_drop(field);
        return false;
    }
    if (target->is_slice) {
        run_slice_t *value = target->value;
        *value = run_slice_take(field, *value);
        if (value->owns_storage)
            return true;
    }
    return run_slice_visit_children(field, target);
}

static inline run_slice_t run_slice_take_child_slice(run_slice_t *from, run_slice_t value) {
    if (!value.owns_storage && value.ptr)
        run_slice_visit_children(from, &(run_move_target_t){&value, true});
    return value;
}

static inline run_gen_ref_t run_slice_take_child_ref(run_slice_t *from, run_gen_ref_t value) {
    if (value.ownership == RUN_REF_ROOT_ALIAS)
        run_slice_visit_children(from, &(run_move_target_t){&value, false});
    return value;
}

#endif
