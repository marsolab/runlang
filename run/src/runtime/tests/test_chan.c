#include "../run_chan.h"
#include "../run_native_string.h"
#include "../run_scheduler.h"
#include "test_framework.h"

#include <string.h>
#if !defined(_WIN32) && !defined(__wasi__)
#include "../run_signal.h"

#include <pthread.h>
#include <signal.h>
#include <time.h>
#endif

/* --- Helpers --- */

typedef struct {
    run_chan_t *ch;
    int64_t value;
} chan_test_ctx_t;

static void sender_fn(void *arg) {
    chan_test_ctx_t *ctx = (chan_test_ctx_t *)arg;
    run_chan_send(ctx->ch, &ctx->value);
}

static void receiver_fn(void *arg) {
    chan_test_ctx_t *ctx = (chan_test_ctx_t *)arg;
    run_chan_recv(ctx->ch, &ctx->value);
}

static volatile int64_t test_result = 0;

static void recv_and_store_fn(void *arg) {
    run_chan_t *ch = (run_chan_t *)arg;
    int64_t val = 0;
    run_chan_recv(ch, &val);
    test_result = val;
}

static void send_42_fn(void *arg) {
    run_chan_t *ch = (run_chan_t *)arg;
    int64_t val = 42;
    run_chan_send(ch, &val);
}

/* --- Buffered Channel Tests --- */

static void test_chan_buffered_basic(void) {
    run_chan_t *ch = run_chan_new(sizeof(int64_t), 2);
    RUN_ASSERT(ch != NULL);

    int64_t val = 100;
    /* Buffered send should not block */
    run_chan_send(ch, &val);

    int64_t recv_val = 0;
    run_chan_recv(ch, &recv_val);
    RUN_ASSERT_EQ(recv_val, 100);

    run_chan_free(ch);
}

static void count_drop(void *slot) {
    int *count = *(int **)slot;
    ++*count;
}

static void test_chan_release_buffered_values(void) {
    int retired[3] = {0};
    run_chan_t *ch = run_chan_new_managed(sizeof(int *), 2, count_drop);
    run_chan_t *other = run_chan_retain(ch);
    for (size_t i = 0; i < 2; ++i) {
        int *value = &retired[i];
        run_chan_send(ch, (const void *)&value);
    }
    int *received;
    run_chan_recv(ch, (void *)&received);
    RUN_ASSERT(received == &retired[0]);
    int *wrapped = &retired[2];
    run_chan_send(other, (const void *)&wrapped);
    run_chan_release(ch);
    RUN_ASSERT_EQ(retired[1], 0);
    run_chan_release(other);
    RUN_ASSERT_EQ(retired[0], 0);
    RUN_ASSERT_EQ(retired[1], 1);
    RUN_ASSERT_EQ(retired[2], 1);
}

#ifndef __wasi__
enum { release_rounds = 512, release_workers = 4 };
typedef struct {
    run_chan_t *ch;
    int64_t text;
    unsigned seen[release_workers];
    unsigned drops;
    unsigned total;
} release_round;

typedef struct {
    release_round *rounds;
    unsigned id;
} release_client;

// Each worker writes only its own word. The final drop must see all
// preceding releases even when it runs before the threads are joined.
static void collect_releases(void *slot) {
    release_round *r = *(release_round **)slot;
    ++r->drops;
    for (unsigned i = 0; i < release_workers; ++i)
        r->total += r->seen[i];
}

static void *release_shared_values(void *arg) {
    release_client *client = arg;
    for (unsigned i = 0; i < release_rounds; ++i) {
        release_round *r = &client->rounds[i];
        run_native_str_retain(r->text);
        if (run_native_str_index(r->text, 0) == 'a' + i % 16)
            r->seen[client->id] = 1;
        run_native_str_drop(r->text);
        run_native_str_drop(r->text);
        run_chan_release(r->ch);
    }
    return NULL;
}

