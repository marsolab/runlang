#ifndef RUN_NATIVE_CHANNELS_H
#define RUN_NATIVE_CHANNELS_H

#include <stdint.h>

/* Channels carry owned native cells. Send borrows the argument and makes
 * one transferable copy. Receive transfers ownership to the caller. */
int64_t run_native_chan_new(int64_t capacity);
void run_native_chan_send(int64_t channel, int64_t kind, int64_t value);
int64_t run_native_chan_recv(int64_t channel);
void run_native_chan_close(int64_t channel);
void run_native_task_check_any(int64_t value);

/* Both entry points consume a packet. Its first field is a generated
 * void(i64) function address. The remaining fields are borrowed by it. */
void run_native_spawn(int64_t packet);
void run_native_spawn_on_node(int64_t packet, int64_t node);

#endif
