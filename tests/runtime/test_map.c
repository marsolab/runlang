#include "run_any.h"
#include "run_chan.h"
#include "run_map.h"
#include "run_native_maps.h"
#include "run_native_slice.h"
#include "run_native_string.h"
#include "run_native_value.h"
#include "test_framework.h"

#include <string.h>

static void test_zero_map(void) {
    int key = 1;
    run_map_iter_t iter;
    run_map_iter_init(&iter, NULL);
    RUN_ASSERT_EQ(run_map_len(NULL), 0);
    RUN_ASSERT(!run_map_has(NULL, &key));
    RUN_ASSERT(!run_map_get(NULL, &key, NULL));
    RUN_ASSERT(!run_map_delete(NULL, &key));
    RUN_ASSERT(!run_map_iter_next(&iter, NULL, NULL));
    RUN_ASSERT_EQ(run_native_map_len(0), 0);
    RUN_ASSERT_EQ(run_native_map_has(0, 1), 0);
    RUN_ASSERT_EQ(run_native_map_get(0, 1), 0);
    RUN_ASSERT_EQ(run_native_map_delete(0, 1), 0);
    RUN_ASSERT_EQ(run_native_map_next(0, 0), 0);
}

static void test_map_create_free(void) {
    run_map_t *m = run_map_new(sizeof(int64_t), sizeof(int64_t), NULL, NULL);
    RUN_ASSERT(m != NULL);
    RUN_ASSERT_EQ(run_map_len(m), 0);
    run_map_free(m);
}

static void test_map_set_get(void) {
    run_map_t *m = run_map_new(sizeof(int64_t), sizeof(int64_t), run_hash_int, run_eq_int);

    int64_t key = 42, val = 100;
    run_map_set(m, &key, &val);
    RUN_ASSERT_EQ(run_map_len(m), 1);

    int64_t out = 0;
    bool found = run_map_get(m, &key, &out);
    RUN_ASSERT(found);
    RUN_ASSERT_EQ(out, 100);

    /* Non-existent key */
    int64_t missing = 999;
    found = run_map_get(m, &missing, &out);
    RUN_ASSERT(!found);

    run_map_free(m);
}

static void test_map_update(void) {
    run_map_t *m = run_map_new(sizeof(int64_t), sizeof(int64_t), run_hash_int, run_eq_int);

    int64_t key = 1, val1 = 10, val2 = 20;
    run_map_set(m, &key, &val1);
    run_map_set(m, &key, &val2);

    RUN_ASSERT_EQ(run_map_len(m), 1);

    int64_t out = 0;
    run_map_get(m, &key, &out);
    RUN_ASSERT_EQ(out, 20);

    run_map_free(m);
}

static void test_map_delete(void) {
    run_map_t *m = run_map_new(sizeof(int64_t), sizeof(int64_t), run_hash_int, run_eq_int);

    int64_t k1 = 1, v1 = 10;
    int64_t k2 = 2, v2 = 20;
    run_map_set(m, &k1, &v1);
    run_map_set(m, &k2, &v2);
    RUN_ASSERT_EQ(run_map_len(m), 2);

    bool deleted = run_map_delete(m, &k1);
    RUN_ASSERT(deleted);
    RUN_ASSERT_EQ(run_map_len(m), 1);

    int64_t out = 0;
    RUN_ASSERT(!run_map_get(m, &k1, &out));
    RUN_ASSERT(run_map_get(m, &k2, &out));
    RUN_ASSERT_EQ(out, 20);

    /* Delete non-existent */
    int64_t missing = 999;
    RUN_ASSERT(!run_map_delete(m, &missing));

    run_map_free(m);
}

