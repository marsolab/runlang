#include "../run_alloc.h"
#include "../run_slice.h"
#include "test_framework.h"

#include <stdint.h>
#include <string.h>

#ifndef _WIN32
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

/* Run `fn` in a child process and report whether it aborted. */
static int expect_abort(void (*fn)(void)) {
    fflush(stdout);
    fflush(stderr);
    pid_t pid = fork();
    if (pid == 0) {
        /* Child: silence the runtime's abort message. */
        freopen("/dev/null", "w", stderr);
        fn();
        _exit(0); /* not reached if fn aborts */
    }
    int status;
    waitpid(pid, &status, 0);
    return WIFSIGNALED(status) && WTERMSIG(status) == SIGABRT;
}
#endif

static void test_alloc_zeroed_and_valid(void) {
    unsigned char *p = (unsigned char *)run_gen_alloc(128);
    RUN_ASSERT(p != NULL);
    for (int i = 0; i < 128; i++) {
        RUN_ASSERT_EQ(p[i], 0);
    }
    run_gen_check(p, run_gen_get(p)); /* must not abort */
    run_gen_free(p);
}

static void test_generations_unique(void) {
    void *a = run_gen_alloc(32);
    void *b = run_gen_alloc(32);
    RUN_ASSERT(run_gen_get(a) != run_gen_get(b));
    RUN_ASSERT(run_gen_get(a) != RUN_GEN_FREED);
    RUN_ASSERT(run_gen_get(b) != RUN_GEN_FREED);
    /* Generation 0 is reserved for null references. */
    RUN_ASSERT(run_gen_get(a) != 0);
    RUN_ASSERT(run_gen_get(b) != 0);
    run_gen_free(a);
    run_gen_free(b);
}

static void test_freed_generation_readable(void) {
    void *p = run_gen_alloc(64);
    run_gen_free(p);
    /* The block is quarantined, so the header stays readable and reports
     * the freed sentinel instead of garbage. */
    RUN_ASSERT(run_gen_get(p) == RUN_GEN_FREED);
}

static void test_recycled_address_gets_new_generation(void) {
    void *p1 = run_gen_alloc(48);
    uint64_t gen1 = run_gen_get(p1);
    run_gen_free(p1);

    /* Same size class, so the freelist hands back the same block. */
    void *p2 = run_gen_alloc(48);
    RUN_ASSERT(p2 == p1);
    RUN_ASSERT(run_gen_get(p2) != gen1);
    RUN_ASSERT(run_gen_get(p2) != RUN_GEN_FREED);
    run_gen_free(p2);
}

static void test_recycled_block_zeroed(void) {
    unsigned char *p1 = (unsigned char *)run_gen_alloc(64);
    memset(p1, 0xAB, 64);
    run_gen_free(p1);

    unsigned char *p2 = (unsigned char *)run_gen_alloc(64);
    for (int i = 0; i < 64; i++) {
        RUN_ASSERT_EQ(p2[i], 0);
    }
    run_gen_free(p2);
}

static int visited_slots;

static bool count_visited_slots(void *slot, run_move_target_t *target) {
    (void)slot;
    (void)target;
    ++visited_slots;
    return false;
}

static void test_drop_only_elements_skip_owner_search(void) {
    void *leaf = run_gen_alloc(8 * sizeof(int));
    run_gen_set_element_visitor(leaf, sizeof(int), count_visited_slots);
    run_gen_mark_drop_only(leaf);
    run_move_target_t search = {.destination = &visited_slots};
    visited_slots = 0;
    run_gen_visit_elements(leaf, &search);
    RUN_ASSERT_EQ(visited_slots, 0);
    run_gen_free(leaf);
    RUN_ASSERT_EQ(visited_slots, 8);

    void *branch = run_gen_alloc(8 * sizeof(int));
    RUN_ASSERT(leaf == branch);
    run_gen_set_element_visitor(branch, sizeof(int), count_visited_slots);
    run_gen_visit_elements(branch, &search);
    RUN_ASSERT_EQ(visited_slots, 16);
    run_gen_free(branch);
}

static void test_large_alloc_roundtrip(void) {
    /* Bigger than the largest size class (1 MiB). */
    const size_t big = (size_t)3 * 1024 * 1024;
    unsigned char *p = (unsigned char *)run_gen_alloc(big);
    RUN_ASSERT(p != NULL);
    p[0] = 1;
    p[big - 1] = 2;
    uint64_t gen = run_gen_get(p);
    run_gen_free(p);

    unsigned char *q = (unsigned char *)run_gen_alloc(big);
    RUN_ASSERT(q == p); /* recycled from the large free list */
    RUN_ASSERT(run_gen_get(q) != gen);
    RUN_ASSERT_EQ(q[0], 0);
    RUN_ASSERT_EQ(q[big - 1], 0);
    run_gen_free(q);
}

static void test_aligned_alloc(void) {
    void *p = run_gen_alloc_aligned(40, 64);
    RUN_ASSERT(((uintptr_t)p & 63) == 0);
    run_gen_free(p);
    void *q = run_gen_alloc_aligned(40, 64);
    RUN_ASSERT(((uintptr_t)q & 63) == 0);
    run_gen_free(q);
}

static void test_ref_create_and_deref(void) {
    void *p = run_gen_alloc(16);
    run_gen_ref_t ref = run_gen_ref_create(p);
    RUN_ASSERT(ref.ptr == p);
    RUN_ASSERT(ref.generation == run_gen_get(p));
    RUN_ASSERT(run_gen_ref_deref(ref) == p);
    run_gen_free(p);
}

