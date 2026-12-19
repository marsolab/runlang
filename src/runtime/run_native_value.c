#include "run_native_value.h"

#include "run_chan.h"
#include "run_native_slice.h"
#include "run_native_string.h"
#include "run_owner.h"

#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef run_native_cell_t cell;

/* An object's own allocation is unique. Copying a value copies its fields,
 * including borrowing slice headers and checked addresses. A native resource
 * additionally stores its generational token in the wrapper. */
typedef struct {
    size_t count;
    bool read_only;
    uint64_t origin;
    run_gen_ref_t resource;
    cell fields[];
} object;

typedef struct {
    void *ptr;
    void (*destroy)(void *);
    run_visit_fn visit;
} resource;

typedef struct {
    run_gen_ref_t root;
    int64_t slice_kind;
    bool read_only;
    size_t length;
    size_t path[];
} reference;

typedef struct value_root {
    cell value;
    struct value_root *next;
    int64_t depth;
    bool active, temporary;
} value_root;

typedef struct {
    size_t count;
    value_root *active;
    value_root slots[];
} value_frame;

static _Noreturn void fail(const char *reason) {
    fprintf(stderr, "run: %s\n", reason);
    abort();
}

static int64_t handle(const void *p) {
    return (int64_t)(uintptr_t)p;
}

static size_t size_for(size_t base, uint64_t count, size_t width) {
    if (count > (SIZE_MAX - base) / width)
        fail("native allocation size overflow");
    return base + (size_t)count * width;
}

static object *as_object(int64_t obj) {
    if (!obj)
        fail("missing native record");
    return (object *)(uintptr_t)obj;
}

static cell *field(object *obj, uint64_t index) {
    if (index >= obj->count)
        fail("invalid native field index");
    return &obj->fields[index];
}

static reference *as_ref(int64_t value) {
    if (!value)
        fail("invalid null reference");
    return (reference *)(uintptr_t)value;
}

static reference *new_ref(size_t count) {
    reference *r = calloc(1, size_for(sizeof(*r), count, sizeof(size_t)));
    if (!r)
        fail("out of memory allocating reference");
    r->slice_kind = -1;
    r->length = count;
    return r;
}

static reference *copy_ref(reference *src, bool read_only, size_t extra) {
    reference *dst = new_ref(src->length + extra);
    dst->root = run_gen_ref_borrow(src->root);
    dst->read_only = read_only || src->read_only;
    dst->slice_kind = src->slice_kind;
    memcpy(dst->path, src->path, src->length * sizeof(size_t));
    return dst;
}

static bool visit_record(void *ptr, run_move_target_t *target) {
    object *o = ptr;
    if (run_owner_visit_ref(&o->resource, target))
        return true;
    for (size_t i = 0; i < o->count; ++i) {
        if (run_native_cell_visit(&o->fields[i], target))
            return true;
    }
    return false;
}

int64_t run_native_object_new(int64_t count) {
    size_t size = size_for(sizeof(object), (uint64_t)count, sizeof(cell));
    object *o = run_gen_alloc(size);
    o->count = (size_t)count;
    run_gen_set_element_visitor(o, size, visit_record);
    return handle(o);
}

void run_native_object_drop(int64_t obj) {
    if (obj)
        run_gen_free(as_object(obj));
}

static bool visit_resource(void *ptr, run_move_target_t *target) {
    resource *r = ptr;
    if (r->visit)
        return r->visit(r->ptr, target);
    if (!target && r->destroy && r->ptr)
        r->destroy(r->ptr);
    return false;
}

static int64_t new_resource(resource data) {
    int64_t obj = run_native_object_new(0);
    resource *r = run_gen_alloc(sizeof(*r));
    *r = data;
    run_gen_set_element_visitor(r, sizeof(*r), visit_resource);
    if (!data.visit)
        run_gen_mark_drop_only(r);
    as_object(obj)->resource = run_gen_ref_owned(r);
    return obj;
}

int64_t run_native_object_resource(void *pointer, void (*destroy)(void *)) {
    return new_resource((resource){.ptr = pointer, .destroy = destroy});
}

int64_t run_native_object_resource_visit(void *pointer, run_visit_fn visit) {
    return new_resource((resource){.ptr = pointer, .visit = visit});
}

bool run_native_object_read_only(int64_t obj) {
    return as_object(obj)->read_only;
}

