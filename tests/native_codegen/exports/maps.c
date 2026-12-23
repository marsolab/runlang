#undef NDEBUG
#include "run_owner.h"
#include <assert.h>

extern run_gen_ref_t run_main__clone(run_gen_ref_t);
extern bool run_main__has(run_gen_ref_t, run_any_t);
extern void run_main__deleteFunc(run_gen_ref_t, bool (*)(run_any_t, run_any_t));
extern run_slice_t run_main__values(run_gen_ref_t);

static bool remove_one(run_any_t k, run_any_t v) {
    return run_any_as_int(k) == 1 && run_any_as_int(v) == 40;
}

int main(void) {
    run_gen_ref_t original = run_owner_map_new(sizeof(run_any_t), sizeof(run_any_t), RUN_MAP_KEY_ANY, 0, 0, false);
    for (int i = 0; i < 3; ++i) {
        run_any_t k = run_any_int(i), v = run_any_int(41 - i);
        run_map_set(run_owner_map_mut(original), &k, &v);
    }
    run_gen_ref_t copy = run_main__clone(original);
    run_gen_ref_drop(&original);
    assert(run_main__has(copy, run_any_int(1)));
    run_main__deleteFunc(copy, remove_one);
    assert(!run_main__has(copy, run_any_int(1)));
    run_slice_t values = run_main__values(copy);
    run_gen_ref_drop(&copy);
    assert(values.len == 2);
    int total = 0;
    for (size_t i = 0; i < values.len; ++i) {
        total += (int)run_any_as_int(*(run_any_t *)run_slice_get(&values, i));
    }
    assert(total == 80);
    run_slice_drop(&values);
    return 0;
}