static void test_map_many_entries(void) {
    run_map_t *m = run_map_new(sizeof(int64_t), sizeof(int64_t), run_hash_int, run_eq_int);

    /* Insert 100 entries — triggers multiple resizes */
    for (int64_t i = 0; i < 100; i++) {
        int64_t val = i * 10;
        run_map_set(m, &i, &val);
    }
    RUN_ASSERT_EQ(run_map_len(m), 100);

    /* Verify all entries */
    for (int64_t i = 0; i < 100; i++) {
        int64_t out = 0;
        bool found = run_map_get(m, &i, &out);
        RUN_ASSERT(found);
        RUN_ASSERT_EQ(out, i * 10);
    }

    /* Delete even keys */
    for (int64_t i = 0; i < 100; i += 2) {
        run_map_delete(m, &i);
    }
    RUN_ASSERT_EQ(run_map_len(m), 50);

    /* Verify odd keys still present, even keys gone */
    for (int64_t i = 0; i < 100; i++) {
        int64_t out = 0;
        bool found = run_map_get(m, &i, &out);
        if (i % 2 == 0) {
            RUN_ASSERT(!found);
        } else {
            RUN_ASSERT(found);
            RUN_ASSERT_EQ(out, i * 10);
        }
    }

    run_map_free(m);
}

static void test_any_keys(void) {
    run_map_t *m = run_map_new_typed(sizeof(run_any_t), sizeof(run_any_t), RUN_MAP_KEY_ANY);
    char first[] = {'a', 0, 'b'}, second[] = {'a', 0, 'b'};
    run_any_t keys[] = {run_any_int(0),      run_any_string(run_string_from_parts(first, 3)),
                        run_any_bool(false), run_any_float(-0.0),
                        run_any_null(),      run_any_uint(UINT64_MAX)};
    run_any_t null_value = run_any_null();
    for (size_t i = 0; i < sizeof(keys) / sizeof(keys[0]); i++)
        run_map_set(m, &keys[i], &null_value);
    RUN_ASSERT_EQ(run_map_len(m), 6);

    run_any_t query = run_any_string(run_string_from_parts(second, 3));
    run_any_t value = run_any_int(42);
    RUN_ASSERT(run_map_get(m, &query, &value));
    RUN_ASSERT(run_any_eq(value, null_value));

    /* Change bytes outside the active payload. Unused union storage does
     * not participate in either equality or hashing. */
    memset(&query, 0xa5, sizeof(query));
    query.tag = RUN_ANY_BOOL;
    query.bits = 0;
    query.val.b = false;
    RUN_ASSERT(run_map_has(m, &query));
    query = run_any_float(0.0);
    RUN_ASSERT(run_map_delete(m, &query));
    RUN_ASSERT(!run_map_has(m, &keys[3]));
    RUN_ASSERT(run_map_has(m, &keys[0]));
    query = run_any_i32(0);
    RUN_ASSERT(!run_map_has(m, &query));
    run_map_free(m);
}

static void test_interface_key_identity(void) {
    const run_dynamic_type_t number = {.name = "Number"};
    const run_dynamic_type_t label = {.name = "Label"};
    const run_interface_table_t view = {.type_id = &number};
    const run_interface_table_t other_view = {.type_id = &number, .mutates = true};
    const run_interface_table_t different = {.type_id = &label};
    int value = 42;
    run_any_t key = {.tag = RUN_ANY_INTERFACE,
                     .val.object = {.data = {.ptr = &value, .generation = 7}, .methods = &view}};
    run_any_t lookup = key;
    run_map_t *m = run_map_new_typed(sizeof(key), sizeof(value), RUN_MAP_KEY_ANY);
    run_map_set(m, &key, &value);
    lookup.val.object.methods = &other_view;
    RUN_ASSERT(run_map_has(m, &lookup));
    lookup.val.object.methods = &different;
    RUN_ASSERT(!run_map_has(m, &lookup));
    lookup.val.object.methods = &view;
    lookup.val.object.data.generation++;
    RUN_ASSERT(!run_map_has(m, &lookup));
    run_map_free(m);
}