void *run_native_object_ptr(int64_t obj) {
    object *o = as_object(obj);
    if (!o->resource.ptr)
        fail("invalid native resource");
    return ((resource *)run_gen_ref_deref(o->resource))->ptr;
}

void run_native_object_release_resource(int64_t obj) {
    object *o = as_object(obj);
    (void)run_native_object_ptr(obj);
    run_gen_free(o->resource.ptr);
}

/* A read snapshots the bytes but still denotes the same boxed key. Keep
 * the original allocation epoch (never an unchecked pointer). A binding or
 * assignment, in contrast, creates an independently owned value. */
static uint64_t identity(object *o) {
    return o->origin ? o->origin : run_gen_get(o);
}

uint64_t run_native_dynamic_identity(int64_t value) {
    object *o = as_object(value);
    cell payload = *field(o, 1);
    if (payload.kind == RUN_NATIVE_REF && payload.word) {
        reference *r = as_ref(payload.word);
        return (uint64_t)(uintptr_t)r->root.ptr ^ r->root.generation;
    }
    return identity(o);
}

static cell copy_cell(cell src, bool read_only, bool snapshot) {
    if (!src.word)
        return src;
    switch (src.kind) {
    case RUN_NATIVE_CHANNEL:
        run_chan_retain((run_chan_t *)(uintptr_t)src.word);
        break;
    case RUN_NATIVE_WORD:
        break;
    case RUN_NATIVE_STRING:
        run_native_str_retain(src.word);
        break;
    case RUN_NATIVE_SLICE:
        src.word = run_native_slice_copy(src.word, read_only);
        break;
    case RUN_NATIVE_OBJECT: {
        object *o = as_object(src.word);
        src.word = run_native_object_new((int64_t)o->count);
        object *copy = as_object(src.word);
        copy->read_only = o->read_only || read_only;
        if (snapshot)
            copy->origin = identity(o);
        copy->resource = run_gen_ref_borrow(o->resource);
        for (size_t i = 0; i < o->count; ++i)
            copy->fields[i] = copy_cell(o->fields[i], read_only, snapshot);
        break;
    }
    case RUN_NATIVE_REF:
        src.word = handle(copy_ref(as_ref(src.word), read_only, 0));
        break;
    default:
        fail("invalid native value kind");
    }
    return src;
}

cell run_native_cell_copy(cell src, bool read_only) {
    return copy_cell(src, read_only, false);
}

int64_t run_native_value_copy(int64_t kind, int64_t value, int64_t read_only) {
    return copy_cell((cell){kind, value}, read_only != 0, true).word;
}

bool run_native_cell_visit(cell *c, run_move_target_t *target) {
    if (!c->word)
        return false;
    switch (c->kind) {
    case RUN_NATIVE_CHANNEL:
        if (!target)
            run_chan_release((run_chan_t *)(uintptr_t)c->word);
        break;
    case RUN_NATIVE_WORD:
        break;
    case RUN_NATIVE_STRING:
        if (!target)
            run_native_str_drop(c->word);
        break;
    case RUN_NATIVE_SLICE:
        if (target)
            return run_owner_visit_slice(run_native_slice_ptr(c->word), target);
        run_native_slice_drop(c->word);
        break;
    case RUN_NATIVE_OBJECT:
        if (target) {
            object *o = as_object(c->word);
            if (!target->value)
                return run_owner_contains(o, target->destination);
            return visit_record(o, target);
        }
        run_native_object_drop(c->word);
        break;
    case RUN_NATIVE_REF: {
        reference *r = as_ref(c->word);
        if (target)
            return run_owner_visit_ref(&r->root, target);
        run_owner_visit_ref(&r->root, NULL);
        free(r);
        break;
    }
    default:
        fail("invalid native value kind");
    }
    if (!target)
        *c = (cell){0};
    return false;
}

void run_native_value_drop(int64_t kind, int64_t value) {
    cell c = {kind, value};
    run_native_cell_visit(&c, NULL);
}

/* Ownership only travels with matching generations. Search the outgoing
 * value first (self assignment/ranges), then temporaries and deeper scopes.
 * A destination within the proposed owner must remain a checked borrow. */
typedef struct {
    value_frame *frame;
    int64_t depth;
    cell *outgoing;
    const void *destination;
} transfer;

static void claim_target(transfer *x, void *ptr, bool slice) {
    run_move_target_t t = {ptr, slice, x->destination};
    if (x->outgoing && run_native_cell_visit(x->outgoing, &t))
        return;
    if (!x->frame)
        return;
    for (value_root *r = x->frame->active; r; r = r->next) {
        if ((r->temporary || r->depth > x->depth) && run_native_cell_visit(&r->value, &t))
            return;
    }
}

