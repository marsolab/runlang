/* Standalone app-host smoke. Link against one installed mobile runtime slice. */
#include "run_runtime.h"

#include <stdint.h>
#include <stdio.h>

static void send_number(void *arg) {
    int64_t value = 42;
    run_yield();
    run_chan_send(arg, &value);
}

static void receive_number(void *arg) {
    run_chan_t *ch = run_chan_new(sizeof(int64_t), 0);
    run_spawn(send_number, ch);
    run_chan_recv(ch, arg);
    run_chan_release(ch);
}

int main(void) {
    int64_t value = 0;
    run_scheduler_init();
    run_spawn(receive_number, &value);
    run_scheduler_run();
    printf("received %lld\n", (long long)value);
    return value == 42 ? 0 : 1;
}
