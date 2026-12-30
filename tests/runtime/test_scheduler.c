#include "run_host_sched.h"
#include "run_poller.h"
#include "run_runtime_api.h"
#include "run_scheduler.h"
#include "test_framework.h"

#include <errno.h>
#include <stdatomic.h>
#include <string.h>
#include <time.h>
#ifdef RUN_ASAN
#include <sanitizer/asan_interface.h>
#endif

/* --- Test helpers --- */

static _Atomic int g_counter = 0;
static _Atomic int multi_p_counter = 0;
static _Atomic int tight_loop_entered = 0;
static _Atomic int tight_loop_stop = 0;
static size_t tight_loop_committed;
static volatile size_t stack_growth_committed = 0;
static volatile size_t stack_growth_watermark = 0;
static volatile size_t stack_shrink_before = 0;
static volatile size_t stack_shrink_after = 0;

static void increment_fn(void *arg) {
    (void)arg;
    atomic_fetch_add_explicit(&g_counter, 1, memory_order_relaxed);
}

static void increment_by_fn(void *arg) {
    int n = (int)(intptr_t)arg;
    atomic_fetch_add_explicit(&g_counter, n, memory_order_relaxed);
}

static void yield_fn(void *arg) {
    (void)arg;
    atomic_fetch_add_explicit(&g_counter, 1, memory_order_relaxed);
    run_yield();
    atomic_fetch_add_explicit(&g_counter, 1, memory_order_relaxed);
}

static void multi_p_yield_fn(void *arg) {
    (void)arg;
    for (int i = 0; i < 4; i++) {
        atomic_fetch_add_explicit(&multi_p_counter, 1, memory_order_relaxed);
        run_yield();
    }
}

static void tight_loop_fn(void *arg) {
    (void)arg;
    tight_loop_committed = run_current_g()->stack_committed;
    atomic_store_explicit(&tight_loop_entered, 1, memory_order_release);
    while (!atomic_load_explicit(&tight_loop_stop, memory_order_acquire)) {
    }
}

static void tight_loop_task(void *arg) {
    run_m_t *before = run_current_m();
    errno = EDOM;
    run_compute(tight_loop_fn, arg);
    RUN_ASSERT(run_current_m() == before);
    RUN_ASSERT_EQ(errno, EDOM);
}

static void stop_tight_loop_fn(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&tight_loop_entered, memory_order_acquire)) {
        run_yield();
    }
    atomic_store_explicit(&tight_loop_stop, 1, memory_order_release);
}

static void consume_stack(int depth) {
    /* A variable-sized frame stays on the green stack even with ASan fake stacks. */
    volatile char buf[2048 + depth];
    for (size_t i = 0; i < sizeof(buf); i++) {
        buf[i] = (char)(depth + (int)i);
    }
    run_stack_check((void *)buf);
    if (depth > 0) {
        consume_stack(depth - 1);
    }
}

static void stack_growth_fn(void *arg) {
    (void)arg;
    consume_stack(32);
    run_g_t *g = run_current_g();
    stack_growth_committed = g->stack_committed;
    stack_growth_watermark = g->stack_watermark;
}

static void stack_shrink_fn(void *arg) {
    (void)arg;
    consume_stack(32);
    run_yield();
    run_g_t *g = run_current_g();
    stack_shrink_before = g->stack_committed;
    run_yield();
    stack_shrink_after = g->stack_committed;
}

/* --- Tests --- */

static void test_scheduler_init(void) {
    /* Scheduler was already initialized by test_main.
     * Just verify we can get the current M. */
    run_m_t *m = run_current_m();
    RUN_ASSERT(m != NULL);
}

static void test_scheduler_maxprocs_config(void) {
    const char *env = getenv("RUN_MAXPROCS");
    long expected = env ? strtol(env, NULL, 10) : 1;
    if (expected < 1 || expected > RUN_MAX_P_COUNT) {
        expected = 1;
    }
    RUN_ASSERT_EQ(run_scheduler_get_maxprocs(), expected);
}

static void test_spawn_single(void) {
    atomic_store_explicit(&g_counter, 0, memory_order_relaxed);
    run_spawn(increment_fn, NULL);
    run_scheduler_run();
    RUN_ASSERT_EQ(atomic_load_explicit(&g_counter, memory_order_relaxed), 1);
}

static void test_spawn_multiple(void) {
    atomic_store_explicit(&g_counter, 0, memory_order_relaxed);
    for (int i = 0; i < 10; i++) {
        run_spawn(increment_fn, NULL);
    }
    run_scheduler_run();
    RUN_ASSERT_EQ(atomic_load_explicit(&g_counter, memory_order_relaxed), 10);
}