static void claim_ref(transfer *x, run_gen_ref_t *r) {
    if (r->ptr && r->ownership == RUN_REF_ROOT_ALIAS)
        claim_target(x, r, false);
}

static void claim(transfer *x, cell *c) {
    if (!c->word)
        return;
    if (c->kind == RUN_NATIVE_SLICE) {
        run_slice_t *s = run_native_slice_ptr(c->word);
        if (s->ptr && !s->owns_storage)
            claim_target(x, s, true);
    } else if (c->kind == RUN_NATIVE_REF) {
        claim_ref(x, &as_ref(c->word)->root);
    } else if (c->kind == RUN_NATIVE_OBJECT) {
        object *o = as_object(c->word);
        claim_ref(x, &o->resource);
        for (size_t i = 0; i < o->count; ++i)
            claim(x, &o->fields[i]);
    }
}

void run_native_cell_take(cell *from, cell *to, const void *destination) {
    claim(&(transfer){.outgoing = from, .destination = destination}, to);
}

void run_native_cell_claim(int64_t frame, cell *value, int64_t depth, const void *destination) {
    claim(&(transfer){(value_frame *)(uintptr_t)frame, depth, NULL, destination}, value);
}

static void store_copy(int64_t frame, cell *dst, cell src, int64_t depth, const void *destination) {
    cell copy = run_native_cell_copy(src, false);
    claim(&(transfer){(value_frame *)(uintptr_t)frame, depth, dst, destination}, &copy);
    run_native_cell_visit(dst, NULL);
    *dst = copy;
}

void run_native_cell_store(int64_t frame, cell *dst, cell src, int64_t depth) {
    store_copy(frame, dst, src, depth, dst);
}

void run_native_object_init(int64_t obj, int64_t index, int64_t kind, int64_t owned) {
    cell *dst = field(as_object(obj), (uint64_t)index);
    if (dst->word || dst->kind)
        fail("native field already initialized");
    *dst = (cell){kind, owned};
}

int64_t run_native_object_get(int64_t obj, int64_t index) {
    return field(as_object(obj), (uint64_t)index)->word;
}

void run_native_object_put(int64_t frame, int64_t obj, int64_t index, int64_t kind, int64_t value,
                           int64_t depth) {
    run_native_cell_store(frame, field(as_object(obj), (uint64_t)index), (cell){kind, value},
                          depth);
}

void run_native_object_set(int64_t obj, int64_t index, int64_t kind, int64_t value) {
    run_native_object_put(0, obj, index, kind, value, 0);
}

/* String-only functions use the smaller string frame. The slice frame also
 * owns records, checked reference descriptors and their nested storage, so a
 * return can take a slice from a record and vice versa. */
int64_t run_native_slice_frame_open(int64_t slots) {
    size_t size = size_for(sizeof(value_frame), (uint64_t)slots, sizeof(value_root));
    value_frame *f = calloc(1, size);
    if (!f)
        fail("out of memory allocating native frame");
    f->count = (size_t)slots;
    return handle(f);
}

static value_frame *frame_ptr(int64_t frame) {
    if (!frame)
        fail("missing native value frame");
    return (value_frame *)(uintptr_t)frame;
}

static value_root *root_at(int64_t frame, int64_t slot) {
    value_frame *f = frame_ptr(frame);
    if ((uint64_t)slot >= f->count)
        fail("invalid native frame slot");
    value_root *r = &f->slots[slot];
    if (!r->active) {
        r->active = true;
        r->next = f->active;
        f->active = r;
    }
    return r;
}

int64_t run_native_value_adopt(int64_t frame, int64_t slot, int64_t kind, int64_t owned,
                               int64_t depth) {
    value_root *r = root_at(frame, slot);
    cell v = {kind, owned};
    /* A reference-counted channel can transfer a second reference to the same handle. */
    if (r->value.word && r->value.kind == kind && r->value.word == owned &&
        kind >= RUN_NATIVE_SLICE && kind != RUN_NATIVE_CHANNEL)
        fail("native value already adopted");
    run_native_cell_take(&r->value, &v, NULL);
    run_native_cell_visit(&r->value, NULL);
    r->value = v;
    r->temporary = true;
    r->depth = depth;
    return owned;
}

