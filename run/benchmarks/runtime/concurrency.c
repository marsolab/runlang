// POSIX comparison driver. Every measured interval except launch ends
// before the scheduler tears down its timer and background workers.
#include "run_runtime.h"

#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint64_t now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

enum { workers = 4, iterations = 100000, batch = 4096, messages = 200000 };
static _Atomic unsigned ready, go;
static uint64_t finished[workers];

static void *allocate(void *arg) {
    size_t index = (uintptr_t)arg;
    atomic_fetch_add(&ready, 1);
    while (!atomic_load(&go)) {
    }
    for (int i = 0; i < iterations; ++i) {
        size_t size = 16u << (i % 7);
        unsigned char *data = run_gen_alloc(size);
        if (data[size - 1] != 0)
            abort();
        data[size - 1] = 0xa5;
        run_gen_free(data);
    }
    finished[index] = now();
    return NULL;
}

static void allocator(void) {
    void *blocks[batch];
    for (size_t i = 0; i < batch; ++i)
        blocks[i] = run_gen_alloc(64);
    for (size_t i = 0; i < batch; ++i)
        run_gen_free(blocks[i]);
    uint64_t start = now();
    for (int j = 0; j < 128; ++j) {
        for (size_t i = 0; i < batch; ++i)
            blocks[i] = run_gen_alloc(64);
        for (size_t i = 0; i < batch; ++i)
            run_gen_free(blocks[i]);
    }
    printf("alloc_batch_64 %.5f\n", (double)(now() - start) / (batch * 128));

    pthread_t threads[workers];
    for (uintptr_t i = 0; i < workers; ++i) {
        if (pthread_create(&threads[i], NULL, allocate, (void *)i))
            abort();
    }
    while (atomic_load(&ready) != workers) {
    }
    start = now();
    atomic_store(&go, 1);
    uint64_t end = 0;
    for (int i = 0; i < workers; ++i) {
        if (pthread_join(threads[i], NULL))
            abort();
        if (finished[i] > end)
            end = finished[i];
    }
    printf("alloc_concurrent_4 %.5f\n", (double)(end - start) / (workers * iterations));
}

static run_chan_t *request, *reply;
static unsigned completed;
static void empty(void *unused) {
    (void)unused;
    ++completed;
}

static void echo(void *unused) {
    (void)unused;
    for (int i = 0; i < messages; ++i) {
        int64_t value;
        run_chan_recv(request, &value);
        run_chan_send(reply, &value);
    }
}

enum { switches = 1024000 };
typedef struct {
    uint64_t start, finish;
    unsigned count, completed;
} yield_group;

// One processor. The clock starts after spawning and stops in the last
// task, before timer shutdown. Older schedulers may resume the same task.
static void yield_many(void *arg) {
    yield_group *group = arg;
    unsigned rounds = switches / group->count;
    for (unsigned i = 0; i < rounds; ++i)
        run_yield();
    if (++group->completed == group->count)
        group->finish = now();
}

static void start_peers(void *arg) {
    yield_group *group = arg;
    for (unsigned i = 1; i < group->count; ++i)
        run_spawn(yield_many, group);
    group->start = now();
    yield_many(group);
}

static void yield_peers(unsigned count) {
    yield_group group = {.count = count};
    run_spawn(start_peers, &group);
    run_scheduler_run();
    if (group.completed != count || group.finish < group.start || switches % count)
        abort();
    printf("yield_%u %.5f\n", count, (double)(group.finish - group.start) / switches);
}

static void exercise(void *unused) {
    (void)unused;
    uint64_t start = now();
    for (int i = 0; i < 1000000; ++i)
        run_yield();
    printf("yield_active %.5f\n", (double)(now() - start) / 1000000);

    run_local_queue_t q;
    run_g_t task = {0};
    start = now();
    for (int i = 0; i < 300000; ++i)
        run_local_queue_init(&q);
    printf("deque_init %.5f\n", (double)(now() - start) / 300000);
    run_local_queue_t thief;
    run_local_queue_init(&thief);
    start = now();
    for (int i = 0; i < 1000000; ++i) {
        if (!run_local_queue_push(&q, &task) || run_local_queue_steal(&q, &thief) != &task)
            abort();
    }
    printf("deque_push_steal %.5f\n", (double)(now() - start) / 1000000);
    start = now();
    for (int i = 0; i < 1000000; ++i) {
        if (!run_local_queue_push(&q, &task) || run_local_queue_pop(&q) != &task)
            abort();
    }
    printf("deque_pair %.5f\n", (double)(now() - start) / 1000000);

    run_chan_t *buffered = run_chan_new(sizeof(int64_t), 64);
    start = now();
    for (int64_t i = 0; i < messages; ++i) {
        int64_t actual;
        run_chan_send(buffered, &i);
        run_chan_recv(buffered, &actual);
        if (actual != i)
            abort();
    }
    printf("buffered_pair %.5f\n", (double)(now() - start) / messages);
    run_chan_free(buffered);

    run_spawn(echo, NULL);
    start = now();
    for (int64_t i = 0; i < messages; ++i) {
        int64_t actual;
        run_chan_send(request, &i);
        run_chan_recv(reply, &actual);
        if (actual != i)
            abort();
    }
    printf("channel_pingpong %.5f\n", (double)(now() - start) / messages);
}

int main(int argc, char **argv) {
    if (argc == 1 || strcmp(argv[1], "--scheduler"))
        allocator();
    if (argc > 1 && !strcmp(argv[1], "--allocator"))
        return 0;
    run_setenv("RUN_MAXPROCS", "1", 1);
    run_scheduler_init();
    uint64_t start = now();
    for (int i = 0; i < 12; ++i) {
        run_spawn(empty, NULL);
        run_scheduler_run();
    }
    if (completed != 12)
        abort();
    printf("launch_ns %.5f\n", (double)(now() - start) / 12);
    request = run_chan_new(sizeof(int64_t), 0);
    reply = run_chan_new(sizeof(int64_t), 0);
    run_spawn(exercise, NULL);
    run_scheduler_run();
    run_chan_free(request);
    run_chan_free(reply);
    yield_peers(2);
    yield_peers(16);
    yield_peers(512);
}