static void test_spawn_with_arg(void) {
    atomic_store_explicit(&g_counter, 0, memory_order_relaxed);
    run_spawn(increment_by_fn, (void *)(intptr_t)42);
    run_scheduler_run();
    RUN_ASSERT_EQ(atomic_load_explicit(&g_counter, memory_order_relaxed), 42);
}

static void test_yield(void) {
    atomic_store_explicit(&g_counter, 0, memory_order_relaxed);
    run_spawn(yield_fn, NULL);
    run_spawn(yield_fn, NULL);
    run_scheduler_run();
    RUN_ASSERT_EQ(atomic_load_explicit(&g_counter, memory_order_relaxed), 4);
}

typedef struct {
    unsigned started;
    unsigned first_resume;
} yield_order_t;

static void yield_to_peer(void *arg) {
    yield_order_t *state = arg;
    ++state->started;
    run_yield();
    if (!state->first_resume)
        state->first_resume = state->started;
}

static void test_yield_to_peers(void) {
    if (run_scheduler_get_maxprocs() != 1)
        return;
    yield_order_t state = {0};
    for (unsigned i = 0; i < 8; ++i)
        run_spawn(yield_to_peer, &state);
    run_scheduler_run();
    RUN_ASSERT_EQ(state.first_resume, 8);
}

// Exercise the single-peer exchange across multiple 64-turn poll checks.
// No assumptions about which task the scheduler starts first.
typedef struct {
    unsigned last;
    unsigned turns;
    unsigned repeats;
} rotation_t;

static rotation_t rotation;

static void rotate_task(void *arg) {
    unsigned id = (unsigned)(uintptr_t)arg;
    for (unsigned i = 0; i < 513; ++i) {
        if (rotation.last == id)
            ++rotation.repeats;
        rotation.last = id;
        ++rotation.turns;
        run_yield();
    }
}

static void test_single_peer_rotation(void) {
    if (run_scheduler_get_maxprocs() != 1)
        return;
    rotation = (rotation_t){0};
    run_spawn(rotate_task, (void *)(uintptr_t)1);
    run_spawn(rotate_task, (void *)(uintptr_t)2);
    run_scheduler_run();
    RUN_ASSERT_EQ(rotation.turns, 1026);
    RUN_ASSERT_EQ(rotation.repeats, 0);
    run_metrics_t metrics = run_runtime_metrics();
    RUN_ASSERT_EQ(atomic_load_explicit(&metrics.local_queue_len, memory_order_relaxed), 0);
}

static void test_spawn_many(void) {
    atomic_store_explicit(&g_counter, 0, memory_order_relaxed);
    for (int i = 0; i < 100; i++) {
        run_spawn(increment_fn, NULL);
    }
    run_scheduler_run();
    RUN_ASSERT_EQ(atomic_load_explicit(&g_counter, memory_order_relaxed), 100);
}

static void test_multi_p_progress(void) {
    if (run_scheduler_get_maxprocs() < 2) {
        return;
    }

    atomic_store_explicit(&multi_p_counter, 0, memory_order_relaxed);
    for (int i = 0; i < 64; i++) {
        run_spawn(multi_p_yield_fn, NULL);
    }
    run_scheduler_run();
    RUN_ASSERT_EQ(atomic_load_explicit(&multi_p_counter, memory_order_relaxed), 64 * 4);
}

#ifdef RUN_ASAN
static void *retired_stack;
static size_t retired_size;

static void capture_stack(void *arg) {
    (void)arg;
    run_g_t *task = run_current_g();
    retired_stack = task->stack_lo;
    retired_size = task->stack_committed;
}

static void test_retired_stack_shadow(void) {
    run_spawn(capture_stack, NULL);
    run_scheduler_run();
    RUN_ASSERT(retired_stack != NULL && retired_size != 0);
    /* Query the shadow only. The retired stack itself is no longer mapped. */
    RUN_ASSERT(__asan_region_is_poisoned(retired_stack, retired_size) == NULL);
}
#endif

static void test_stack_growth(void) {
    stack_growth_committed = 0;
    stack_growth_watermark = 0;
    run_spawn(stack_growth_fn, NULL);
    run_scheduler_run();
    RUN_ASSERT(stack_growth_committed > (size_t)8 * 1024);
    RUN_ASSERT(stack_growth_watermark > (size_t)8 * 1024);
}

static void test_stack_shrink(void) {
    stack_shrink_before = 0;
    stack_shrink_after = 0;
    run_spawn(stack_shrink_fn, NULL);
    run_scheduler_run();
    RUN_ASSERT(stack_shrink_before > (size_t)8 * 1024);
    RUN_ASSERT(stack_shrink_after < stack_shrink_before);
}

