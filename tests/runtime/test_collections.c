#include "run_core.h"
#include "run_native_slice.h"
#include "run_native_string.h"
#include "run_native_value.h"
#include "run_owner.h"
#include "test_framework.h"

static void test_byte_string_ownership(void) {
    const char input[] = "a\0b\xff"
                         "cdefghijk";
    run_string_t text = run_string_from_parts(input, sizeof(input) - 1);
    run_slice_t bytes = run_string_to_bytes(text);
    run_slice_t sub = run_slice_range(bytes, 1, bytes.len);
    run_string_t copy = run_owner_from_bytes(sub);
    run_string_t owned = run_owner_string_range(copy, 1, copy.len);
    *(uint8_t *)run_slice_get_mut(&sub, 1) = '!';
    RUN_ASSERT_EQ(run_string_byte_at(text, 2), 'b');
    RUN_ASSERT_EQ(run_string_byte_at(copy, 1), 'b');
    RUN_ASSERT_EQ(run_string_byte_at(copy, 0), 0);
    run_slice_drop(&bytes);
    run_owner_string_drop(&copy);
    RUN_ASSERT(run_string_eq(owned, run_string_range(text, 2, text.len)));
    RUN_ASSERT_EQ(owned.ptr[owned.len], 0);
    RUN_ASSERT_EQ(run_string_byte_at(owned, 1), 255);
    run_owner_string_drop(&owned);
    RUN_ASSERT_EQ(run_string_from_cstr(NULL).len, 0);
}

static void test_native_literal_and_range(void) {
    int64_t s = run_native_str_new(11);
    run_native_str_chunk(s, 0, (int64_t)UINT64_C(0xff807f0044424140), 8);
    run_native_str_chunk(s, 8, 0xbdbfef, 3);
    RUN_ASSERT_EQ(run_native_str_index(s, 0), 0x40);
    RUN_ASSERT_EQ(run_native_str_index(s, 4), 0);
    RUN_ASSERT_EQ(run_native_str_index(s, 7), 255);
    RUN_ASSERT_EQ(run_native_str_decode(s, 7), 0xfffd * 8 + 1);
    RUN_ASSERT_EQ(run_native_str_decode(s, 8), 0xfffd * 8 + 3);
    int64_t all = run_native_str_range(s, 0, 11);
    int64_t left = run_native_str_range(s, 0, 5);
    int64_t right = run_native_str_range(s, 5, 11);
    run_native_str_drop(s);
    int64_t joined = run_native_str_concat(left, right);
    run_native_str_drop(left);
    run_native_str_drop(right);
    RUN_ASSERT(run_native_str_equal(all, joined));
    run_native_str_drop(all);
    int64_t bytes = run_native_slice_from_string(joined);
    int64_t copy = run_native_slice_to_string(bytes);
    run_native_slice_set(bytes, 0, 0);
    RUN_ASSERT(run_native_str_equal(copy, joined));
    RUN_ASSERT_EQ(run_native_slice_get(bytes, 0), 0);
    run_native_slice_drop(bytes);
    run_native_str_drop(copy);
    run_native_str_drop(joined);
}

