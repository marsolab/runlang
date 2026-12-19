#include "run_native_channels.h"

#include "run_chan.h"
#include "run_native_value.h"
#include "run_scheduler.h"

#include <stdio.h>
#include <stdlib.h>

static run_chan_t *channel_ptr(int64_t channel) {
    if (!channel) {
        fputs("run: operation on a null channel\n", stderr);
        abort();
    }
    return (run_chan_t *)(uintptr_t)channel;
}

static void drop_message(void *slot) {
    run_native_cell_visit(slot, NULL);
}

int64_t run_native_chan_new(int64_t capacity) {
    if ((uint64_t)capacity > SIZE_MAX / sizeof(run_native_cell_t)) {
        fputs("run: failed to allocate channel buffer\n", stderr);
        abort();
    }
    return (int64_t)(uintptr_t)run_chan_new_managed(sizeof(run_native_cell_t), (size_t)capacity,
                                                    drop_message);
}

/* WASI's cooperative scheduler does not suspend a blocked stack yet.
 * Never consume an uninitialized receive slot, or let the queued task
 * outlive the sending stack. Nonblocking operations are unaffected. */
static inline void require_resumed(void) {
#ifdef __wasi__
    run_g_t *g = run_current_g();
    if (g && g->status == G_WAITING) {
        fputs("run: blocking channel operations are unsupported on WASI\n", stderr);
        abort();
    }
#endif
}

void run_native_chan_send(int64_t channel, int64_t kind, int64_t value) {
    run_native_cell_t message = run_native_cell_copy((run_native_cell_t){kind, value}, false);
    run_chan_send(channel_ptr(channel), &message);
    require_resumed();
}

int64_t run_native_chan_recv(int64_t channel) {
    run_native_cell_t message;
    run_chan_recv(channel_ptr(channel), &message);
    require_resumed();
    return message.word;
}

void run_native_chan_close(int64_t channel) {
    run_chan_close(channel_ptr(channel));
}

void run_native_task_check_any(int64_t value) {
    /* nativeTypeId reserves the low byte for primitive values and null.
     * Reject receiver modes and interface views even without a concrete tag. */
    if (run_native_object_get(value, 0) >= 256 || run_native_object_get(value, 2) != 0 ||
        run_native_object_get(value, 3) != 0) {
        fputs("run: cannot send a boxed receiver across tasks\n", stderr);
        abort();
    }
}

/* The scheduler's callback has a pointer argument even on 32-bit targets.
 * Only the generated entry point has the machine backend's i64 ABI. */
typedef void (*native_entry)(int64_t);

static void task_entry(void *raw) {
    int64_t packet = (int64_t)(uintptr_t)raw;
    native_entry invoke = (native_entry)(uintptr_t)run_native_object_get(packet, 0);
    invoke(packet);
    run_native_object_drop(packet);
}

void run_native_spawn(int64_t packet) {
    run_spawn(task_entry, (void *)(uintptr_t)packet);
}

void run_native_spawn_on_node(int64_t packet, int64_t node) {
    run_spawn_on_node(task_entry, (void *)(uintptr_t)packet, (int32_t)node);
}
