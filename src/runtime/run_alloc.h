#ifndef RUN_ALLOC_H
#define RUN_ALLOC_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Generation counter overflow sentinel — indicates freed memory. */
#define RUN_GEN_FREED UINT64_MAX

/* A projected reference stays borrowed even if its field starts at offset zero. */
typedef enum { RUN_REF_BORROWED, RUN_REF_ROOT_ALIAS, RUN_REF_OWNED } run_ref_ownership_t;

/**
 * A generational reference: stores a raw pointer and the generation at which
 * the reference was created. Dereference checks compare the stored generation
 * against the allocation's current generation.
 */
typedef struct {
    void *ptr;
    uint64_t generation;
    void *owner; /* start of the allocation whose generation protects ptr */
    run_ref_ownership_t ownership;
    bool read_only; /* The handle's access to shared storage is independent of ownership. */
} run_gen_ref_t;

// A NULL target drops owners. A transfer target takes a matching owned
// field from a collection before its backing allocation is destroyed.
typedef struct {
    void *value;
    bool is_slice;
    const void *destination; /* protected slot while moving a unique owner */
} run_move_target_t;
typedef bool (*run_visit_fn)(void *element, run_move_target_t *target);
void run_gen_set_element_visitor(void *base, size_t elem_size, run_visit_fn visit);
/* Elements need cleanup but cannot contain movable generational owners. */
void run_gen_mark_drop_only(void *base);
bool run_gen_visit_elements(void *base, run_move_target_t *target);
bool run_gen_owns_address(void *base, const void *slot);

/* Allocate `size` bytes with generation tracking. Returns pointer to user data. */
void *run_gen_alloc(size_t size);

/* Allocate `size` bytes with at least `alignment` byte alignment. */
void *run_gen_alloc_aligned(size_t size, size_t alignment);

/**
 * Free a generational allocation. Marks the generation as freed and detects
 * double-free. The block is quarantined on a runtime-owned free list rather
 * than returned to the system allocator, so its generation stays readable
 * forever and stale references always fail their checks — even after the
 * address is recycled (recycling assigns a fresh generation).
 */
void run_gen_free(void *ptr);

/**
 * Check that `ptr`'s current generation matches `expected_gen`.
 * Aborts on mismatch (use-after-free) or if the allocation has been freed.
 * Can be disabled at compile time with -DRUN_NO_GEN_CHECKS.
 */
void run_gen_check(void *ptr, uint64_t expected_gen);

/* Get the current generation of the allocation backing `ptr`. */
uint64_t run_gen_get(void *ptr);

/**
 * Create a generational reference from a raw pointer.
 * Captures the current generation of the allocation.
 */
run_gen_ref_t run_gen_ref_create(void *ptr);

/**
 * Create an unchecked reference to a stack address. Stack slots carry no
 * allocation header, so the reference stores generation 0 (reserved — heap
 * generations start at 1) and dereferences skip the generation check.
 */
run_gen_ref_t run_gen_ref_stack(void *ptr);

/* Project a checked reference onto storage within the same allocation. */
run_gen_ref_t run_gen_ref_project(run_gen_ref_t base, void *ptr);

/**
 * Dereference a generational reference with a safety check.
 * Returns the raw pointer if the generation matches; aborts otherwise.
 * Can be disabled at compile time with -DRUN_NO_GEN_CHECKS.
 */
void *run_gen_ref_deref(run_gen_ref_t ref);

/* Allocation results can move across a return. Ordinary references borrow. */
static inline run_gen_ref_t run_gen_ref_owned(void *ptr) {
    run_gen_ref_t ref = run_gen_ref_create(ptr);
    ref.ownership = RUN_REF_OWNED;
    return ref;
}

static inline run_gen_ref_t run_gen_ref_borrow(run_gen_ref_t ref) {
    if (ref.ownership == RUN_REF_OWNED)
        ref.ownership = RUN_REF_ROOT_ALIAS;
    return ref;
}

static inline run_gen_ref_t run_gen_ref_take(run_gen_ref_t *from, run_gen_ref_t value) {
    if (from->ownership == RUN_REF_OWNED && value.ownership == RUN_REF_ROOT_ALIAS &&
        from->ptr == value.ptr && from->generation == value.generation) {
        from->ownership = RUN_REF_ROOT_ALIAS;
        value.ownership = RUN_REF_OWNED;
    }
    return value;
}

static inline void run_gen_ref_drop(run_gen_ref_t *ref) {
    if (ref->ownership == RUN_REF_OWNED) {
        run_gen_free(run_gen_ref_deref(*ref));
        ref->ownership = RUN_REF_ROOT_ALIAS;
    }
}

static inline bool run_visit_run_gen_ref_t(void *field, run_move_target_t *target) {
    if (!target) {
        run_gen_ref_drop(field);
    } else if (!target->is_slice) {
        run_gen_ref_t *value = target->value;
        *value = run_gen_ref_take(field, *value);
        return value->ownership == RUN_REF_OWNED;
    }
    return false;
}

/* Runtime-controllable generation check flag (can be toggled by runtime.gc_disable/gc_enable). */
#include <stdatomic.h>
extern _Atomic bool run_gen_checks_enabled;

/* Allocation statistics getters. */
int64_t run_alloc_get_count(void);
int64_t run_alloc_get_free_count(void);
int64_t run_alloc_get_bytes_allocated(void);
int64_t run_alloc_get_bytes_freed(void);
int64_t run_alloc_get_gen_checks(void);
int64_t run_alloc_get_gen_failures(void);

#endif