static void test_native_frame_ranges(void) {
    const char bytes[] = "ab\0cdefghijklmnopqrstuvwxyz0123456789";
    int64_t text = run_native_str_from_bytes(bytes, sizeof(bytes) - 1);
    int64_t frame = run_native_str_frame_open(2);
    int64_t first = run_native_str_frame_range(frame, 0, text, 0, 1);
    int64_t second = run_native_str_frame_range(frame, 0, text, 1, 17);
    RUN_ASSERT_EQ(first, second);
    RUN_ASSERT_EQ(run_native_str_len(second), 16);
    RUN_ASSERT_EQ(memcmp(run_native_str_bytes(second), bytes + 1, 16), 0);

    // A saved copy keeps the old bytes even after a new iteration.
    run_native_str_store(frame, 1, second);
    int64_t third = run_native_str_frame_range(frame, 0, text, 2, 7);
    RUN_ASSERT(third != second);
    RUN_ASSERT_EQ(memcmp(run_native_str_bytes(second), bytes + 1, 16), 0);
    RUN_ASSERT_EQ(run_native_str_len(third), 5);
    RUN_ASSERT_EQ(memcmp(run_native_str_bytes(third), bytes + 2, 5), 0);

    // Reading the slot itself must finish before replacing its reference.
    int64_t inner = run_native_str_frame_range(frame, 0, third, 1, 4);
    RUN_ASSERT_EQ(memcmp(run_native_str_bytes(inner), "cde", 3), 0);
    run_native_str_retain(inner);
    int64_t wide = run_native_str_frame_range(frame, 0, text, 1, 18);
    RUN_ASSERT_EQ(run_native_str_len(wide), 17);
    RUN_ASSERT_EQ(memcmp(run_native_str_bytes(wide), bytes + 1, 17), 0);
    RUN_ASSERT_EQ(run_native_str_frame_range(frame, 0, text, 2, 2), 0);
    run_native_str_adopt(frame, 0, run_native_str_new(1));
    int64_t part = run_native_str_frame_range(frame, 0, text, 0, 16);
    RUN_ASSERT_EQ(memcmp(run_native_str_bytes(part), bytes, 16), 0);
    run_native_str_store(frame, 1, part);
    int64_t full = run_native_str_frame_range(frame, 0, text, 0, sizeof(bytes) - 1);
    run_native_str_drop(text);
    RUN_ASSERT_EQ(memcmp(run_native_str_bytes(full), bytes, sizeof(bytes) - 1), 0);
    run_native_str_frame_close(frame);
    RUN_ASSERT_EQ(memcmp(run_native_str_bytes(inner), "cde", 3), 0);
    run_native_str_drop(inner);
}

static bool poison_element(void *slot, run_move_target_t *target) {
    if (!target)
        *(int64_t *)slot = -1;
    return false;
}

static void test_append_from_same_storage(void) {
    run_slice_t s = run_slice_new_aligned(sizeof(int64_t), 64, 1);
    int64_t first = 42;
    run_slice_append(&s, &first);
    run_gen_set_element_visitor(s.ptr, s.elem_size, poison_element);
    run_gen_ref_t original = run_slice_ref(&s, 0);
    run_slice_append(&s, original.ptr);
    RUN_ASSERT_EQ(run_gen_get(original.owner), RUN_GEN_FREED);
    RUN_ASSERT_EQ((uintptr_t)s.ptr % 64, 0);
    RUN_ASSERT_EQ(s.len, 2);
    RUN_ASSERT_EQ(*(int64_t *)run_slice_get(&s, 0), first);
    RUN_ASSERT_EQ(*(int64_t *)run_slice_get(&s, 1), first);
    run_slice_drop(&s);
}

static void test_recycled_slice_growth(void) {
    const size_t widths[] = {1, 3, 4, 8, 17, 33, 129};
    unsigned char input[130];
    for (size_t i = 0; i < sizeof(input); ++i)
        input[i] = (unsigned char)(i * 37 + 1);
    for (size_t i = 0; i < sizeof(widths) / sizeof(widths[0]); ++i) {
        size_t width = widths[i];
        run_slice_t s = run_slice_new(width, 16);
        for (int j = 0; j < 16; ++j)
            run_slice_append(&s, input + 1);
        void *used = run_gen_alloc(width * 32);
        memset(used, 0xa5, width * 32);
        run_gen_free(used);
        run_slice_append(&s, run_slice_get(&s, 15));
        RUN_ASSERT(s.ptr == used);
        RUN_ASSERT_EQ(s.len, 17);
        RUN_ASSERT_EQ(s.cap, 32);
        for (size_t j = 0; j < s.len; ++j)
            RUN_ASSERT_EQ(memcmp(run_slice_get(&s, j), input + 1, width), 0);
        for (size_t j = s.len * width; j < s.cap * width; ++j)
            RUN_ASSERT_EQ(((unsigned char *)s.ptr)[j], 0);
        run_slice_drop(&s);
    }
}

static unsigned drops[6];

static bool count_drop(void *slot, run_move_target_t *target) {
    int64_t id = *(int64_t *)slot;
    if (!target && id > 0 && id < 6)
        ++drops[id];
    return false;
}

