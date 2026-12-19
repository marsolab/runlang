#include "../run_any.h"
#include "../run_map.h"
#include "test_framework.h"

#include <string.h>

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

void run_test_map(void) {
    TEST_SUITE("run_map");
    RUN_TEST(test_map_create_free);
    RUN_TEST(test_map_set_get);
    RUN_TEST(test_map_update);
    RUN_TEST(test_map_delete);
    RUN_TEST(test_map_many_entries);
    RUN_TEST(test_map_iteration);
    RUN_TEST(test_any_keys);
    RUN_TEST(test_interface_key_identity);
    RUN_TEST(test_any_value_iteration_alignment);
}
