#ifndef RUN_OWNER_H
#define RUN_OWNER_H

#include "run_runtime.h"

#include <limits.h>
#include <stdlib.h>
#include <string.h>

/* The lifetime token protects addresses into stack slots without moving the
 * slots. A scope allocates one lazily on its first address projection. */
static inline run_gen_ref_t run_owner_stack_address(void **token, void *ptr) {
    if (!*token)
        *token = run_gen_alloc(1);
    return run_gen_ref_project(run_gen_ref_create(*token), ptr);
}

static inline void run_owner_stack_end(void **token) {
    run_gen_free(*token);
}

/* Each native Run activation owns this list. C cleanup attributes unwind it
 * in reverse declaration order, including on break, continue and return. */
typedef struct run_owner_root {
    struct run_owner_root **head, *previous;
    void *slot;
    run_visit_fn visit;
    int depth;
    bool temporary;
} run_owner_root_t;

static inline void run_owner_push(run_owner_root_t *r, run_owner_root_t **head, void *slot,
                                  run_visit_fn visit, int depth, bool temporary) {
    *r = (run_owner_root_t){head, *head, slot, visit, depth, temporary};
    *head = r;
}

static inline void run_owner_pop(run_owner_root_t *r) {
    r->visit(r->slot, NULL);
    *r->head = r->previous;
}

static inline void run_owner_find(run_owner_root_t *root, run_move_target_t target, int depth) {
    for (; root; root = root->previous) {
        if (!root->visit) {
            target.destination = root->slot;
            continue;
        }
        if ((root->depth > depth || (root->temporary && root->depth == depth)) &&
            root->visit(root->slot, &target))
            return;
    }
}

static inline void run_owner_claim_interface(run_interface_t *v, run_owner_root_t *roots,
                                             int depth) {
    if (v->data.ownership != RUN_REF_ROOT_ALIAS)
        return;
    run_owner_find(roots, (run_move_target_t){&v->data, false}, depth);
    if (!v->by_value)
        return;
    const run_dynamic_type_t *type = v->methods->type_id;
    if (v->data.ownership != RUN_REF_OWNED) {
        /* A live binding still owns this value. A second binding must
         * survive replacement of the first without sharing its box. */
        v->data = type->copy(v->data, v->read_only);
    } else if (type->claim) {
        /* Claim nested storage only when the receiver actually escapes
         * its scope. Passing an argument alone must not steal a local. */
        type->claim(v->data, roots, depth);
    }
}

/* A dynamically erased receiver can contain a borrowed stack reference.
 * The sender still owns it when this check runs. */
static inline void run_owner_check_task_any(const run_any_t *value) {
    if (value->tag == RUN_ANY_INTERFACE) {
        fputs("run: cannot send a boxed receiver across tasks\n", stderr);
        abort();
    }
}

/* Keep ownership acyclic when an aggregate stores a value that refers back
 * to its own storage. The backward edge is a checked borrow. A search with
 * no value only tests membership and never mutates any owner. */
static inline bool run_owner_contains(void *base, const void *slot) {
    if (!slot || !base)
        return false;
    return run_gen_owns_address(base, slot) ||
           run_gen_visit_elements(base, &(run_move_target_t){.destination = slot});
}

static inline bool run_owner_visit_slice(run_slice_t *s, run_move_target_t *target) {
    if (!target) {
        run_slice_drop(s);
        return false;
    }
    void *base = run_slice_owner(s);
    if (!s->owns_storage || !base || run_gen_get(base) != s->generation)
        return false;
    if (!target->value)
        return run_owner_contains(base, target->destination);
    if (target->is_slice) {
        run_slice_t *v = target->value;
        if (run_slice_owner(v) == base && s->generation == v->generation) {
            if (run_owner_contains(base, target->destination))
                return false;
            *v = run_slice_take(s, *v);
            return true;
        }
    }
    return run_gen_visit_elements(base, target);
}

static inline bool run_owner_visit_ref(run_gen_ref_t *r, run_move_target_t *target) {
    if (r->ownership != RUN_REF_OWNED || !r->ptr || run_gen_get(r->owner) != r->generation)
        return false;
    if (!target) {
        run_gen_ref_drop(r);
        return false;
    }
    if (!target->value)
        return run_owner_contains(r->owner, target->destination);
    if (!target->is_slice) {
        run_gen_ref_t *v = target->value;
        if (v->ptr == r->ptr && v->ownership == RUN_REF_ROOT_ALIAS &&
            v->generation == r->generation) {
            if (run_owner_contains(r->owner, target->destination))
                return false;
            *v = run_gen_ref_take(r, *v);
            return true;
        }
    }
    return run_gen_visit_elements(r->owner, target);
}