static void test_concurrent_last_release(void) {
    release_round *rounds = calloc(release_rounds, sizeof(*rounds));
    RUN_ASSERT(rounds != NULL);
    int64_t text = run_native_str_from_bytes("abcdefghijklmnop", 16);
    int64_t frame = run_native_str_frame_open(release_rounds);
    for (unsigned i = 0; i < release_rounds; ++i) {
        release_round *r = &rounds[i];
        r->text = run_native_str_frame_range(frame, i, text, i % 16, i % 16 + 1);
        r->ch = run_chan_new_managed(sizeof(release_round *), 1, collect_releases);
        run_chan_send(r->ch, (const void *)&r);
        for (unsigned j = 0; j < release_workers; ++j) {
            run_native_str_retain(r->text);
            if (j)
                run_chan_retain(r->ch);
        }
    }
    run_thread_t threads[release_workers];
    release_client clients[release_workers];
    unsigned started = 0;
    for (unsigned i = 0; i < release_workers; ++i) {
        clients[i] = (release_client){rounds, i};
        if (run_thread_create(&threads[started], release_shared_values, &clients[i]) == 0)
            ++started;
        else
            release_shared_values(&clients[i]);
    }
    // Reuse requires all readers to have dropped their references.
    for (unsigned i = 0; i < release_rounds; ++i)
        run_native_str_frame_range(frame, i, text, 0, 8);
    run_native_str_frame_close(frame);
    run_native_str_drop(text);
    for (unsigned i = 0; i < started; ++i) {
#ifdef _WIN32
        WaitForSingleObject(threads[i], INFINITE);
        CloseHandle(threads[i]);
#else
        pthread_join(threads[i], NULL);
#endif
    }
    unsigned valid = 0;
    for (unsigned i = 0; i < release_rounds; ++i)
        valid += rounds[i].drops == 1 && rounds[i].total == release_workers;
    free(rounds);
    RUN_ASSERT_EQ(started, release_workers);
    RUN_ASSERT_EQ(valid, release_rounds);
}
#endif

static void test_chan_buffered_fifo(void) {
    run_chan_t *ch = run_chan_new(sizeof(int64_t), 3);

    int64_t v1 = 10, v2 = 20, v3 = 30;
    run_chan_send(ch, &v1);
    run_chan_send(ch, &v2);
    run_chan_send(ch, &v3);

    int64_t out = 0;
    run_chan_recv(ch, &out);
    RUN_ASSERT_EQ(out, 10);
    run_chan_recv(ch, &out);
    RUN_ASSERT_EQ(out, 20);
    run_chan_recv(ch, &out);
    RUN_ASSERT_EQ(out, 30);

    run_chan_free(ch);
}

/* --- Unbuffered Channel Tests --- */

static void test_chan_unbuffered(void) {
    test_result = 0;
    run_chan_t *ch = run_chan_new(sizeof(int64_t), 0);

    /* Spawn a receiver first, then a sender.
     * Receiver will block until sender sends. */
    run_spawn(recv_and_store_fn, ch);
    run_spawn(send_42_fn, ch);
    run_scheduler_run();

    RUN_ASSERT_EQ(test_result, 42);
    run_chan_free(ch);
}

/* --- Producer-Consumer Pattern --- */

static void producer_fn(void *arg) {
    run_chan_t *ch = (run_chan_t *)arg;
    for (int64_t i = 1; i <= 5; i++) {
        run_chan_send(ch, &i);
    }
}

static volatile int64_t consumer_sum = 0;

static void consumer_fn(void *arg) {
    run_chan_t *ch = (run_chan_t *)arg;
    for (int i = 0; i < 5; i++) {
        int64_t val = 0;
        run_chan_recv(ch, &val);
        consumer_sum += val;
    }
}