static void test_any_value_iteration_alignment(void) {
    run_map_t *m = run_map_new_typed(sizeof(uint8_t), sizeof(run_any_t), RUN_MAP_KEY_BYTES);
    for (uint8_t key = 0; key < 20; key++) {
        run_any_t value = run_any_byte(key);
        run_map_set(m, &key, &value);
    }
    run_map_iter_t iter;
    run_map_iter_init(&iter, m);
    const void *key, *value;
    while (run_map_iter_next(&iter, &key, &value)) {
        RUN_ASSERT((uintptr_t)value % _Alignof(run_any_t) == 0);
        RUN_ASSERT_EQ(run_any_as_byte(*(const run_any_t *)value), *(const uint8_t *)key);
    }
    run_map_free(m);
}

static void test_map_iteration(void) {
    run_map_t *m = run_map_new(sizeof(int64_t), sizeof(int64_t), run_hash_int, run_eq_int);

    for (int64_t i = 0; i < 5; i++) {
        int64_t val = i * 100;
        run_map_set(m, &i, &val);
    }

    run_map_iter_t iter;
    run_map_iter_init(&iter, m);

    int count = 0;
    int64_t sum = 0;
    const void *key, *val;
    while (run_map_iter_next(&iter, &key, &val)) {
        sum += *(const int64_t *)val;
        count++;
    }

    RUN_ASSERT_EQ(count, 5);
    RUN_ASSERT_EQ(sum, 0 + 100 + 200 + 300 + 400);

    run_map_free(m);
}

// Force clusters across the end of the table and exercise non-word-sized,
// over-512-byte values. The reference model is indexed directly by key.
static uint64_t clustered_hash(const void *key, size_t size) {
    (void)size;
    return UINT64_MAX - (*(const uint32_t *)key % 5);
}

static void test_clustered_map_churn(void) {
    enum { N = 171 };
    typedef struct {
        uint8_t bytes[769];
    } payload;
    run_map_t *m = run_map_new(sizeof(uint32_t), sizeof(payload), clustered_hash, NULL);
    bool present[N] = {false};
    uint8_t expected[N] = {0};
    uint32_t seed = 27;
    size_t live = 0;
    for (size_t i = 0; i < 25000; i++) {
        seed = seed * 1664525u + 1013904223u;
        uint32_t k = seed % N;
        if ((seed >> 24) < 80) {
            RUN_ASSERT(run_map_delete(m, &k) == present[k]);
            live -= present[k];
            present[k] = false;
        } else {
            payload v;
            expected[k] = (uint8_t)(seed >> 8);
            memset(&v, expected[k], sizeof v);
            run_map_set(m, &k, &v);
            live += !present[k];
            present[k] = true;
        }
        RUN_ASSERT_EQ(run_map_len(m), live);
        if (i % 127 == 0) {
            for (uint32_t j = 0; j < N; j++) {
                payload actual, model;
                RUN_ASSERT(run_map_get(m, &j, &actual) == present[j]);
                if (!present[j])
                    continue;
                memset(&model, expected[j], sizeof model);
                RUN_ASSERT_EQ(memcmp(&actual, &model, sizeof model), 0);
            }
        }
    }
    run_map_free(m);
}

static void test_resize_aliased_input(void) {
    run_map_t *m = run_map_new(8, 8, NULL, NULL);
    for (int64_t i = 0; i < 6; i++)
        run_map_set(m, &i, &i);
    int64_t src = 4, dst = 100, actual = 0;
    void *old = run_map_value_slot(m, &src);
    run_map_set(m, &dst, old);
    RUN_ASSERT(run_map_get(m, &dst, &actual));
    RUN_ASSERT_EQ(actual, src);
    run_map_free(m);
}

/* Exercise the native ABI directly, including keys whose storage is released
 * by the caller and values retained by iterator results across mutations. */
