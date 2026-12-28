#undef NDEBUG
#include "run_owner.h"
#include <assert.h>

typedef struct {
    bool present;
    int64_t value;
} optional_t;
extern bool run_main__contains(run_slice_t, run_any_t);
extern optional_t run_main__index(run_slice_t, run_any_t);
extern void run_main__sortFunc(run_slice_t, int64_t (*)(run_any_t, run_any_t));
extern run_slice_t run_main__chunk(run_slice_t, int64_t);
extern run_slice_t run_main__concat(run_slice_t);

static int64_t compare(run_any_t a, run_any_t b) { return run_any_as_int(a) - run_any_as_int(b); }

int main(void) {
    run_slice_t values = run_slice_new_aligned(sizeof(run_any_t), _Alignof(run_any_t), 3);
    for (int i = 3; i > 0; --i) {
        run_any_t value = run_any_int(i);
        run_slice_append(&values, &value);
    }
    assert(run_main__contains(values, run_any_int(2)));
    assert(!run_main__contains(values, run_any_byte(2)));
    optional_t first = run_main__index(values, run_any_int(1));
    assert(first.present && first.value == 2);
    assert(!run_main__index(values, run_any_null()).present);
    run_main__sortFunc(values, compare);
    assert(run_any_as_int(*(run_any_t *)run_slice_get(&values, 0)) == 1);
    run_slice_t parts = run_main__chunk(values, 2);
    assert(parts.len == 2);
    run_slice_drop(&values);
    run_slice_t flat = run_main__concat(parts);
    run_slice_drop(&parts);
    assert(flat.len == 3);
    for (int i = 0; i < 3; ++i) {
        assert(run_any_as_int(*(run_any_t *)run_slice_get(&flat, i)) == i + 1);
    }
    run_slice_drop(&flat);
    return 0;
}
