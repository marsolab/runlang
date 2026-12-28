#include "../run_alloc.h"
#include "../run_atomic.h"
#include "../run_native_value.h"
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

static void test_growing_aligned_allocations(void) {
    const size_t mib = (size_t)1024 * 1024;
    const size_t sizes[] = {mib + 1,     mib + 2, mib + 65535, mib + 65536, mib + 65537,
                            2 * mib - 1, 2 * mib, 2 * mib + 1, mib + 3,     2 * mib};
    unsigned char *last = NULL;
    size_t previous = 0;
    uint64_t generation = 0;
    for (size_t i = 0; i < sizeof sizes / sizeof *sizes; ++i) {
        size_t size = sizes[i], alignment = i % 2 ? 4096 : 65536;
        unsigned char *block = run_gen_alloc_aligned(size, alignment);
        RUN_ASSERT(block && block != last);
        RUN_ASSERT_EQ((uintptr_t)block % alignment, 0);
        RUN_ASSERT(run_gen_owns_address(block, block + size - 1));
        RUN_ASSERT(!run_gen_owns_address(block, block + size));
        unsigned char seen = 0;
        for (size_t j = 0; j < size; j++)
            seen |= block[j];
        RUN_ASSERT_EQ(seen, 0);
        memset(block, 0x5a + (int)i, size);
        if (last) {
            RUN_ASSERT_EQ(run_gen_get(last), generation);
            RUN_ASSERT_EQ(last[0], 0x59 + i);
            RUN_ASSERT_EQ(last[previous - 1], 0x59 + i);
            run_gen_free(last);
            RUN_ASSERT_EQ(run_gen_get(last), RUN_GEN_FREED);
        }
        last = block;
        previous = size;
        generation = run_gen_get(block);
    }
    run_gen_free(last);
}

static void test_recycled_large_payloads(void) {
    const size_t sizes[] = {32767,  32768,  32769,  32832,  49152,  65536, 65600,
                            131072, 163839, 163840, 163841, 262144, 262208};
    for (size_t i = 0; i < sizeof sizes / sizeof *sizes; ++i) {
        size_t n = sizes[i];
        unsigned char *block = run_gen_alloc(n);
        uint64_t first = run_gen_get(block);
        memset(block, 0xa5, n);
        run_gen_free(block);
        block = run_gen_alloc(n);
        RUN_ASSERT(run_gen_get(block) != first);
        unsigned char touched = 0;
        for (size_t j = 0; j < n; ++j)
            touched |= block[j];
        RUN_ASSERT_EQ(touched, 0);
        run_gen_free(block);
    }
}

static void test_aligned_alloc(void) {
    void *p = run_gen_alloc_aligned(40, 64);
    RUN_ASSERT(((uintptr_t)p & 63) == 0);
    run_gen_free(p);
    void *q = run_gen_alloc_aligned(40, 64);
    RUN_ASSERT(((uintptr_t)q & 63) == 0);
    run_gen_free(q);
}