/* --- G Queue Tests --- */

static void test_local_queue_wrap_and_steal(void) {
    run_local_queue_t queue, other;
    run_g_t items[RUN_LOCAL_QUEUE_SIZE] = {0};
    run_local_queue_init(&queue);
    run_local_queue_init(&other);
    queue.head = queue.tail = UINT32_MAX - 1;
    RUN_ASSERT(run_local_queue_pop(&queue) == NULL);
    RUN_ASSERT(run_local_queue_push(&queue, items));
    RUN_ASSERT(run_local_queue_push(&queue, items + 1));
    RUN_ASSERT(run_local_queue_len(&queue) == 2);
    RUN_ASSERT(run_local_queue_pop(&queue) == items + 1);
    RUN_ASSERT(run_local_queue_steal(&queue, &other) == items);
    RUN_ASSERT(run_local_queue_len(&queue) == 0);
    for (size_t i = 0; i < RUN_LOCAL_QUEUE_SIZE; ++i)
        RUN_ASSERT(run_local_queue_push(&queue, items + i));
    RUN_ASSERT(!run_local_queue_push(&queue, items));
    for (size_t i = 0; i < RUN_LOCAL_QUEUE_SIZE; ++i)
        RUN_ASSERT(run_local_queue_steal(&queue, &other) == items + i);
    RUN_ASSERT(run_local_queue_pop(&queue) == NULL);
    RUN_ASSERT(run_local_queue_steal(&queue, &other) == NULL);
}

enum { queue_tasks = 16387, thieves = 4 };
typedef struct {
    run_local_queue_t queue;
    _Atomic unsigned ready;
    _Atomic bool stop;
    _Atomic unsigned visits[queue_tasks];
} queue_race_t;

static void record_task(queue_race_t *race, run_g_t *task) {
    if (task) {
        if (task->id >= queue_tasks)
            abort();
        atomic_fetch_add_explicit(&race->visits[task->id], 1, memory_order_relaxed);
    }
}

static void *steal_tasks(void *arg) {
    queue_race_t *race = arg;
    run_local_queue_t local;
    run_local_queue_init(&local);
    atomic_fetch_add(&race->ready, 1);
    while (!atomic_load(&race->stop)) {
        record_task(race, run_local_queue_steal(&race->queue, &local));
    }
    return NULL;
}

// Race a single owner against several thieves while reusing every slot
// many times. Check individual identities so a duplicate cannot hide a loss.
static void test_local_queue_concurrent_wrap(void) {
    queue_race_t race = {0};
    run_thread_t threads[thieves];
    run_g_t *tasks = calloc(queue_tasks, sizeof(*tasks));
    RUN_ASSERT(tasks);
    run_local_queue_init(&race.queue);
    race.queue.head = race.queue.tail = UINT32_MAX - 7;
    int started = 0;
    while (started < thieves && run_thread_create(&threads[started], steal_tasks, &race) == 0) {
        ++started;
    }
    while (atomic_load(&race.ready) != (unsigned)started) {
    }
    for (unsigned i = 0; i < queue_tasks; ++i) {
        tasks[i].id = i;
        while (!run_local_queue_push(&race.queue, tasks + i)) {
            record_task(&race, run_local_queue_pop(&race.queue));
        }
        if (i % 3 == 0)
            record_task(&race, run_local_queue_pop(&race.queue));
    }
    atomic_store(&race.stop, true);
    for (int i = 0; i < started; ++i) {
#ifdef _WIN32
        WaitForSingleObject(threads[i], INFINITE);
        CloseHandle(threads[i]);
#else
        pthread_join(threads[i], NULL);
#endif
    }
    run_g_t *task;
    while ((task = run_local_queue_pop(&race.queue)) != NULL)
        record_task(&race, task);
    free(tasks);
    RUN_ASSERT_EQ(started, thieves);
    RUN_ASSERT_EQ(run_local_queue_len(&race.queue), 0);
    for (unsigned i = 0; i < queue_tasks; ++i)
        RUN_ASSERT_EQ(atomic_load(&race.visits[i]), 1);
}

static void test_g_queue_basic(void) {
    run_g_queue_t q;
    run_g_queue_init(&q);
    RUN_ASSERT_EQ(q.len, 0);
    RUN_ASSERT(run_g_queue_pop(&q) == NULL);
}

