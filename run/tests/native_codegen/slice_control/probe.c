#include "run_alloc.h"
#include <dlfcn.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

extern void run_main__exercise(void);
extern int64_t run_main__compactRoots(int64_t n);
extern int64_t run_main__scalarOnly(int64_t count);

static int64_t baseline;
static int samples;
static int frames;
static int64_t slice_slots;
static int64_t string_slots;

typedef int64_t (*open_fn)(int64_t);

int64_t run_native_str_frame_open(int64_t slots) {
    open_fn open_frame = (open_fn)dlsym(RTLD_NEXT, "run_native_str_frame_open");
    if (!open_frame)
        exit(1);
    string_slots = slots;
    return open_frame(slots);
}

// The production runtime supplies the frame. Count calls at this ABI boundary
// to catch accidental allocations per iteration or inside scalar-only code.
int64_t run_native_slice_frame_open(int64_t slots) {
    slice_slots = slots;
    static open_fn open_frame;
    if (!open_frame) {
        open_frame = (open_fn)dlsym(RTLD_NEXT, "run_native_slice_frame_open");
        if (!open_frame) {
            fprintf(stderr, "cannot find runtime frame allocator: %s\n", dlerror());
            exit(1);
        }
    }
    ++frames;
    return open_frame(slots);
}


static int64_t live(void) {
    return run_alloc_get_count() - run_alloc_get_free_count();
}

// This executable supplies the production write ABI so allocation counts can
// be observed between statements, before frame-close could mask a missed leave.
void run_native_write_int(int64_t stream, int64_t expected) {
    int64_t actual = live() - baseline;
    if (stream != 0 || actual != expected) {
        fprintf(stderr, "sample %d: expected %" PRId64 " live allocations, got %" PRId64 "\n",
                samples, expected, actual);
        exit(1);
    }
    ++samples;
}

int main(void) {
    if (run_main__scalarOnly(5) != 10 || frames != 0)
        return 1;
    baseline = live();
    for (int i = 0; i < 25; ++i) {
        samples = 0;
        run_main__exercise();
        if (samples != 24 || live() != baseline || frames != i + 1) {
            fprintf(stderr, "missed lifetime samples or allocation escaped on pass %d\n", i);
            return 1;
        }
    }
    if (run_main__compactRoots(2) != 52 || live() != baseline ||
        slice_slots < 1 || slice_slots > 12 || string_slots < 1 || string_slots > 12) {
        fprintf(stderr, "expected compact owner frames, got %" PRId64 " slices and %" PRId64 " strings\n",
                slice_slots, string_slots);
        return 1;
    }
    return 0;
}
