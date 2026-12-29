#include <assert.h>
#include <run_error.h>
#include <run_memory.h>
#include <run_simd.h>
#include <run_string.h>
#include <stdlib.h>
#include <string.h>

/* These functions come from an ordinary hosted import of unsafe/memory. */
int64_t run_main__memcpy(int64_t, int64_t, int64_t);
int64_t run_main__memmove(int64_t, int64_t, int64_t);
int64_t run_main__memset(int64_t, int64_t, int64_t);
int64_t run_main__memcmp(int64_t, int64_t, int64_t);

extern run_simd_v4i32_t add_vector(run_simd_v4i32_t a, run_simd_v4i32_t b);

static const run_error_t initial = RUN_OK;
static const run_error_t failure = RUN_ERR("example");

int main(void) {
    assert(!initial.is_error && initial.context == NULL);
    assert(failure.is_error && strcmp(failure.context, "example") == 0);
    const char *messages[] = {"first", "second"};
    size_t next = 0;
    run_error_t err = RUN_ERR(messages[next++]);
    assert(next == 1 && err.is_error && err.context == messages[0]);
    run_simd_v4i32_t a = run_simd_v4i32_make(1, 2, 3, 4);
    run_simd_v4i32_t b = add_vector(a, run_simd_v4i32_broadcast(3));
    assert(run_simd_v4i32_hadd(b) == 22);
    assert(run_simd_v4i32_get_lane(run_simd_v4i32_add(a, b), 3) == 11);
    /* Signed word counts must not wrap through size_t in hosted calls. */
    assert(run_main__memcpy(17, 0, -1) == 17);
    assert(run_main__memmove(42, 0, -1) == 42);
    assert(run_main__memset(29, 12, INT64_MIN) == 29);
    assert(run_main__memcmp(14, 0, -4) == 0);
    assert(run_native_memmove(0, 0, INT64_MIN) == 0);
    uint8_t bytes[96], expected[96];
    const int64_t address = (intptr_t)bytes;
    for (size_t n = 0; n <= 80; ++n) {
        memset(expected, 0x81, sizeof(expected));
        assert(run_main__memset(address, 0x181, sizeof(bytes)) == address);
        memset(expected + 1, 0xaf, n);
        assert(run_memset(bytes + 1, -81, n) == bytes + 1);
        memmove(expected + 4, expected + 1, n);
        assert(run_main__memmove(address + 4, address + 1, n) == address + 4);
        assert(run_main__memcmp(address, (intptr_t)expected, sizeof(bytes)) == 0);
        assert(run_memmove(bytes + 1, bytes + 4, n) == bytes + 1);
        memmove(expected + 1, expected + 4, n);
        assert(run_memcmp(bytes, expected, sizeof(bytes)) == 0);
        assert(run_main__memcpy(address + 1, (intptr_t)expected, n) == address + 1);
        assert(memcmp(bytes + 1, expected, n) == 0);
    }

    assert(run_memcpy(bytes, "a\0bc", 4) == bytes);
    run_string_t text = run_string_from_parts((const char *)bytes, 4);
    run_slice_t slice = run_string_to_bytes(text);
    run_slice_append(&slice, run_slice_get(&slice, 0));
    run_string_t result = run_string_from_bytes(slice);
    run_slice_free(&slice);
    assert(run_string_eq(result, run_string_from_parts("a\0bca", 5)));
    free((void *)result.ptr);
    return 0;
}