static void test_g_queue_push_pop(void) {
    run_g_queue_t q;
    run_g_queue_init(&q);

    run_g_t g1 = {.id = 1, .sched_next = NULL};
    run_g_t g2 = {.id = 2, .sched_next = NULL};
    run_g_t g3 = {.id = 3, .sched_next = NULL};

    run_g_queue_push(&q, &g1);
    run_g_queue_push(&q, &g2);
    run_g_queue_push(&q, &g3);
    RUN_ASSERT_EQ(q.len, 3);

    run_g_t *p = run_g_queue_pop(&q);
    RUN_ASSERT(p == &g1);
    RUN_ASSERT_EQ(q.len, 2);

    p = run_g_queue_pop(&q);
    RUN_ASSERT(p == &g2);

    p = run_g_queue_pop(&q);
    RUN_ASSERT(p == &g3);

    p = run_g_queue_pop(&q);
    RUN_ASSERT(p == NULL);
    RUN_ASSERT_EQ(q.len, 0);
}

static void test_g_queue_remove(void) {
    run_g_queue_t q;
    run_g_queue_init(&q);

    run_g_t g1 = {.id = 1, .sched_next = NULL};
    run_g_t g2 = {.id = 2, .sched_next = NULL};
    run_g_t g3 = {.id = 3, .sched_next = NULL};

    run_g_queue_push(&q, &g1);
    run_g_queue_push(&q, &g2);
    run_g_queue_push(&q, &g3);

    /* Remove middle element */
    bool removed = run_g_queue_remove(&q, &g2);
    RUN_ASSERT(removed);
    RUN_ASSERT_EQ(q.len, 2);

    run_g_t *p = run_g_queue_pop(&q);
    RUN_ASSERT(p == &g1);
    p = run_g_queue_pop(&q);
    RUN_ASSERT(p == &g3);
}

static void test_runtime_metrics(void) {
    /* Get baseline metrics */
    run_metrics_t before = run_runtime_metrics();

    /* Spawn a few Gs */
    atomic_store_explicit(&g_counter, 0, memory_order_relaxed);
    int spawn_n = 5;
    for (int i = 0; i < spawn_n; i++) {
        run_spawn(increment_fn, NULL);
    }

    /* Run the scheduler to completion */
    run_scheduler_run();

    /* Verify the Gs actually ran */
    RUN_ASSERT_EQ(atomic_load_explicit(&g_counter, memory_order_relaxed), spawn_n);

    /* Get metrics after */
    run_metrics_t after = run_runtime_metrics();

    /* spawn_count should have increased by exactly spawn_n */
    int64_t spawns = after.spawn_count - before.spawn_count;
    RUN_ASSERT_EQ((int)spawns, spawn_n);

    /* complete_count should have increased by at least spawn_n */
    int64_t completes = after.complete_count - before.complete_count;
    RUN_ASSERT((int)completes >= spawn_n);

    /* context_switches should have increased (at least one per G) */
    int64_t switches = after.context_switches - before.context_switches;
    RUN_ASSERT((int)switches >= spawn_n);

    /* Snapshot gauges should expose scheduler, queue, and poller visibility. */
    RUN_ASSERT(after.global_queue_len >= 0);
    RUN_ASSERT(after.local_queue_len >= 0);
    RUN_ASSERT(after.live_g_count == 0);
    RUN_ASSERT(after.poll_waiter_count >= 0);
}

static void sleep_then_increment(void *unused) {
    run_runtime_sleep(2000000);
    increment_fn(unused);
}

static void poll_on_one_processor(void *unused) {
    (void)unused;
    // Supply ticks explicitly. A peer queued locally can only run here if
    // the poll actually gives the processor back to the scheduler.
    run_preemption_stop();
    run_m_t *worker = run_current_m();
    for (int i = 0; i < 64; ++i) {
        run_spawn(increment_fn, NULL);
        run_loop_poll();
        RUN_ASSERT_EQ(atomic_load(&g_counter), i);
        run_preempt_tick(NULL);
        RUN_ASSERT(atomic_load(&worker->preempt_requested));
        worker->current_g->in_syscall = true;
        run_loop_poll();
        worker->current_g->in_syscall = false;
        RUN_ASSERT_EQ(atomic_load(&g_counter), i);
        run_loop_poll();
        RUN_ASSERT_EQ(atomic_load(&g_counter), i + 1);
        RUN_ASSERT(!atomic_load(&worker->preempt_requested));
#ifndef _WIN32
        // Windows timer ticks explicitly request every worker.
        run_preempt_tick(NULL);
#endif
    }
    // The original public entry point still honors a direct worker flag.
    run_spawn(increment_fn, NULL);
    atomic_store(&worker->preempt_requested, true);
    run_preemption_check();
    RUN_ASSERT_EQ(atomic_load(&g_counter), 65);

    // No peer is runnable after this yield. A tick must still let the
    // scheduler service the expired timer while this task stays busy.
    run_spawn(sleep_then_increment, NULL);
    run_yield();
    RUN_ASSERT(run_poller_has_waiters());
    int64_t start = run_runtime_monotonic_nanos();
    while (run_runtime_monotonic_nanos() - start < 2000000) {
    }
    run_preempt_tick(NULL);
    run_loop_poll();
    RUN_ASSERT_EQ(atomic_load(&g_counter), 66);
}