static void test_alloc_class_edges(void) {
    for (size_t boundary = 16; boundary <= (size_t)1024 * 1024; boundary *= 2) {
        for (size_t n = boundary - 1; n <= boundary + 1; ++n) {
            unsigned char *p = run_gen_alloc(n);
            RUN_ASSERT(run_gen_owns_address(p, p + n - 1));
            RUN_ASSERT(!run_gen_owns_address(p, p + n));
            RUN_ASSERT_EQ(p[0], 0);
            RUN_ASSERT_EQ(p[n - 1], 0);
            p[0] = p[n - 1] = 0xAB;
            run_gen_free(p);
        }
    }

    /* A stricter alignment must remain reusable behind ordinary blocks. */
    unsigned char *a = run_gen_alloc(20);
    unsigned char *b = run_gen_alloc_aligned(18, 4095);
    unsigned char *c = run_gen_alloc(32);
    RUN_ASSERT_EQ((uintptr_t)b % 4096, 0);
    memset(b, 0xAF, 18);
    run_gen_free(a);
    run_gen_free(b);
    run_gen_free(c);
    for (int i = 0; i < 80; i++) {
        unsigned char *p = run_gen_alloc_aligned(30, 4096);
        RUN_ASSERT_EQ((uintptr_t)p % 4096, 0);
        RUN_ASSERT(p == b || p == a || p == c);
        for (int j = 0; j < 30; j++)
            RUN_ASSERT_EQ(p[j], 0);
        memset(p, 0xAB, 30);
        run_gen_free(p);
    }
    void *nonempty = run_gen_alloc_aligned(0, 0);
    RUN_ASSERT(nonempty != NULL);
    RUN_ASSERT(run_gen_owns_address(nonempty, nonempty));
    run_gen_free(nonempty);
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

static void test_native_atomic_layout(void) {
#if UINTPTR_MAX == UINT64_MAX
    // atomic-cells-v1 and src/compiler/native_atomics.run share these offsets.
    int64_t record = run_native_object_new(2);
    int64_t root = run_native_object_new(1);
    run_native_object_init(record, 0, RUN_NATIVE_WORD, 277);
    run_native_object_init(record, 1, RUN_NATIVE_WORD, -392);
    run_native_object_init(root, 0, RUN_NATIVE_OBJECT, record);
    int64_t child, first, second;
    memcpy(&child, (char *)(uintptr_t)root + 64, sizeof child);
    RUN_ASSERT_EQ(child, record);
    memcpy(&first, (char *)(uintptr_t)child + 64, sizeof first);
    memcpy(&second, (char *)(uintptr_t)child + 80, sizeof second);
    RUN_ASSERT_EQ(first, 277);
    RUN_ASSERT_EQ(second, -392);
    run_native_object_drop(root);
#endif
}

static void test_checked_atomics(void) {
    _Alignas(8) unsigned char slots[16];
    for (size_t i = 0; i < 8; i += _Alignof(int64_t)) {
        run_gen_ref_t ref = run_gen_ref_stack(slots + i);
        run_atomic_store(ref, INT64_MAX);
        RUN_ASSERT_EQ(run_atomic_add(ref, 1), INT64_MIN);
        RUN_ASSERT(!run_atomic_compare_and_swap(ref, INT64_MAX, 3));
        RUN_ASSERT(run_atomic_compare_and_swap(ref, INT64_MIN, 3));
        RUN_ASSERT_EQ(run_atomic_swap(ref, 5), 3);
        run_atomic_wait(ref, 3); // the value changed before we could park
        ref.read_only = true;
        RUN_ASSERT_EQ(run_atomic_load(ref), 5);
    }
    bool flag = false;
    run_gen_ref_t ref = run_gen_ref_stack(&flag);
    RUN_ASSERT(!run_atomic_swap_bool(ref, true));
    RUN_ASSERT(run_atomic_load_bool(ref));
    run_atomic_store_bool(ref, false);
    RUN_ASSERT(!flag);
}

#ifndef _WIN32
static void stale_atomic(void) {
    void *ptr = run_gen_alloc(sizeof(int64_t));
    run_gen_ref_t ref = run_gen_ref_create(ptr);
    run_gen_free(ptr);
    (void)run_gen_alloc(sizeof(int64_t));
    (void)run_atomic_load(ref);
}

static void immutable_atomic(void) {
    int64_t value = 4;
    run_gen_ref_t ref = run_gen_ref_stack(&value);
    ref.read_only = true;
    run_atomic_add(ref, 1);
}

static void test_invalid_atomics_abort(void) {
    RUN_ASSERT(expect_abort(stale_atomic));
    RUN_ASSERT(expect_abort(immutable_atomic));
}

static void uaf_check_fn(void) {
    void *p = run_gen_alloc(16);
    uint64_t gen = run_gen_get(p);
    run_gen_free(p);
    run_gen_check(p, gen); /* must abort: freed */
}

static void freed_sentinel_fn(void) {
    void *p = run_gen_alloc(16);
    run_gen_free(p);
    run_gen_check(p, RUN_GEN_FREED);
}

static void test_use_after_free_aborts(void) {
    RUN_ASSERT(expect_abort(uaf_check_fn));
    RUN_ASSERT(expect_abort(freed_sentinel_fn));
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

static void stale_slice_copy(void) {
    int value = 3;
    run_slice_t owner = run_slice_new(sizeof(value), 1);
    run_slice_append(&owner, &value);
    run_slice_t stale = run_slice_range(owner, 0, 1);
    run_slice_append(&owner, &value);
    run_slice_copy(owner, stale);
}

static void readonly_slice_copy(void) {
    int value = 3;
    run_slice_t owner = run_slice_new(sizeof(value), 1);
    run_slice_append(&owner, &value);
    run_slice_copy(run_slice_readonly(owner), owner);
}

static void test_stale_slice_references_abort(void) {
    RUN_ASSERT(expect_abort(stale_slice_copy));
    RUN_ASSERT(expect_abort(readonly_slice_copy));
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
    RUN_TEST(test_growing_aligned_allocations);
    RUN_TEST(test_recycled_large_payloads);
    RUN_TEST(test_aligned_alloc);
    RUN_TEST(test_alloc_class_edges);
    RUN_TEST(test_ref_create_and_deref);
    RUN_TEST(test_root_ref_transfer);
    RUN_TEST(test_slice_cleanup_after_alias_growth);
    RUN_TEST(test_range_borrows_backing_allocation);
    RUN_TEST(test_checked_atomics);
    RUN_TEST(test_native_atomic_layout);
#ifndef _WIN32
    RUN_TEST(test_invalid_atomics_abort);
    RUN_TEST(test_stale_slice_references_abort);
    RUN_TEST(test_use_after_free_aborts);
    RUN_TEST(test_stale_ref_after_recycle_aborts);
    RUN_TEST(test_double_free_aborts);
    RUN_TEST(test_null_check_aborts);
#endif
}
