#undef NDEBUG
#include "run_owner.h"
#include <assert.h>
#include <string.h>

typedef struct {
    run_interface_table_t header;
    int64_t (*add)(run_interface_t, int64_t);
    int64_t (*read)(run_interface_t);
    run_string_t (*label)(run_interface_t);
} counter_t;
typedef struct {
    run_interface_table_t header;
    int64_t (*read)(run_interface_t);
} reader_t;
typedef struct {
    run_interface_table_t header;
    int64_t (*fill)(run_interface_t, run_slice_t);
} sink_t;

extern run_any_t run_main__dynamic(int64_t);
extern run_any_t run_main__roundTrip(run_any_t);
extern int64_t run_main__asTotal(run_any_t);
extern run_interface_t run_main__total(int64_t);
extern int64_t run_main__update(run_interface_t, int64_t);
extern run_interface_t run_main__narrow(run_interface_t);
typedef struct {
    bool present;
    run_interface_t value;
} optional_counter_t;
extern int64_t run_main__readOptional(optional_counter_t);
extern run_string_t run_main__echo(run_interface_t);
extern int64_t run_main__fill(run_interface_t);

static int64_t add(run_interface_t value, int64_t n) {
    run_interface_check(value, true);
    return *(int64_t *)run_gen_ref_deref(value.data) += n;
}

static int64_t read_value(run_interface_t value) { return *(int64_t *)run_gen_ref_deref(value.data); }
static run_string_t label(run_interface_t value) {
    (void)value;
    return run_string_from_parts("foreign", 7);
}

static int64_t fill(run_interface_t value, run_slice_t bytes) {
    (void)value;
    *(uint8_t *)run_slice_get_mut(&bytes, 2) = 42;
    return bytes.len;
}

int main(void) {
    const int64_t balance = run_alloc_get_count() - run_alloc_get_free_count();
    const run_dynamic_type_t info = {.name = "Foreign"};
    const counter_t table = {{&info, true}, add, read_value, label};
    const sink_t sink = {{&info, false}, fill};
    int64_t n = 39;
    run_interface_t caller = {.data = run_gen_ref_stack(&n), .methods = &table.header};
    assert(run_main__update(caller, 3) == 42 && n == 42);
    run_string_t result = run_main__echo(caller);
    assert(result.len == 8 && !memcmp(result.ptr, "foreign!", 8));
    run_owner_string_drop(&result);
    assert(run_main__readOptional((optional_counter_t){0}) == -1);
    assert(run_main__readOptional((optional_counter_t){true, caller}) == 42);
    run_interface_t narrow = run_main__narrow(caller);
    const reader_t *narrow_ops = (const reader_t *)narrow.methods;
    assert(narrow_ops && narrow_ops->read);
    assert(narrow_ops->read(narrow) == 42);
    run_gen_ref_drop(&narrow.data);
    caller.methods = &sink.header;
    assert(run_main__fill(caller) == 42);

    assert(run_any_as_int(run_main__roundTrip(run_any_int(42))) == 42);
    run_any_t opaque = {.tag = RUN_ANY_INTERFACE, .val.object = caller};
    run_any_t returned = run_main__roundTrip(opaque);
    assert(returned.tag == RUN_ANY_INTERFACE && returned.val.object.methods == caller.methods);
    assert(run_main__asTotal(returned) == -1);
    run_gen_ref_drop(&returned.val.object.data);

    run_any_t dynamic = run_main__dynamic(42);
    assert(dynamic.tag == RUN_ANY_INTERFACE && run_main__asTotal(dynamic) == 42);
    returned = run_main__roundTrip(dynamic);
    run_gen_ref_drop(&dynamic.val.object.data);
    assert(run_main__asTotal(returned) == 42);
    run_gen_ref_drop(&returned.val.object.data);

    run_interface_t value = run_main__total(35);
    const counter_t *ops = (const counter_t *)value.methods;
    assert(ops && ops->header.type_id && ops->header.mutates);
    assert(ops->add(value, 3) == 38);
    assert(ops->read(value) == 38);
    assert(run_main__update(value, 4) == 42);
    assert(ops->read(value) == 42);
    assert(run_main__asTotal((run_any_t){.tag = RUN_ANY_INTERFACE, .val.object = value}) == 42);
    result = ops->label(value);
    assert(result.len == 5 && !memcmp(result.ptr, "total", 5));
    run_owner_string_drop(&result);
    run_interface_t projection = run_main__narrow(value);
    const reader_t *reader = (const reader_t *)projection.methods;
    assert(reader->header.type_id == ops->header.type_id);
    assert(reader->read(projection) == 42);
    run_gen_ref_drop(&projection.data);
    run_gen_ref_drop(&value.data);
    assert(run_alloc_get_count() - run_alloc_get_free_count() == balance);
    return 0;
}