static void test_loop_poll_requests(void) {
    if (run_scheduler_get_maxprocs() != 1)
        return;
    atomic_store(&g_counter, 0);
    run_spawn(poll_on_one_processor, NULL);
    run_scheduler_run();
    RUN_ASSERT_EQ(atomic_load(&g_counter), 66);
}

static void test_preemption_stop_before_tick(void) {
    // In particular stop may run before the worker enters timed wait.
    // The public API also permits a redundant start or stop.
    for (int i = 0; i < 48; ++i) {
        run_preemption_start();
        run_preemption_start();
        run_preemption_stop();
        run_preemption_stop();
    }
}

static void test_signal_preemption_tight_loop(void) {
#if defined(__linux__) || defined(__APPLE__)
    atomic_store_explicit(&tight_loop_entered, 0, memory_order_relaxed);
    atomic_store_explicit(&tight_loop_stop, 0, memory_order_relaxed);

    run_signal_preemption_start();
    run_spawn(stop_tight_loop_fn, NULL);
    run_spawn(tight_loop_task, NULL);
    run_scheduler_run();

    RUN_ASSERT_EQ(atomic_load_explicit(&tight_loop_stop, memory_order_relaxed), 1);
    /* The kernel must have room for a signal frame before delivery. */
    RUN_ASSERT(tight_loop_committed >= (size_t)32 * 1024 ||
               tight_loop_committed == run_stack_max_size());
#else
    RUN_ASSERT(1);
#endif
}

#if defined(__linux__) || defined(__APPLE__)
static void lone_formatting_task(void *arg) {
    FILE *out = arg;
    struct timespec start, now;
    clock_gettime(CLOCK_MONOTONIC, &start);
    unsigned count = 0;
    do {
        fprintf(out, "[%u] node\n", ++count);
        run_preemption_check();
        clock_gettime(CLOCK_MONOTONIC, &now);
    } while ((now.tv_sec - start.tv_sec) * 1000000000LL + now.tv_nsec - start.tv_nsec < 40000000);
}

static void test_lone_task_keeps_its_timeslice(void) {
    FILE *out = tmpfile();
    RUN_ASSERT(out != NULL);
    run_metrics_t before = run_runtime_metrics();
    run_spawn(lone_formatting_task, out);
    run_scheduler_run();
    run_metrics_t after = run_runtime_metrics();
    int failed = ferror(out);
    fclose(out);
    RUN_ASSERT(!failed);
    RUN_ASSERT_EQ(after.context_switches - before.context_switches, 1);
}
#endif

void run_test_scheduler(void) {
    TEST_SUITE("run_scheduler");
    RUN_TEST(test_scheduler_init);
    RUN_TEST(test_scheduler_maxprocs_config);
    RUN_TEST(test_local_queue_wrap_and_steal);
    RUN_TEST(test_local_queue_concurrent_wrap);
    RUN_TEST(test_g_queue_basic);
    RUN_TEST(test_g_queue_push_pop);
    RUN_TEST(test_g_queue_remove);
    RUN_TEST(test_spawn_single);
    RUN_TEST(test_spawn_multiple);
    RUN_TEST(test_spawn_with_arg);
    RUN_TEST(test_yield);
    RUN_TEST(test_yield_to_peers);
    RUN_TEST(test_single_peer_rotation);
    RUN_TEST(test_spawn_many);
    RUN_TEST(test_multi_p_progress);
#ifndef _WIN32
#ifdef RUN_ASAN
    RUN_TEST(test_retired_stack_shadow);
#endif
    RUN_TEST(test_stack_growth);
    RUN_TEST(test_stack_shrink);
#endif
    RUN_TEST(test_runtime_metrics);
    RUN_TEST(test_loop_poll_requests);
    RUN_TEST(test_preemption_stop_before_tick);
    RUN_TEST(test_signal_preemption_tight_loop);
#if defined(__linux__) || defined(__APPLE__)
    RUN_TEST(test_lone_task_keeps_its_timeslice);
#endif
}