static inline void *run_owner_append_leaf_slot(run_slice_t *s, size_t size, size_t alignment,
                                               run_visit_fn drop) {
    void *slot = run_slice_append_slot(s, size, alignment, drop);
    run_gen_mark_drop_only(run_slice_owner(s));
    return slot;
}

/* Native string producers return either static bytes or a malloc buffer.
 * Only the latter are adopted. Value copies of dynamic bytes are independent. */
static inline run_string_t run_string_adopt(run_string_t s) {
    s.managed = s.ptr != NULL;
    return s;
}

static inline run_string_t run_owner_string_copy(run_string_t s) {
    if (!s.managed)
        return s;
    char *p = malloc(s.len + 1);
    if (!p)
        abort();
    if (s.len)
        memcpy(p, s.ptr, s.len);
    p[s.len] = 0;
    s.ptr = p;
    return s;
}

static inline void run_owner_string_drop(run_string_t *s) {
    if (s->managed)
        free((void *)s->ptr);
    *s = (run_string_t){0};
}

static inline run_string_t run_owner_string_range(run_string_t s, uint64_t lo, uint64_t hi) {
    run_string_t view = run_string_range(s, lo, hi);
    view.managed = s.managed;
    return run_owner_string_copy(view);
}

static inline run_string_t run_owner_from_bytes(run_slice_t bytes) {
    run_string_t s = run_string_from_bytes(bytes);
    return bytes.len ? run_string_adopt(s) : s;
}

static inline bool run_owner_name_visit(void *slot, run_move_target_t *target) {
    if (!target)
        run_owner_string_drop(slot);
    return false;
}

static inline run_err_run_slice_t run_owner_adopt_names(run_err_run_slice_t result) {
    if (!result.is_error && result.value.len) {
        run_gen_set_element_visitor(result.value.ptr, sizeof(run_string_t), run_owner_name_visit);
        run_gen_mark_drop_only(result.value.ptr);
        run_string_t *strings = result.value.ptr;
        for (size_t i = 0; i < result.value.len; ++i)
            strings[i] = run_string_adopt(strings[i]);
    }
    return result;
}

static inline run_err_run_slice_t run_owner_directory_names(run_string_t path) {
    return run_owner_adopt_names(run_os_read_dir_file_names(path));
}

typedef struct {
    run_map_t *map;
    run_visit_fn key_visit, value_visit;
    bool has_unique_children;
} run_owner_map_t;

static inline bool run_owner_map_entries(void *ptr, run_move_target_t *target) {
    run_owner_map_t *m = ptr;
    if (target && !target->value && run_map_contains_slot(m->map, target->destination))
        return true;
    if (target && !m->has_unique_children)
        return false;
    run_map_iter_t iter;
    const void *key, *value;
    if (m->key_visit || m->value_visit) {
        run_map_iter_init(&iter, m->map);
        while (run_map_iter_next(&iter, &key, &value)) {
            if ((m->key_visit && m->key_visit((void *)key, target)) ||
                (m->value_visit && m->value_visit((void *)value, target)))
                return true;
        }
    }
    if (!target)
        run_map_free(m->map);
    return false;
}

static inline run_gen_ref_t run_owner_map_new(size_t key_size, size_t value_size, int key_kind,
                                              run_visit_fn key, run_visit_fn value,
                                              bool has_unique_children) {
    run_owner_map_t *m = run_gen_alloc(sizeof(*m));
    *m = (run_owner_map_t){run_map_new_typed(key_size, value_size, key_kind), key, value,
                           has_unique_children};
    run_gen_set_element_visitor(m, sizeof(*m), run_owner_map_entries);
    return run_gen_ref_owned(m);
}

static inline run_map_t *run_owner_map_ptr(run_gen_ref_t h) {
    return ((run_owner_map_t *)run_gen_ref_deref(h))->map;
}

static inline bool run_owner_map_next(run_gen_ref_t h, run_map_iter_t *it, const void **key,
                                      const void **value) {
    (void)run_gen_ref_deref(h);
    return run_map_iter_next(it, key, value);
}

static inline run_map_t *run_owner_map_mut(run_gen_ref_t h) {
    run_map_t *map = run_owner_map_ptr(h);
    if (h.read_only) {
        fputs("run: cannot mutate a read-only map\n", stderr);
        abort();
    }
    return map;
}

static inline bool run_owner_map_delete(run_gen_ref_t h, const void *key) {
    run_map_t *map = run_owner_map_mut(h);
    run_owner_map_t *m = h.ptr;
    return run_map_delete_owned(map, key, m->key_visit, m->value_visit);
}

#endif
