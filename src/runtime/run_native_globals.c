#include "run_native_globals.h"

#include "run_native_value.h"
#include "run_scheduler.h"

#include <stdio.h>
#include <stdlib.h>

/* Native object files have local code symbols but no writable data section.
 * Key each module by its own initializer, even for independently linked
 * objects with identical declaration numbers. The lock protects publication
 * and lifetime, not the program's own synchronization of mutable variables. */
typedef struct module_globals {
    struct module_globals *next;
    int64_t key;
    int64_t storage;
    size_t entries;
    bool ready;
    run_cond_t initialized;
} module_globals;

static module_globals *modules;
static run_mutex_t modules_lock = RUN_MUTEX_INITIALIZER;

static module_globals **lookup(int64_t key) {
    module_globals **link = &modules;
    while (*link && (*link)->key != key)
        link = &(*link)->next;
    return link;
}

static module_globals *require_module(int64_t key) {
    module_globals *module = *lookup(key);
    if (!module) {
        fputs("run: missing native module storage\n", stderr);
        abort();
    }
    return module;
}

int64_t run_native_globals_begin(int64_t key, int64_t count) {
    run_mutex_lock(&modules_lock);
    module_globals *module = *lookup(key);
    if (!module) {
        module = calloc(1, sizeof(*module));
        if (!module) {
            fputs("run: out of memory initializing native globals\n", stderr);
            abort();
        }
        module->key = key;
        module->storage = run_native_object_new(count);
        module->entries = 1;
        run_cond_init(&module->initialized);
        module->next = modules;
        modules = module;
        run_mutex_unlock(&modules_lock);
        return 1;
    }

    /* Count waiters before releasing the lock. The first main may return
     * between publication and a waiting host thread waking up. */
    module->entries++;
    while (!module->ready)
        run_cond_wait(&module->initialized, &modules_lock);
    run_mutex_unlock(&modules_lock);
    return 0;
}

void run_native_globals_publish(int64_t key) {
    run_mutex_lock(&modules_lock);
    module_globals *module = require_module(key);
    module->ready = true;
#ifdef _WIN32
    WakeAllConditionVariable(&module->initialized);
#else
    pthread_cond_broadcast(&module->initialized);
#endif
    run_mutex_unlock(&modules_lock);
}

int64_t run_native_globals_storage(int64_t key) {
    run_mutex_lock(&modules_lock);
    int64_t storage = require_module(key)->storage;
    run_mutex_unlock(&modules_lock);
    return storage;
}

void run_native_globals_leave(int64_t key, int64_t reset) {
    run_mutex_lock(&modules_lock);
    module_globals **link = lookup(key);
    module_globals *module = *link;
    if (!module || !module->ready || !module->entries) {
        fputs("run: unbalanced native module entry\n", stderr);
        abort();
    }
    module->entries--;

    /* Libraries persist across host calls. As in the C backend, an unjoined
     * task can still read the module after main returns. Process exit, not a
     * destructor racing that task, reclaims its storage. */
    if (!reset || module->entries || run_scheduler_goroutine_count() > (run_current_g() != NULL)) {
        run_mutex_unlock(&modules_lock);
        return;
    }
    *link = module->next;
    run_mutex_unlock(&modules_lock);
    run_cond_destroy(&module->initialized);
    run_native_object_drop(module->storage);
    free(module);
}