static void test_native_map_growth(void) {
    enum { N = 1025 };
    int64_t map = run_native_map_new(RUN_NATIVE_STRING, RUN_NATIVE_WORD, 0);
    for (int64_t i = 0; i < N; ++i) {
        int64_t key = run_native_str_from_bytes((const char *)&i, sizeof i);
        run_native_map_set(0, map, key, i);
        run_native_str_drop(key);
    }
    RUN_ASSERT_EQ(run_native_map_len(map), N);
    for (int64_t i = 0; i < N; ++i) {
        int64_t key = run_native_str_from_bytes((const char *)&i, sizeof i);
        RUN_ASSERT(run_native_map_has(map, key));
        RUN_ASSERT_EQ(run_native_map_get(map, key), i);
        if (i % 3 == 2) {
            RUN_ASSERT(run_native_map_delete(map, key));
            RUN_ASSERT(!run_native_map_has(map, key));
            RUN_ASSERT(!run_native_map_delete(map, key));
        }
        run_native_map_set(0, map, key, -i);
        run_native_str_drop(key);
    }
    bool seen[N] = {false};
    int64_t count = 0, saved = 0, saved_word = 0;
    for (int64_t cursor = 0; (cursor = run_native_map_next(map, cursor)) != 0;) {
        int64_t key = run_native_map_entry(map, cursor, 0);
        int64_t word = -run_native_map_entry(map, cursor, 1);
        RUN_ASSERT(word >= 0 && word < N && !seen[word]);
        RUN_ASSERT_EQ(run_native_str_len(key), sizeof word);
        RUN_ASSERT_EQ(memcmp(run_native_str_bytes(key), &word, sizeof word), 0);
        seen[word] = true;
        if (count++ == 0) {
            saved = key;
            saved_word = word;
        } else {
            run_native_str_drop(key);
        }
    }
    RUN_ASSERT_EQ(count, N);
    run_native_object_drop(map);
    RUN_ASSERT_EQ(memcmp(run_native_str_bytes(saved), &saved_word, sizeof saved_word), 0);
    run_native_str_drop(saved);
}

static void test_native_map_owned_value(void) {
    int64_t map = run_native_map_new(RUN_NATIVE_WORD, RUN_NATIVE_STRING, 0);
    int64_t text = run_native_str_from_bytes("a\0b", 3);
    run_native_map_set(0, map, 1, text);
    run_native_str_drop(text);
    text = run_native_map_get(map, 1);
    run_native_map_set(0, map, 1, text);
    run_native_str_drop(text);
    text = run_native_map_entry(map, run_native_map_next(map, 0), 1);
    run_native_map_set(0, map, 1, 0);
    RUN_ASSERT(run_native_map_has(map, 1));
    RUN_ASSERT_EQ(run_native_map_get(map, 1), 0);
    run_native_object_drop(map);
    RUN_ASSERT_EQ(run_native_str_len(text), 3);
    RUN_ASSERT_EQ(memcmp(run_native_str_bytes(text), "a\0b", 3), 0);
    run_native_str_drop(text);
}

static int64_t boxed_string(void) {
    int64_t key = run_native_object_new(2);
    run_native_object_init(key, 0, RUN_NATIVE_WORD, 3);
    run_native_object_init(key, 1, RUN_NATIVE_STRING, run_native_str_from_bytes("key", 3));
    return key;
}

static void test_native_map_dynamic_key(void) {
    int64_t map = run_native_map_new(RUN_NATIVE_OBJECT, RUN_NATIVE_OBJECT, 1);
    int64_t key = boxed_string();
    int64_t value = run_native_object_new(1);
    run_native_object_init(value, 0, RUN_NATIVE_WORD, 91);
    run_native_map_set(0, map, key, value);
    run_native_object_drop(value);
    run_native_object_drop(key);
    key = boxed_string();
    int64_t view = run_native_value_copy(RUN_NATIVE_OBJECT, map, 1);
    int64_t result = run_native_map_get(view, key);
    RUN_ASSERT(run_native_object_read_only(result));
    RUN_ASSERT_EQ(run_native_object_get(result, 0), 91);
    RUN_ASSERT(run_native_map_delete(map, key));
    run_native_object_drop(key);
    run_native_object_drop(view);
    run_native_object_drop(map);
    RUN_ASSERT_EQ(run_native_object_get(result, 0), 91);
    run_native_object_drop(result);
}