int64_t run_native_value_store(int64_t frame, int64_t slot, int64_t kind, int64_t value,
                               int64_t depth) {
    value_root *r = root_at(frame, slot);
    /* Frame slots live in a separate ledger. They cannot form an owning
     * back edge into a moved value, even when the value is a growing slice. */
    store_copy(frame, &r->value, (cell){kind, value}, depth, NULL);
    r->temporary = false;
    r->depth = depth;
    return r->value.word;
}

int64_t run_native_value_escape(int64_t frame, int64_t kind, int64_t value) {
    cell copy = run_native_cell_copy((cell){kind, value}, false);
    run_native_cell_claim(frame, &copy, INT64_MIN, NULL);
    return copy.word;
}

int64_t run_native_slice_adopt(int64_t frame, int64_t index, int64_t owned, int64_t depth) {
    return run_native_value_adopt(frame, index, RUN_NATIVE_SLICE, owned, depth);
}

int64_t run_native_slice_store(int64_t frame, int64_t index, int64_t src, int64_t depth) {
    return run_native_value_store(frame, index, RUN_NATIVE_SLICE, src, depth);
}

int64_t run_native_slice_borrow(int64_t frame, int64_t index, int64_t src, int64_t depth) {
    int64_t value = run_native_slice_copy(src, false);
    value_root *r = root_at(frame, index);
    run_native_cell_visit(&r->value, NULL);
    r->value = (cell){RUN_NATIVE_SLICE, value};
    r->temporary = false;
    r->depth = depth;
    return value;
}

int64_t run_native_slice_escape(int64_t frame, int64_t src) {
    return run_native_value_escape(frame, RUN_NATIVE_SLICE, src);
}

void run_native_slice_frame_leave(int64_t frame, int64_t depth) {
    value_root **link = &frame_ptr(frame)->active;
    while (*link) {
        value_root *r = *link;
        if (r->depth >= depth) {
            *link = r->next;
            run_native_cell_visit(&r->value, NULL);
            *r = (value_root){0};
        } else {
            link = &r->next;
        }
    }
}

void run_native_slice_frame_close(int64_t frame) {
    run_native_slice_frame_leave(frame, INT64_MIN);
    free(frame_ptr(frame));
}

int64_t run_native_object_ref(int64_t obj, int64_t index, int64_t read_only) {
    object *o = as_object(obj);
    (void)field(o, (uint64_t)index);
    reference *r = new_ref(1);
    r->root = run_gen_ref_create(o);
    r->path[0] = (size_t)index;
    r->read_only = read_only != 0;
    return handle(r);
}

int64_t run_native_ref_alloc(int64_t frame, int64_t kind, int64_t initial) {
    int64_t obj = run_native_object_new(1);
    run_native_object_put(frame, obj, 0, kind, initial, 0);
    reference *r = new_ref(1);
    r->root = run_gen_ref_owned(as_object(obj));
    return handle(r);
}

int64_t run_native_ref_slice(int64_t slice, int64_t index, int64_t read_only) {
    run_slice_t *s = run_native_slice_ptr(slice);
    size_t i = (uint64_t)index > SIZE_MAX ? SIZE_MAX : (size_t)index;
    reference *r = new_ref(0);
    r->root = read_only ? run_slice_ref(s, i) : run_slice_ref_mut(s, i);
    r->slice_kind = run_native_slice_kind(slice);
    r->read_only = read_only != 0 || s->read_only;
    return handle(r);
}

int64_t run_native_ref_project(int64_t ref, int64_t index, int64_t read_only) {
    reference *parent = as_ref(ref);
    if ((uint64_t)index > SIZE_MAX)
        fail("invalid native projection");
    reference *r = copy_ref(parent, read_only != 0, 1);
    r->root.ownership = RUN_REF_BORROWED;
    r->path[parent->length] = (size_t)index;
    return handle(r);
}

typedef struct {
    void *ptr;
    int64_t kind;
    bool byte;
} location;

static location resolve(reference *r, bool write) {
    void *base = run_gen_ref_deref(r->root);
    if (write && r->read_only)
        fail("cannot mutate a read-only reference");
    if (r->slice_kind >= 0 && !r->length)
        return (location){base, run_native_slice_value_kind(r->slice_kind),
                          r->slice_kind == RUN_NATIVE_SLICE_BYTE};
    object *o;
    if (r->slice_kind >= 0) {
        if (r->slice_kind != RUN_NATIVE_SLICE_OBJECT)
            fail("field access on a scalar element");
        o = as_object(*(const int64_t *)base);
    } else {
        o = base;
    }
    for (size_t i = 0; i < r->length; ++i) {
        cell *p = field(o, r->path[i]);
        if (i + 1 == r->length)
            return (location){&p->word, p->kind, false};
        if (p->kind != RUN_NATIVE_OBJECT)
            fail("field access on a scalar");
        o = as_object(p->word);
    }
    fail("invalid native address");
}