static void test_move_owned_range(void) {
    memset(drops, 0, sizeof(drops));
    run_slice_t s = {0};
    for (int64_t id = 1; id <= 4; ++id)
        *(int64_t *)run_slice_append_slot(&s, sizeof(id), _Alignof(int64_t), count_drop) = id;
    RUN_ASSERT_EQ(s.cap, 4);
    run_slice_t middle = run_slice_take(&s, run_slice_range(s, 1, 3));
    RUN_ASSERT(!s.owns_storage && middle.owns_storage && !middle.borrowed);
    *(int64_t *)run_slice_append_slot(&middle, sizeof(int64_t), _Alignof(int64_t), count_drop) = 5;
    RUN_ASSERT_EQ(drops[1], 1);
    RUN_ASSERT_EQ(drops[4], 1);
    RUN_ASSERT_EQ(drops[2] + drops[3], 0);
    RUN_ASSERT_EQ(*(int64_t *)run_slice_get(&middle, 0), 2);
    RUN_ASSERT_EQ(*(int64_t *)run_slice_get(&middle, 1), 3);
    RUN_ASSERT_EQ(*(int64_t *)run_slice_get(&middle, 2), 5);
    run_slice_drop(&s);
    run_slice_drop(&middle);
    for (int i = 1; i <= 5; ++i)
        RUN_ASSERT_EQ(drops[i], 1);
}

static void test_recycled_slice_transfer(void) {
    int64_t element = 9;
    run_slice_t first = run_slice_new(sizeof(element), 1);
    run_slice_append(&first, &element);
    run_slice_t stale = run_slice_range(first, 0, 1);
    run_slice_free(&first);

    run_slice_t live = run_slice_new(sizeof(element), 1);
    RUN_ASSERT(live.ptr == stale.ptr);
    RUN_ASSERT(live.generation != stale.generation);
    stale = run_slice_take(&live, stale);
    RUN_ASSERT(live.owns_storage && stale.borrowed && !stale.owns_storage);
    run_slice_drop(&stale);
    run_slice_append(&live, &element);
    RUN_ASSERT_EQ(*(int64_t *)run_slice_get(&live, 0), element);
    run_slice_drop(&live);
}

static void test_copy_range_overlap(void) {
    enum { count = 48 };
    unsigned char original[count * 17], expected[sizeof(original)];
    for (size_t i = 0; i < sizeof(original); i++)
        original[i] = (unsigned char)(i * 73);
    for (size_t width = 1; width <= 17; width++) {
        run_slice_t all = run_slice_new(width, count);
        for (size_t i = 0; i < count; i++)
            run_slice_append(&all, original + i * width);
        int64_t before = run_alloc_get_count();
        for (size_t a = 0; a <= count; a++) {
            for (size_t b = 0; b <= count; b++) {
                size_t n = count - (a > b ? a : b);
                memcpy(all.ptr, original, count * width);
                memcpy(expected, original, count * width);
                memmove(expected + a * width, expected + b * width, n * width);
                run_slice_t dst = run_slice_range(all, a, count);
                run_slice_t src = run_slice_readonly(run_slice_range(all, b, count));
                RUN_ASSERT_EQ(run_slice_copy(dst, src), (int64_t)n);
                RUN_ASSERT_EQ(memcmp(all.ptr, expected, count * width), 0);
            }
        }
        RUN_ASSERT_EQ(run_alloc_get_count(), before);
        run_slice_free(&all);
    }
}

static void test_native_copy_values(void) {
    int64_t before = run_alloc_get_count() - run_alloc_get_free_count();
    int64_t list = run_native_slice_new(RUN_NATIVE_SLICE_STRING, 4);
    for (int i = 0; i < 4; i++)
        run_native_slice_append_owned(list, run_native_str_from_bytes(&"abcd"[i], 1));
    int64_t tail = run_native_slice_range(list, 1, 4);
    for (int i = 0; i < 1000; ++i) {
        RUN_ASSERT_EQ(run_native_slice_copy_into(0, tail, list), 3);
        RUN_ASSERT_EQ(run_native_slice_copy_into(0, list, tail), 3);
    }
    run_native_slice_drop(tail);
    run_native_slice_drop(list);
    RUN_ASSERT_EQ(run_alloc_get_count() - run_alloc_get_free_count(), before);
}

