#ifndef RUN_NATIVE_GLOBALS_H
#define RUN_NATIVE_GLOBALS_H

#include <stdint.h>

/* The module key is the address of its private initialization function.
 * begin elects one initializer; all other external entries wait for publish.
 * Internal calls can borrow storage before publication. Each ABI entry must
 * leave exactly once. Only executable main requests a reset. */
int64_t run_native_globals_begin(int64_t key, int64_t count);
void run_native_globals_publish(int64_t key);
int64_t run_native_globals_storage(int64_t key);
void run_native_globals_leave(int64_t key, int64_t reset);

#endif