static void test_native_map_unique_children(void) {
    int64_t map = run_native_map_new(RUN_NATIVE_WORD, RUN_NATIVE_SLICE, 1);
    int64_t frame = run_native_slice_frame_open(1);
    int64_t slice = run_native_slice_new(RUN_NATIVE_SLICE_WORD, 2);
    run_native_slice_append_owned(slice, 37);
    run_native_slice_adopt(frame, 0, slice, 1);
    run_native_map_set(frame, map, 1, slice);
    run_native_slice_frame_close(frame);
    slice = run_native_map_get(map, 1);
    run_native_map_set(0, map, 1, slice);
    run_native_slice_drop(slice);
    slice = run_native_map_get(map, 1);
    RUN_ASSERT_EQ(run_native_slice_get(slice, 0), 37);
    run_native_slice_drop(slice);
    RUN_ASSERT(run_native_map_delete(map, 1));
    run_native_object_drop(map);

    map = run_native_map_new(RUN_NATIVE_WORD, RUN_NATIVE_REF, 1);
    frame = run_native_slice_frame_open(1);
    int64_t ref = run_native_ref_alloc(frame, RUN_NATIVE_WORD, 50);
    run_native_value_adopt(frame, 0, RUN_NATIVE_REF, ref, 1);
    run_native_map_set(frame, map, 1, ref);
    run_native_slice_frame_close(frame);
    ref = run_native_map_get(map, 1);
    run_native_map_set(0, map, 1, ref);
    run_native_value_drop(RUN_NATIVE_REF, ref);
    ref = run_native_map_get(map, 1);
    RUN_ASSERT_EQ(run_native_ref_load(ref), 50);
    run_native_value_drop(RUN_NATIVE_REF, ref);
    run_native_object_drop(map);
}

static int64_t channel_drops;
static void track_channel_drop(void *elem) {
    channel_drops += *(int64_t *)elem;
}

static void test_native_map_channels(void) {
    int64_t map = run_native_map_new(RUN_NATIVE_WORD, RUN_NATIVE_CHANNEL, 0);
    channel_drops = 0;
    for (int64_t i = 1; i <= 3; ++i) {
        run_chan_t *ch = run_chan_new_managed(sizeof i, 1, track_channel_drop);
        run_chan_send(ch, &i);
        run_native_map_set(0, map, i % 2, (int64_t)(intptr_t)ch);
        run_chan_release(ch);
    }
    RUN_ASSERT_EQ(channel_drops, 1);
    RUN_ASSERT(run_native_map_delete(map, 0));
    RUN_ASSERT_EQ(channel_drops, 3);
    int64_t last = run_native_map_get(map, 1);
    run_native_object_drop(map);
    RUN_ASSERT_EQ(channel_drops, 3);
    run_native_value_drop(RUN_NATIVE_CHANNEL, last);
    RUN_ASSERT_EQ(channel_drops, 6);
}

void run_test_map(void) {
    TEST_SUITE("run_map");
    RUN_TEST(test_zero_map);
    RUN_TEST(test_map_create_free);
    RUN_TEST(test_native_map_growth);
    RUN_TEST(test_native_map_owned_value);
    RUN_TEST(test_native_map_dynamic_key);
    RUN_TEST(test_native_map_unique_children);
    RUN_TEST(test_native_map_channels);
    RUN_TEST(test_clustered_map_churn);
    RUN_TEST(test_resize_aliased_input);
    RUN_TEST(test_map_set_get);
    RUN_TEST(test_map_update);
    RUN_TEST(test_map_delete);
    RUN_TEST(test_map_many_entries);
    RUN_TEST(test_map_iteration);
    RUN_TEST(test_any_keys);
    RUN_TEST(test_interface_key_identity);
    RUN_TEST(test_any_value_iteration_alignment);
}