static void test_deep_native_owners(void) {
    const int64_t before = run_alloc_get_count() - run_alloc_get_free_count();
    const int64_t leaf = run_native_object_new(0);
    int64_t root = leaf;
    for (int i = 0; i < 10000; ++i) {
        int64_t list = run_native_slice_new(RUN_NATIVE_SLICE_OBJECT, 1);
        run_native_slice_append_owned(list, root);
        root = run_native_object_new(1);
        run_native_object_init(root, 0, RUN_NATIVE_SLICE, list);
    }
    int64_t siblings = run_native_object_new(33);
    run_native_object_init(siblings, 0, RUN_NATIVE_OBJECT, root);
    for (int i = 1; i <= 32; ++i) {
        run_native_object_init(siblings, i, RUN_NATIVE_OBJECT, run_native_object_new(0));
    }
    RUN_ASSERT(run_owner_contains((void *)(uintptr_t)siblings, (void *)(uintptr_t)leaf));
    RUN_ASSERT(!run_owner_contains((void *)(uintptr_t)siblings, &before));
    run_native_object_drop(siblings);
    RUN_ASSERT_EQ(run_alloc_get_count() - run_alloc_get_free_count(), before);
}

static void test_collection_limits(void) {
    RUN_ASSERT_EQ(run_rtcore__rangeLength(4, 4, 4), 0);
    RUN_ASSERT_EQ(run_rtcore__rangeLength(4, -1, 2), -1);
    RUN_ASSERT_EQ(run_rtcore__rangeLength(4, 3, 2), -1);
    RUN_ASSERT_EQ(run_rtcore__rangeLength(4, 0, INT64_MAX), -1);
    RUN_ASSERT_EQ(run_rtcore__stringByte(0, 0, 0), -1);
    RUN_ASSERT_EQ(run_rtcore__stringDecode(0, 1, -1), -1);
    RUN_ASSERT_EQ(run_rtcore__stringSize(INT64_MAX, 1, INT64_MAX), -1);
    RUN_ASSERT_EQ(run_rtcore__stringSize(-1, 1, INT64_MAX), -1);
    RUN_ASSERT_EQ(run_rtcore__stringSize(INT32_MAX - 1, 1, INT32_MAX), INT32_MAX);
    RUN_ASSERT_EQ(run_rtcore__stringChunk(0, 9, 1, 0, 9), -1);
    RUN_ASSERT_EQ(run_rtcore__stringChunk(0, 9, -1, 0, 1), -1);
    RUN_ASSERT_EQ(run_rtcore__stringChunk(0, 9, 8, 0, 2), -1);
    RUN_ASSERT_EQ(run_rtcore__sliceCapacity(0, 3), -1);
    RUN_ASSERT_EQ(run_rtcore__sliceCapacity(0, 4), 4);
    RUN_ASSERT_EQ(run_rtcore__sliceCapacity(5, 10), 10);
    RUN_ASSERT_EQ(run_rtcore__sliceCapacity(5, 9), -1);
    RUN_ASSERT_EQ(run_rtcore__sliceCapacity(INT64_MAX / 2 + 1, INT64_MAX), -1);
    RUN_ASSERT_EQ(run_rtcore__sliceBytes(INT64_MAX / 8 + 1, 8, INT64_MAX), -1);
    RUN_ASSERT_EQ(run_rtcore__sliceBytes(INT32_MAX / 8, 8, INT32_MAX), INT32_MAX - 7);
    RUN_ASSERT_EQ(run_rtcore__sliceBytes(0, 0, INT32_MAX), 0);
    RUN_ASSERT_EQ(run_rtcore__sliceAppendCapacity(0, 0, 8, 31, 0, 0), RUN_SLICE_OVERFLOW);
    RUN_ASSERT_EQ(run_rtcore__sliceAppendCapacity(2, 3, 8, 32, 1, 1), RUN_SLICE_READ_ONLY);
    RUN_ASSERT_EQ(run_rtcore__sliceAppendCapacity(2, 3, 8, 32, 0, 1), RUN_SLICE_BORROWED);
}

void run_test_collections(void) {
    TEST_SUITE("Strings and slices");
    RUN_TEST(test_byte_string_ownership);
    RUN_TEST(test_native_literal_and_range);
    RUN_TEST(test_native_frame_ranges);
    RUN_TEST(test_append_from_same_storage);
    RUN_TEST(test_recycled_slice_growth);
    RUN_TEST(test_move_owned_range);
    RUN_TEST(test_recycled_slice_transfer);
    RUN_TEST(test_copy_range_overlap);
    RUN_TEST(test_native_copy_values);
    RUN_TEST(test_deep_native_owners);
    RUN_TEST(test_collection_limits);
}
