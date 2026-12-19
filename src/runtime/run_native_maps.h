#ifndef RUN_NATIVE_MAPS_H
#define RUN_NATIVE_MAPS_H

#include <stdint.h>

/* Maps use the native object ABI. All arguments borrow. Get and entry transfer
 * one managed result to the caller. A zero get needs the declared type's zero
 * value; has distinguishes missing entries from present zero or null values. */
int64_t run_native_map_new(int64_t key_kind, int64_t value_kind, int64_t unique);
int64_t run_native_map_len(int64_t map);
int64_t run_native_map_get(int64_t map, int64_t key);
void run_native_map_set(int64_t frame, int64_t map, int64_t key, int64_t value);
int64_t run_native_map_has(int64_t map, int64_t key);
int64_t run_native_map_delete(int64_t map, int64_t key);

/* Cursors are one past a live bucket. Start at zero, stop at zero. Never
 * keep an address into the bucket array across evaluation of a loop body. */
int64_t run_native_map_next(int64_t map, int64_t cursor);
int64_t run_native_map_entry(int64_t map, int64_t cursor, int64_t value);

#endif
