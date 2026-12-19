#ifndef RUN_ANY_H
#define RUN_ANY_H

#include "run_alloc.h"
#include "run_string.h"

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

/* Every typed method table starts with this header. A concrete type has
 * one identity across its different interface views. The checked handle
 * protects borrowed receivers as well as heap-allocated value copies. */
struct run_owner_root;
typedef struct {
    const char *name;
    run_gen_ref_t (*copy)(run_gen_ref_t, bool);
    void (*claim)(run_gen_ref_t, struct run_owner_root *, int);
} run_dynamic_type_t;

typedef struct {
    const run_dynamic_type_t *type_id;
    bool mutates;
} run_interface_table_t;

typedef struct {
    run_gen_ref_t data;
    const run_interface_table_t *methods;
    bool read_only;
    bool by_value;
} run_interface_t;

static inline run_interface_t run_interface_borrow(run_interface_t value, bool read_only) {
    value.data = run_gen_ref_borrow(value.data);
    value.read_only |= read_only;
    return value;
}

static inline void run_interface_check(run_interface_t value, bool mutates) {
    if (!value.methods || !value.data.ptr) {
        fputs("run: method call on empty interface\n", stderr);
        abort();
    }
    if (mutates && value.read_only) {
        fputs("run: cannot call mutating method through read-only interface\n", stderr);
        abort();
    }
    (void)run_gen_ref_deref(value.data);
}

static inline run_interface_t run_interface_require(run_interface_t value, const char *expected) {
    if (!value.methods) {
        fprintf(stderr, "run: dynamic value does not contain %s\n", expected);
        abort();
    }
    return value;
}

typedef enum {
    RUN_ANY_NULL = 0,
    RUN_ANY_INT,
    RUN_ANY_FLOAT,
    RUN_ANY_STRING,
    RUN_ANY_BOOL,
    RUN_ANY_UINT,
    RUN_ANY_INTERFACE,
} run_any_tag_t;

typedef struct {
    run_any_tag_t tag;
    uint8_t bits; /* Numeric width, zero for nonnumeric values. */
    union {
        int64_t i;
        uint64_t u;
        double f;
        run_string_t s;
        bool b;
        run_interface_t object;
    } val;
} run_any_t;

static inline run_any_t run_any_null(void) {
    return (run_any_t){.tag = RUN_ANY_NULL};
}

static inline bool run_any_has_value(run_any_t value) {
    return value.tag != RUN_ANY_NULL;
}

static inline bool run_any_eq(run_any_t a, run_any_t b) {
    if (a.tag != b.tag || a.bits != b.bits)
        return false;
    switch (a.tag) {
    case RUN_ANY_NULL:
        return true;
    case RUN_ANY_INT:
        return a.val.i == b.val.i;
    case RUN_ANY_UINT:
        return a.val.u == b.val.u;
    case RUN_ANY_BOOL:
        return a.val.b == b.val.b;
    case RUN_ANY_FLOAT:
        return a.val.f == b.val.f;
    case RUN_ANY_STRING:
        return run_string_eq(a.val.s, b.val.s);
    case RUN_ANY_INTERFACE: {
        run_interface_t x = a.val.object, y = b.val.object;
        return x.data.ptr == y.data.ptr && x.data.generation == y.data.generation &&
               (x.methods == y.methods ||
                (x.methods && y.methods && x.methods->type_id == y.methods->type_id));
    }
    }
    return false;
}

/* Use the same representation at argument, return and collection boundaries.
 * The numeric width is part of the dynamic type even when C promotes the payload. */
#define RUN_ANY_SCALAR(name, type, kind, width, field)                                             \
    static inline run_any_t run_any_##name(type v) {                                               \
        return (run_any_t){.tag = kind, .bits = width, .val.field = v};                            \
    }                                                                                              \
    static inline bool run_any_is_##name(run_any_t v) {                                            \
        return v.tag == kind && v.bits == width;                                                   \
    }                                                                                              \
    static inline type run_any_as_##name(run_any_t v) {                                            \
        if (!run_any_is_##name(v)) {                                                               \
            fprintf(stderr, "run: any value does not contain " #name "\n");                        \
            abort();                                                                               \
        }                                                                                          \
        return v.val.field;                                                                        \
    }

RUN_ANY_SCALAR(int, int64_t, RUN_ANY_INT, 64, i)
RUN_ANY_SCALAR(i32, int32_t, RUN_ANY_INT, 32, i)
RUN_ANY_SCALAR(i16, int16_t, RUN_ANY_INT, 16, i)
RUN_ANY_SCALAR(i8, int8_t, RUN_ANY_INT, 8, i)
RUN_ANY_SCALAR(uint, uint64_t, RUN_ANY_UINT, 64, u)
RUN_ANY_SCALAR(u32, uint32_t, RUN_ANY_UINT, 32, u)
RUN_ANY_SCALAR(byte, uint8_t, RUN_ANY_UINT, 8, u)
RUN_ANY_SCALAR(float, double, RUN_ANY_FLOAT, 64, f)
RUN_ANY_SCALAR(f32, float, RUN_ANY_FLOAT, 32, f)
RUN_ANY_SCALAR(bool, bool, RUN_ANY_BOOL, 0, b)
RUN_ANY_SCALAR(string, run_string_t, RUN_ANY_STRING, 0, s)

#undef RUN_ANY_SCALAR

#endif