static void test_root_ref_transfer(void) {
    run_gen_ref_t owner = run_gen_ref_owned(run_gen_alloc(sizeof(int)));
    run_gen_ref_t field = run_gen_ref_project(owner, owner.ptr);
    field = run_gen_ref_take(&owner, field);
    run_gen_ref_drop(&field);
    RUN_ASSERT_EQ(owner.ownership, RUN_REF_OWNED);

    run_gen_ref_t result = run_gen_ref_take(&owner, run_gen_ref_borrow(owner));
    run_gen_ref_drop(&owner);
    RUN_ASSERT(run_gen_ref_deref(result) == result.ptr);
    run_gen_ref_drop(&result);
    RUN_ASSERT(run_gen_get(result.ptr) == RUN_GEN_FREED);
}

static void test_slice_cleanup_after_alias_growth(void) {
    int value = 9;
    run_slice_t owner = run_slice_new(sizeof(value), 1);
    run_slice_append(&owner, &value);
    run_slice_t alias = run_slice_borrow(owner);
    run_slice_append(&alias, &value);

    run_slice_t recycled = run_slice_new(sizeof(value), 1);
    RUN_ASSERT(recycled.ptr == owner.ptr);
    run_slice_drop(&owner);
    run_slice_append(&recycled, &value);
    RUN_ASSERT_EQ(*(int *)run_slice_get(&alias, 1), value);
    run_slice_drop(&recycled);
    run_slice_drop(&alias);
}

static void test_range_borrows_backing_allocation(void) {
    int value = 5;
    run_slice_t owner = run_slice_new(sizeof(value), 3);
    for (int i = 0; i < 3; i++)
        run_slice_append(&owner, &value);
    run_slice_t tail = run_slice_range(owner, 1, 3);
    run_slice_t last = run_slice_range(tail, 1, 2);
    run_gen_ref_t ref = run_slice_ref(&last, 0);
    RUN_ASSERT(ref.owner == owner.ptr);
    run_slice_free(&tail);
    run_slice_free(&last);
    *(int *)run_gen_ref_deref(ref) = 9;
    RUN_ASSERT_EQ(*(int *)run_slice_get(&owner, 2), 9);
    owner = run_slice_take(&owner, run_slice_range(owner, 2, 3));
    run_slice_free(&owner);
    RUN_ASSERT_EQ(run_gen_get(ref.owner), RUN_GEN_FREED);
}

#ifndef _WIN32
static void uaf_check_fn(void) {
    void *p = run_gen_alloc(16);
    uint64_t gen = run_gen_get(p);
    run_gen_free(p);
    run_gen_check(p, gen); /* must abort: freed */
}

static void test_use_after_free_aborts(void) {
    RUN_ASSERT(expect_abort(uaf_check_fn));
}

static void stale_ref_after_recycle_fn(void) {
    void *p1 = run_gen_alloc(24);
    run_gen_ref_t stale = run_gen_ref_create(p1);
    run_gen_free(p1);
    void *p2 = run_gen_alloc(24); /* recycles the same address */
    (void)p2;
    run_gen_ref_deref(stale); /* must abort: generation mismatch */
}

static void test_stale_ref_after_recycle_aborts(void) {
    RUN_ASSERT(expect_abort(stale_ref_after_recycle_fn));
}

static void stale_element_after_growth(void) {
    int pair[2] = {1, 2};
    run_slice_t slice = run_slice_new(sizeof(pair), 2);
    run_slice_append(&slice, pair);
    run_slice_append(&slice, pair);
    run_gen_ref_t element = run_slice_ref(&slice, 1);
    int *fields = run_gen_ref_deref(element);
    run_gen_ref_t field = run_gen_ref_project(element, &fields[1]);
    run_slice_append(&slice, pair);
    run_gen_ref_deref(field);
}

static void stale_element_after_free(void) {
    int value = 3;
    run_slice_t slice = run_slice_new(sizeof(value), 2);
    run_slice_append(&slice, &value);
    run_slice_append(&slice, &value);
    run_gen_ref_t element = run_slice_ref(&slice, 1);
    run_slice_free(&slice);
    run_gen_ref_deref(element);
}

static void test_stale_slice_references_abort(void) {
    RUN_ASSERT(expect_abort(stale_element_after_growth));
    RUN_ASSERT(expect_abort(stale_element_after_free));
}

static void double_free_fn(void) {
    void *p = run_gen_alloc(16);
    run_gen_free(p);
    run_gen_free(p); /* must abort */
}

static void test_double_free_aborts(void) {
    RUN_ASSERT(expect_abort(double_free_fn));
}

static void null_check_fn(void) {
    run_gen_check(NULL, 0); /* must abort */
}

static void test_null_check_aborts(void) {
    RUN_ASSERT(expect_abort(null_check_fn));
}
#endif

void run_test_alloc(void) {
    printf("\n=== alloc ===\n");
    RUN_TEST(test_alloc_zeroed_and_valid);
    RUN_TEST(test_generations_unique);
    RUN_TEST(test_freed_generation_readable);
    RUN_TEST(test_recycled_address_gets_new_generation);
    RUN_TEST(test_recycled_block_zeroed);
    RUN_TEST(test_drop_only_elements_skip_owner_search);
    RUN_TEST(test_large_alloc_roundtrip);
    RUN_TEST(test_aligned_alloc);
    RUN_TEST(test_ref_create_and_deref);
    RUN_TEST(test_root_ref_transfer);
    RUN_TEST(test_slice_cleanup_after_alias_growth);
    RUN_TEST(test_range_borrows_backing_allocation);
#ifndef _WIN32
    RUN_TEST(test_stale_slice_references_abort);
    RUN_TEST(test_use_after_free_aborts);
    RUN_TEST(test_stale_ref_after_recycle_aborts);
    RUN_TEST(test_double_free_aborts);
    RUN_TEST(test_null_check_aborts);
#endif
}