static void test_chan_producer_consumer(void) {
    consumer_sum = 0;
    run_chan_t *ch = run_chan_new(sizeof(int64_t), 2);

    run_spawn(producer_fn, ch);
    run_spawn(consumer_fn, ch);
    run_scheduler_run();

    /* Sum of 1+2+3+4+5 = 15 */
    RUN_ASSERT_EQ(consumer_sum, 15);
    run_chan_free(ch);
}

/* --- Close Tests --- */

static volatile int64_t close_recv_val = -1;

static void recv_after_close_fn(void *arg) {
    run_chan_t *ch = (run_chan_t *)arg;
    int64_t val = -1;
    run_chan_recv(ch, &val);
    close_recv_val = val;
}

static void test_chan_close_recv_zero(void) {
    close_recv_val = -1;
    run_chan_t *ch = run_chan_new(sizeof(int64_t), 0);

    /* Close the channel, then spawn a receiver.
     * The receiver should get zero value. */
    run_chan_close(ch);

    /* Direct call (not from a green thread) */
    int64_t val = -1;
    run_chan_recv(ch, &val);
    RUN_ASSERT_EQ(val, 0);

    run_chan_free(ch);
}

static void test_chan_close_wakes_receivers(void) {
    close_recv_val = -1;
    run_chan_t *ch = run_chan_new(sizeof(int64_t), 0);

    /* Spawn a receiver that will block */
    run_spawn(recv_after_close_fn, ch);

    /* Spawn a goroutine that closes the channel after the receiver blocks */
    static run_chan_t *close_ch;
    close_ch = ch;
    run_spawn((void (*)(void *))run_chan_close, close_ch);

    run_scheduler_run();

    /* Receiver should have gotten zero value */
    RUN_ASSERT_EQ(close_recv_val, 0);
    run_chan_free(ch);
}

#if !defined(_WIN32) && !defined(__wasi__)
static void *emit_signals(void *arg) {
    (void)arg;
    struct timespec pause = {.tv_nsec = 20000000};
    nanosleep(&pause, NULL);
    raise(SIGUSR1);
    raise(SIGUSR2);
    return NULL;
}

static void test_chan_signal_dispatch(void) {
    const int64_t signals[] = {RUN_SIG_USR1, RUN_SIG_USR2};
    run_chan_t *receiver = run_chan_new(sizeof(int64_t), 1);
    run_chan_t *full = run_chan_new(sizeof(int64_t), 1);
    int64_t marker = 42;
    run_chan_send(full, &marker);
    run_signal_notify(receiver, signals, 2);
    run_signal_notify(receiver, signals, 2);
    run_signal_reset(signals, 1);
    run_signal_ignore(signals, 1);
    run_signal_notify(full, signals + 1, 1);
    test_result = -1;
    run_spawn(recv_and_store_fn, receiver);
    pthread_t thread;
    RUN_ASSERT_EQ(pthread_create(&thread, NULL, emit_signals, NULL), 0);
    run_scheduler_run();
    pthread_join(thread, NULL);
    run_signal_stop(full);
    run_signal_stop(receiver);
    run_signal_reset(signals, 2);
    RUN_ASSERT_EQ(test_result, RUN_SIG_USR2);
    run_chan_recv(full, &marker);
    RUN_ASSERT_EQ(marker, 42);
    run_chan_free(full);
    run_chan_free(receiver);
}
#endif

void run_test_chan(void) {
    TEST_SUITE("run_chan");
    RUN_TEST(test_chan_buffered_basic);
    RUN_TEST(test_chan_buffered_fifo);
    RUN_TEST(test_chan_release_buffered_values);
#ifndef __wasi__
    RUN_TEST(test_concurrent_last_release);
#endif
    RUN_TEST(test_chan_unbuffered);
    RUN_TEST(test_chan_producer_consumer);
    RUN_TEST(test_chan_close_recv_zero);
    RUN_TEST(test_chan_close_wakes_receivers);
#if !defined(_WIN32) && !defined(__wasi__)
    RUN_TEST(test_chan_signal_dispatch);
#endif
}
