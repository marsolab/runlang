#include "run_native_maps.h"

#include "run_map.h"
#include "run_native_string.h"
#include "run_native_value.h"
#include "run_owner.h"

#include <stdio.h>
#include <stdlib.h>

typedef run_native_cell_t cell;

typedef struct {
    run_owner_map_t entries;
    int64_t key_kind;
    int64_t value_kind;
} native_map;

static _Noreturn void fail(const char *reason) {
    fprintf(stderr, "run: %s\n", reason);
    abort();
}

static uint64_t hash_text(int64_t word) {
    return run_hash_int(run_native_str_bytes(word), (size_t)run_native_str_len(word));
}

/* Native dynamic values carry a concrete type stamp and an active payload.
 * Hash string bytes, never the descriptor. A checked reference's descriptor
 * also changes on a copy. Hash its checked root; equality checks the path. */
static uint64_t hash_key(const void *ptr, size_t size) {
    (void)size;
    const cell *key = ptr;
    if (key->kind == RUN_NATIVE_WORD)
        return run_hash_int(&key->word, sizeof(key->word));
    if (key->kind == RUN_NATIVE_STRING)
        return hash_text(key->word);
    int64_t stamp = run_native_object_get(key->word, 0);
    int64_t word = run_native_object_get(key->word, 1);
    uint64_t hash = (uint64_t)stamp * UINT64_C(0x9e3779b97f4a7c15);
    if (stamp >= 256) {
        uint64_t identity = run_native_dynamic_identity(key->word);
        return hash ^ run_hash_int(&identity, sizeof(identity));
    }
    if (stamp == 0)
        return hash;
    if (stamp == 3)
        return hash ^ hash_text(word);
    /* Positive and negative floating zeros compare equal. */
    if (stamp == 10 && ((uint64_t)word << 1) == 0)
        word = 0;
    if (stamp == 11)
        word = ((uint32_t)word << 1) == 0 ? 0 : (uint32_t)word;
    return hash ^ run_hash_int(&word, sizeof(word));
}

static bool equal_key(const void *a, const void *b, size_t size) {
    (void)size;
    const cell *x = a;
    const cell *y = b;
    if (x->kind == RUN_NATIVE_WORD)
        return x->word == y->word;
    if (x->kind == RUN_NATIVE_STRING)
        return run_native_str_equal(x->word, y->word);
    return run_native_dynamic_equal(x->word, y->word);
}

static bool visit_cell(void *ptr, run_move_target_t *target) {
    return run_native_cell_visit(ptr, target);
}

static bool visit_map(void *ptr, run_move_target_t *target) {
    native_map *m = ptr;
    /* A new entry has no bucket until after its values have been claimed. */
    if (target && !target->value && target->destination == m)
        return true;
    bool found = run_owner_map_entries(&m->entries, target);
    if (!target)
        free(m);
    return found;
}

static native_map *checked(int64_t map, bool write) {
    if (!map)
        fail("null pointer dereference");
    native_map *m = run_native_object_ptr(map);
    if (write && run_native_object_read_only(map))
        fail("cannot mutate a read-only map");
    return m;
}

int64_t run_native_map_new(int64_t key_kind, int64_t value_kind, int64_t unique) {
    native_map *m = malloc(sizeof(*m));
    if (!m)
        fail("out of memory allocating native map");
    m->key_kind = key_kind;
    m->value_kind = value_kind;
    m->entries = (run_owner_map_t){
        .map = run_map_new(sizeof(cell), sizeof(cell), hash_key, equal_key),
        .key_visit = key_kind == RUN_NATIVE_WORD ? NULL : visit_cell,
        .value_visit = value_kind == RUN_NATIVE_WORD ? NULL : visit_cell,
        .has_unique_children = unique != 0,
    };
    return run_native_object_resource_visit(m, visit_map);
}

int64_t run_native_map_len(int64_t map) {
    return (int64_t)run_map_len(checked(map, false)->entries.map);
}

int64_t run_native_map_has(int64_t map, int64_t key) {
    native_map *m = checked(map, false);
    return run_map_has(m->entries.map, &(cell){m->key_kind, key});
}

int64_t run_native_map_get(int64_t map, int64_t key) {
    native_map *m = checked(map, false);
    cell *slot = run_map_value_slot(m->entries.map, &(cell){m->key_kind, key});
    return slot ? run_native_value_copy(slot->kind, slot->word, run_native_object_read_only(map))
                : 0;
}

void run_native_map_set(int64_t frame, int64_t map, int64_t key, int64_t value) {
    native_map *m = checked(map, true);
    cell k = {m->key_kind, key};
    cell v = {m->value_kind, value};
    cell *slot = run_map_value_slot(m->entries.map, &k);
    if (slot) {
        /* Replacing a subslice of the old value can transfer its backing. */
        run_native_cell_store(frame, slot, v, -1);
        return;
    }
    k.word = run_native_value_copy(k.kind, k.word, false);
    v = run_native_cell_copy(v, false);
    /* Lookup keys borrow payloads from named bindings. Deleting an entry
     * must not free a slice still owned by the original boxed key. */
    run_native_cell_claim(frame, &k, INT64_MAX, m);
    run_native_cell_claim(frame, &v, -1, m);
    /* Robin Hood growth moves the cells as bytes. The table owns exactly
     * one copy of each key and value before and after a resize. */
    run_map_set(m->entries.map, &k, &v);
}

int64_t run_native_map_delete(int64_t map, int64_t key) {
    native_map *m = checked(map, true);
    return run_map_delete_owned(m->entries.map, &(cell){m->key_kind, key}, m->entries.key_visit,
                                m->entries.value_visit);
}

int64_t run_native_map_next(int64_t map, int64_t cursor) {
    native_map *m = checked(map, false);
    run_map_iter_t it = {m->entries.map, (size_t)cursor};
    return run_map_iter_next(&it, NULL, NULL) ? (int64_t)it.index : 0;
}

int64_t run_native_map_entry(int64_t map, int64_t cursor, int64_t value) {
    native_map *m = checked(map, false);
    run_map_iter_t it = {m->entries.map, (size_t)cursor - 1};
    const void *key, *item;
    if (!run_map_iter_next(&it, &key, &item) || it.index != (uint64_t)cursor)
        fail("invalid native map iterator");
    const cell *slot = value ? item : key;
    return run_native_value_copy(slot->kind, slot->word, run_native_object_read_only(map));
}
