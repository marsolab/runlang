#ifndef RUN_NATIVE_VALUE_H
#define RUN_NATIVE_VALUE_H

#include "run_alloc.h"

#include <stdint.h>

/* Private word ABI. The compiler supplies a storage kind, never a source type
 * name. Only managed cells use a runtime descriptor. */
enum {
    RUN_NATIVE_WORD,
    RUN_NATIVE_STRING,
    RUN_NATIVE_SLICE,
    RUN_NATIVE_OBJECT,
    RUN_NATIVE_REF,
    RUN_NATIVE_CHANNEL,
};

typedef struct {
    int64_t kind;
    int64_t word;
} run_native_cell_t;

run_native_cell_t run_native_cell_copy(run_native_cell_t src, bool read_only);
bool run_native_cell_visit(run_native_cell_t *cell, run_move_target_t *target);
void run_native_cell_store(int64_t frame, run_native_cell_t *dst, run_native_cell_t src,
                           int64_t depth);
void run_native_cell_claim(int64_t frame, run_native_cell_t *value, int64_t depth,
                           const void *destination);
void run_native_cell_take(run_native_cell_t *from, run_native_cell_t *to, const void *destination);

/* One ledger per activation shared with the native slice ABI. An adopt
 * consumes a fresh result. A store copies, then claims escaping storage. */
int64_t run_native_value_adopt(int64_t frame, int64_t slot, int64_t kind, int64_t owned,
                               int64_t depth);
int64_t run_native_value_store(int64_t frame, int64_t slot, int64_t kind, int64_t value,
                               int64_t depth);
int64_t run_native_value_escape(int64_t frame, int64_t kind, int64_t value);
int64_t run_native_value_copy(int64_t kind, int64_t value, int64_t read_only);
void run_native_value_drop(int64_t kind, int64_t value);

int64_t run_native_object_new(int64_t count);
void run_native_object_drop(int64_t obj);
void run_native_object_init(int64_t obj, int64_t index, int64_t kind, int64_t owned);
int64_t run_native_object_get(int64_t obj, int64_t index);
void run_native_object_set(int64_t obj, int64_t index, int64_t kind, int64_t value);
void run_native_object_put(int64_t frame, int64_t obj, int64_t index, int64_t kind, int64_t value,
                           int64_t depth);
int64_t run_native_object_resource(void *pointer, void (*destroy)(void *));
/* The visitor owns pointer and releases it when called with a null target. */
int64_t run_native_object_resource_visit(void *pointer, run_visit_fn visit);
bool run_native_object_read_only(int64_t object);
void *run_native_object_ptr(int64_t object);
void run_native_object_release_resource(int64_t object);

/* A reference keeps its root generation even when projecting through a
 * record stored in a slice. Resolving the path again observes reassignment. */
int64_t run_native_object_ref(int64_t obj, int64_t index, int64_t read_only);
int64_t run_native_ref_alloc(int64_t frame, int64_t kind, int64_t initial);
int64_t run_native_ref_slice(int64_t slice, int64_t index, int64_t read_only);
int64_t run_native_ref_project(int64_t ref, int64_t index, int64_t read_only);
int64_t run_native_ref_get(int64_t ref, int64_t write);
int64_t run_native_ref_load(int64_t ref);
int64_t run_native_ref_field_load(int64_t ref, int64_t index);
void run_native_ref_set(int64_t frame, int64_t ref, int64_t kind, int64_t value);
void run_native_ref_check(int64_t ref, int64_t write);
void run_native_ref_move(int64_t frame, int64_t ref, int64_t source);
void run_native_require_some(int64_t tag);
int64_t run_native_float_to_int(int64_t word, int64_t unsigned_result, int64_t single);
int64_t run_native_int_to_float(int64_t value, int64_t unsigned_input, int64_t single);

int64_t run_native_dynamic_project(int64_t source, int64_t view, int64_t methods);
int64_t run_native_dynamic_name(int64_t source);
int64_t run_native_dynamic_get(int64_t source);
/* Nominal key hash input. Reference equality additionally checks the path. */
uint64_t run_native_dynamic_identity(int64_t value);
int64_t run_native_dynamic_equal(int64_t a, int64_t b);
int64_t run_native_dispatch_prepare(int64_t obj, int64_t index);
int64_t run_native_dispatch_receiver(int64_t frame, int64_t slot, int64_t prepared, int64_t depth);
void run_native_dynamic_require(int64_t ok, int64_t name, int64_t primitive);

#endif
