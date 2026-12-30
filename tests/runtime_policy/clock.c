// Override only the wall clock in the system translation. Keep the real
// monotonic clock, poller, queues and both timestamp representations.
#include <assert.h>
#include <stdint.h>

static int64_t sample;
#define run_runtime_wall_nanos test_wall_nanos
#include "run_system_snapshot.inc"
#undef run_runtime_wall_nanos

int64_t test_wall_nanos(void) {
    return sample;
}

int main(void) {
    static const int64_t cases[][3] = {
        {0, 0, 0},
        {1, 0, 1},
        {-1, -1, 999999999},
        {-1000000000, -1, 0},
        {-1000000001, -2, 999999999},
        {INT64_MIN, -9223372037, 145224192},
        {INT64_MAX, 9223372036, 854775807},
    };
    run_scheduler_init();
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); ++i) {
        sample = cases[i][0];
        // The original two-word ABI remains usable by existing SDK clients.
        // New Time values append an offset. Timer instants are always UTC.
        for (int zoned = 0; zoned <= 1; zoned++) {
            run_chan_t *timer = zoned ? run_runtime_new_zoned_timer(0) : run_runtime_new_timer(0);
            int64_t native =
                zoned ? run_native_runtime_new_zoned_timer(0) : run_native_runtime_new_timer(0);
            run_poller_poll();
            int64_t fields[3] = {0, 0, -1};
            run_chan_recv(timer, fields);
            int64_t record = run_native_chan_recv(native);
            for (int j = 0; j < 2; ++j) {
                assert(fields[j] == cases[i][1 + j]);
                assert(run_native_object_get(record, j) == fields[j]);
            }
            assert(fields[2] == (zoned ? 0 : -1));
            if (zoned)
                assert(run_native_object_get(record, 2) == 0);
            run_native_object_drop(record);
            run_chan_release((run_chan_t *)(uintptr_t)native);
            run_chan_release(timer);
            assert(!run_poller_has_waiters());
        }
    }
    return 0;
}