static int64_t read_word(location loc) {
    return loc.byte ? *(const uint8_t *)loc.ptr : *(const int64_t *)loc.ptr;
}

void run_native_ref_check(int64_t ref, int64_t write) {
    (void)resolve(as_ref(ref), write != 0);
}

int64_t run_native_ref_get(int64_t ref, int64_t write) {
    return read_word(resolve(as_ref(ref), write != 0));
}

int64_t run_native_ref_load(int64_t ref) {
    reference *r = as_ref(ref);
    location loc = resolve(r, false);
    return run_native_value_copy(loc.kind, read_word(loc), r->read_only);
}

int64_t run_native_ref_field_load(int64_t ref, int64_t index) {
    reference *r = as_ref(ref);
    location loc = resolve(r, false);
    if (loc.kind != RUN_NATIVE_OBJECT)
        fail("field access on a scalar");
    object *o = as_object(read_word(loc));
    cell *member = field(o, (uint64_t)index);
    return run_native_value_copy(member->kind, member->word, r->read_only || o->read_only);
}

void run_native_ref_set(int64_t frame, int64_t ref, int64_t kind, int64_t value) {
    location loc = resolve(as_ref(ref), true);
    if (kind != loc.kind)
        fail("incompatible native store");
    if (loc.byte) {
        *(uint8_t *)loc.ptr = (uint8_t)value;
        return;
    }
    cell old = {kind, read_word(loc)};
    cell copy = run_native_cell_copy((cell){kind, value}, false);
    claim(&(transfer){(value_frame *)(uintptr_t)frame, 0, &old, loc.ptr}, &copy);
    run_native_cell_visit(&old, NULL);
    *(int64_t *)loc.ptr = copy.word;
}

/* A mutable builder can transfer storage from one of its fields. A copied
 * header elsewhere is still only a borrow and cannot donate the allocation. */
void run_native_ref_move(int64_t frame, int64_t ref, int64_t source) {
    location dst = resolve(as_ref(ref), true);
    location src = resolve(as_ref(source), true);
    if (src.kind != dst.kind || src.byte || dst.byte)
        fail("incompatible native field transfer");
    cell from = {src.kind, read_word(src)};
    cell to = {dst.kind, read_word(dst)};
    cell copy = run_native_cell_copy(from, false);
    run_native_cell_take(&from, &copy, dst.ptr);
    claim(&(transfer){(value_frame *)(uintptr_t)frame, 0, &to, dst.ptr}, &copy);
    run_native_cell_visit(&to, NULL);
    *(int64_t *)dst.ptr = copy.word;
}

void run_native_require_some(int64_t tag) {
    run_require_present(tag != 0);
}

/* Dynamic values have four header cells (concrete ID, value or checked
 * reference, access mode, view ID), then an address and receiver convention
 * per method. The emitted indirect instruction uses the static signature. */
int64_t run_native_dynamic_project(int64_t source, int64_t view, int64_t methods) {
    if ((uint64_t)methods > (INT64_MAX - 5) / 2)
        fail("invalid native method count");
    object *from = as_object(source);
    int64_t result = run_native_object_new(5 + 2 * methods);
    object *to = as_object(result);
    to->read_only = from->read_only;
    to->origin = identity(from);
    for (int i = 0; i < 3; ++i)
        to->fields[i] = run_native_cell_copy(*field(from, i), false);
    to->fields[3].word = view;
    to->fields[to->count - 1] = run_native_cell_copy(*field(from, from->count - 1), false);
    return result;
}

int64_t run_native_dynamic_name(int64_t source) {
    object *o = as_object(source);
    return field(o, o->count - 1)->word;
}

int64_t run_native_dynamic_get(int64_t source) {
    object *o = as_object(source);
    cell payload = *field(o, 1);
    if (payload.kind == RUN_NATIVE_REF)
        return run_native_ref_load(payload.word);
    return run_native_cell_copy(payload, o->read_only).word;
}

