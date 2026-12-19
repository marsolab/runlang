#include "run_slice.h"

#include "run_alloc.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void run_slice_check(const run_slice_t *s) {
    if (s->ptr) {
        run_gen_check(run_slice_owner(s), s->generation);
    }
}

run_slice_t run_slice_new(size_t elem_size, size_t initial_cap) {
    return run_slice_new_aligned(elem_size, _Alignof(max_align_t), initial_cap);
}

run_slice_t run_slice_new_aligned(size_t elem_size, size_t elem_alignment, size_t initial_cap) {
    void *ptr = NULL;
    uint64_t generation = 0;
    if (elem_size && initial_cap > PTRDIFF_MAX / elem_size) {
        fputs("run: slice capacity overflow\n", stderr);
        abort();
    }
    if (initial_cap > 0) {
        ptr = run_gen_alloc_aligned(elem_size * initial_cap, elem_alignment);
        generation = run_gen_get(ptr);
    }
    return (run_slice_t){
        .ptr = ptr,
        .generation = generation,
        .len = 0,
        .cap = initial_cap,
        .elem_size = elem_size,
        .elem_alignment = elem_alignment,
        .owns_storage = true,
    };
}

run_slice_t run_slice_range(run_slice_t s, uint64_t start, uint64_t end) {
    run_slice_check(&s);
    if (start > end || end > s.len) {
        fprintf(stderr, "run: slice range out of bounds\n");
        abort();
    }
    s.backing = run_slice_owner(&s);
    s.borrowed = true;
    s.owns_storage = false;
    if (start) {
        s.ptr = (char *)s.ptr + (size_t)start * s.elem_size;
    }
    s.len = (size_t)(end - start);
    s.cap = s.len;
    return s;
}

run_slice_t run_slice_readonly(run_slice_t s) {
    s.read_only = true;
    return s;
}

static void run_slice_check_mutable(const run_slice_t *s) {
    if (s->read_only) {
        fprintf(stderr, "run: cannot mutate a read-only slice range\n");
        abort();
    }
}

void *run_slice_append_slot(run_slice_t *s, size_t elem_size, size_t elem_alignment,
                            run_visit_fn visit) {
    run_slice_check(s);
    run_slice_check_mutable(s);
    if (s->borrowed) {
        fprintf(stderr, "run: cannot append to a borrowed slice range\n");
        abort();
    }
    // Omitted aggregate fields start with an all-zero slice header.
    if (!s->elem_size) {
        s->elem_size = elem_size;
        s->elem_alignment = elem_alignment;
    }
    if (s->len == s->cap) {
        if (s->cap > SIZE_MAX / 2 || (s->elem_size && s->cap > PTRDIFF_MAX / s->elem_size / 2)) {
            fputs("run: slice capacity overflow\n", stderr);
            abort();
        }
        size_t new_cap = s->cap == 0 ? 4 : s->cap * 2;
        void *new_ptr = run_gen_alloc_aligned(s->elem_size * new_cap, s->elem_alignment);
        if (s->ptr) {
            memcpy(new_ptr, s->ptr, s->elem_size * s->len);
            // Copied slots moved. A range may leave other owned elements
            // behind for the old backing allocation's destructor.
            if (visit)
                memset(s->ptr, 0, s->elem_size * s->len);
            /* Quarantined, not returned to the OS: stale headers still
             * holding the old pointer fail their generation check. */
            run_gen_free(run_slice_owner(s));
        }
        s->owns_storage = true;
        s->backing = NULL;
        s->ptr = new_ptr;
        s->generation = run_gen_get(new_ptr);
        s->cap = new_cap;
    }
    if (visit)
        run_gen_set_element_visitor(run_slice_owner(s), s->elem_size, visit);
    return (char *)s->ptr + s->len++ * s->elem_size;
}

void run_slice_append(run_slice_t *s, const void *elem) {
    void *slot = run_slice_append_slot(s, s->elem_size, s->elem_alignment, NULL);
    memcpy(slot, elem, s->elem_size);
}

void *run_slice_get(run_slice_t *s, size_t index) {
    run_slice_check(s);
    if (index >= s->len) {
        fprintf(stderr, "run: slice index out of bounds (%zu >= %zu)\n", index, s->len);
        abort();
    }
    return (char *)s->ptr + index * s->elem_size;
}

run_gen_ref_t run_slice_ref(run_slice_t *s, size_t index) {
    return (run_gen_ref_t){
        .ptr = run_slice_get(s, index),
        .generation = s->generation,
        .owner = run_slice_owner(s),
    };
}

void *run_slice_get_mut(run_slice_t *s, size_t index) {
    run_slice_check_mutable(s);
    return run_slice_get(s, index);
}

run_gen_ref_t run_slice_ref_mut(run_slice_t *s, size_t index) {
    run_slice_check_mutable(s);
    return run_slice_ref(s, index);
}

void *run_slice_data(const run_slice_t *s) {
    run_slice_check(s);
    return s->ptr;
}

int64_t run_slice_len(const run_slice_t *s) {
    return (int64_t)s->len;
}

void run_slice_free(run_slice_t *s) {
    if (s->ptr && !s->borrowed) {
        run_slice_check(s);
        run_gen_free(run_slice_owner(s));
    }
    s->borrowed = false;
    s->backing = NULL;
    s->ptr = NULL;
    s->generation = 0;
    s->len = 0;
    s->cap = 0;
    s->owns_storage = false;
}
