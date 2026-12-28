#include "../run_poller.h"
#include "../run_runtime.h"
#include "../run_xev.h"

#include <stdio.h>
#include <stdlib.h>

static int spawned_task_ran = 0;

static void spawned_task(void *arg) {
    (void)arg;
    spawned_task_ran = 1;
    printf("hello from WASI runtime task\n");
}

static void sender(void *arg) {
    int value = 37;
    run_chan_send(arg, &value);
}

static void signal_task(void *arg) {
    run_gen_ref_t word = run_gen_ref_stack(arg);
    run_atomic_store(word, 42);
    run_atomic_wake(word, false);
}

void run_main__main(void) {
    printf("hello from WASI runtime main\n");
    run_g_t *self = run_current_g();
    run_spawn(spawned_task, NULL);
    run_yield();
    if (spawned_task_ran != 1 || run_current_g() != self)
        abort();
    run_chan_t *channel = run_chan_new(sizeof(int), 0);
    int value = 0;
    run_spawn(sender, channel);
    run_chan_recv(channel, &value);
    if (value != 37 || run_current_g() != self)
        abort();
    run_chan_free(channel);
    int64_t word = 0;
    run_spawn(signal_task, &word);
    run_atomic_wait(run_gen_ref_stack(&word), 0);
    if (word != 42 || run_current_g() != self)
        abort();
    int64_t start = run_runtime_monotonic_nanos();
    run_runtime_sleep(1000000);
    if (run_runtime_monotonic_nanos() - start < 1000000 || run_current_g() != self)
        abort();
    int64_t stamp[2] = {0};
    run_chan_t *timer = run_runtime_new_timer(1000000);
    run_chan_recv(timer, stamp);
    if (stamp[0] <= 0 || run_runtime_timer_stop(timer) || run_current_g() != self)
        abort();
    run_chan_release(timer);
    run_poll_desc_t output = {.fd = 1};
    if (run_poll_open(&output) != 0)
        abort();
    run_poll_wait(&output, RUN_POLL_WRITE);
    // The fd is open but there is no pending operation to wait on.
    run_xev_tick();
    if (run_poller_poll_blocking(-1) != -1)
        abort();
    run_poll_close(&output);
    if (run_poller_has_waiters() || run_scheduler_goroutine_count() != 1)
        abort();
    printf("WASI yield, channel rendezvous, atomic wake and poll passed\n");
}

int run_wasi_smoke_task_ran(void) {
    return spawned_task_ran;
}