static double float_value(int64_t word, bool single) {
    if (single) {
        uint32_t bits = (uint32_t)word;
        float value;
        memcpy(&value, &bits, sizeof(value));
        return value;
    }
    double value;
    memcpy(&value, &word, sizeof(value));
    return value;
}

int64_t run_native_float_to_int(int64_t word, int64_t unsigned_result, int64_t single) {
    double d = float_value(word, single != 0);
    if (unsigned_result) {
        if (!(d > -1.0 && d < 0x1p64))
            fail("floating point value outside unsigned integer range");
        return (int64_t)(uint64_t)d;
    }
    if (!(d >= -0x1p63 && d < 0x1p63))
        fail("floating point value outside signed integer range");
    return (int64_t)d;
}

int64_t run_native_int_to_float(int64_t value, int64_t unsigned_input, int64_t single) {
    if (single) {
        float f = unsigned_input ? (float)(uint64_t)value : (float)value;
        uint32_t bits;
        memcpy(&bits, &f, sizeof(bits));
        return bits;
    }
    double d = unsigned_input ? (double)(uint64_t)value : (double)value;
    int64_t bits;
    memcpy(&bits, &d, sizeof(bits));
    return bits;
}

int64_t run_native_dynamic_equal(int64_t a, int64_t b) {
    if (run_native_object_get(a, 0) != run_native_object_get(b, 0))
        return 0;
    cell x = *field(as_object(a), 1);
    cell y = *field(as_object(b), 1);
    if (x.kind != y.kind)
        return 0;
    int64_t tag = run_native_object_get(a, 0);
    if (tag == 10 || tag == 11)
        return float_value(x.word, tag == 11) == float_value(y.word, tag == 11);
    if (tag >= 256 && x.kind != RUN_NATIVE_REF)
        return identity(as_object(a)) == identity(as_object(b));
    if (x.kind == RUN_NATIVE_STRING)
        return run_native_str_equal(x.word, y.word);
    if (x.kind == RUN_NATIVE_REF && x.word && y.word) {
        reference *l = as_ref(x.word), *r = as_ref(y.word);
        return l->root.ptr == r->root.ptr && l->root.generation == r->root.generation &&
               l->length == r->length && !memcmp(l->path, r->path, l->length * sizeof(size_t));
    }
    return x.word == y.word;
}

void run_native_dynamic_require(int64_t ok, int64_t name, int64_t primitive) {
    if (!ok) {
        fprintf(stderr, "run: %s value does not contain %.*s\n", primitive ? "any" : "dynamic",
                (int)run_native_str_len(name), run_native_str_bytes(name));
        abort();
    }
}

/* Capture the receiver first. Only dereference it after evaluating every
 * argument, which may replace the local or grow its backing slice. */
int64_t run_native_dispatch_prepare(int64_t obj, int64_t index) {
    object *o = as_object(obj);
    if ((uint64_t)index > (SIZE_MAX - 5) / 2)
        fail("invalid native method index");
    size_t offset = 4 + 2 * (size_t)index;
    int64_t p = run_native_object_new(3);
    if (!field(o, 0)->word)
        return p;
    int64_t mode = field(o, offset + 1)->word;
    cell value = *field(o, 1);
    bool ro = o->read_only || field(o, 2)->word == 2;
    int64_t ref = value.kind == RUN_NATIVE_REF
                      ? run_native_value_copy(RUN_NATIVE_REF, value.word, ro)
                      : run_native_object_ref(obj, 1, ro);
    run_native_object_init(p, 0, RUN_NATIVE_WORD, field(o, offset)->word);
    run_native_object_init(p, 1, RUN_NATIVE_REF, ref);
    run_native_object_init(p, 2, RUN_NATIVE_WORD, mode);
    return p;
}

int64_t run_native_dispatch_receiver(int64_t frame, int64_t slot, int64_t prepared, int64_t depth) {
    int64_t ref = run_native_object_get(prepared, 1);
    if (!ref)
        fail("method call on empty interface");
    reference *r = as_ref(ref);
    int64_t mode = run_native_object_get(prepared, 2);
    if (mode == 1 && r->read_only)
        fail("cannot call mutating method through read-only interface");
    location loc = resolve(r, mode == 1);
    if (mode) {
        r->read_only |= mode == 2;
        return ref;
    }
    int64_t value = run_native_value_copy(loc.kind, read_word(loc), r->read_only);
    if (loc.kind == RUN_NATIVE_WORD)
        return value;
    return run_native_value_adopt(frame, slot, loc.kind, value, depth);
}
