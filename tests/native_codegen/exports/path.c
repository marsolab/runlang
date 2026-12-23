#undef NDEBUG
#include "run_owner.h"
#include <assert.h>
#include <string.h>

typedef struct {
    run_string_t dir, file;
} split_t;
typedef struct {
    bool failed;
    run_string_t error, value;
} result_t;

extern run_string_t run_main__base(run_string_t);
extern bool run_main__isAbs(run_string_t);
extern run_string_t run_main__join(run_slice_t);
extern split_t run_main__split(run_string_t);
extern result_t run_main__rel(run_string_t, run_string_t);

static void check(run_string_t s, const char *expected) {
    assert(s.len == strlen(expected));
    assert(!s.len || !memcmp(s.ptr, expected, s.len));
    run_owner_string_drop(&s);
}

int main(void) {
    run_string_t name = run_string_from_cstr("/a/leaf");
    assert(run_main__isAbs(name));
    check(run_main__base(name), "leaf");
    split_t pair = run_main__split(name);
    check(pair.dir, "/a/");
    check(pair.file, "leaf");
    result_t result = run_main__rel(run_string_from_cstr("/a"), name);
    assert(!result.failed);
    check(result.value, "leaf");
    result = run_main__rel(run_string_from_cstr("relative"), name);
    assert(result.failed);
    check(result.error, "paths must both be absolute or both be relative");
    run_slice_t args = run_slice_new_aligned(sizeof(name), _Alignof(run_string_t), 2);
    run_string_t extra = run_string_from_cstr("child");
    run_slice_append(&args, &name);
    run_slice_append(&args, &extra);
    check(run_main__join(args), "/a/leaf/child");
    assert(!((run_string_t *)args.ptr)[0].managed);
    run_slice_drop(&args);
    return 0;
}
