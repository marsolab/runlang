// One driver for the same exported Run functions on both backends. The
// plain C column supplies C11 and pthread costs where the old SDK had no
// equivalent implementation. Instrumentation runs outside the timed binary.
#include <inttypes.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#ifndef REFERENCE
#include "run_runtime.h"
#endif

static uint64_t now(void) {
    struct timespec stamp;
#ifdef CLOCK_MONOTONIC_RAW
    clock_gettime(CLOCK_MONOTONIC_RAW, &stamp);
#else
    clock_gettime(CLOCK_MONOTONIC, &stamp);
#endif
    return (uint64_t)stamp.tv_sec * 1000000000 + stamp.tv_nsec;
}

static void result(const char *name, uint64_t start, int64_t total, int64_t expected, int n) {
    uint64_t elapsed = now() - start;
    if (total != expected) {
        fprintf(stderr, "%s returned %" PRId64 " instead of %" PRId64 "\n", name, total, expected);
        exit(1);
    }
    printf("%s %.6f\n", name, (double)elapsed / n);
}

#ifdef LITERALS
static __attribute__((noinline)) int64_t reference(int64_t key) {
#define ENTRY(s)                                                                                   \
    { s, sizeof(s) - 1 }
    static const struct {
        const char *text;
        size_t length;
    } entries[] = {
        ENTRY("identifier"),     ENTRY("string_literal"),       ENTRY("binary\0op"),
        ENTRY("unary_operator"), ENTRY("function_declaration"), ENTRY("struct_declaration"),
        ENTRY("array_literal"),  ENTRY("identifier"),
    };
    return entries[key].length * 256 + (unsigned char)entries[key].text[key];
#undef ENTRY
}

#if defined(REFERENCE) && defined(CHECKED)
// Match the two semantic checks in the Run program. Out-of-range switch
// keys select the default string and an invalid byte index must still fail.
static __attribute__((noinline)) int64_t run_main__literal(int64_t key) {
    const char *word;
    size_t length;
#define SPELL(s)                                                                                   \
    word = s;                                                                                      \
    length = sizeof(s) - 1;                                                                        \
    break
    switch (key) {
    case 0:
        SPELL("identifier");
    case 1:
        SPELL("string_literal");
    case 2:
        SPELL("binary\0op");
    case 3:
        SPELL("unary_operator");
    case 4:
        SPELL("function_declaration");
    case 5:
        SPELL("struct_declaration");
    case 6:
        SPELL("array_literal");
    default:
        SPELL("identifier");
    }
#undef SPELL
    if ((uint64_t)key >= length)
        abort();
    return (int64_t)length * 256 + (unsigned char)word[key];
}
#elif defined(REFERENCE)
#define run_main__literal reference
#else
extern int64_t run_main__literal(int64_t key);
#endif

#ifdef COUNT_CALLS
#include "run_native_string.h"
static int64_t frames, buffers, chunks;
int64_t count_frame(int64_t slots) {
    ++frames;
    return run_native_str_frame_open(slots);
}
int64_t count_new(int64_t size) {
    ++buffers;
    return run_native_str_new(size);
}
void count_chunk(int64_t value, int64_t offset, int64_t word, int64_t count) {
    ++chunks;
    run_native_str_chunk(value, offset, word, count);
}
#endif

static void measure(void *unused) {
    (void)unused;
    const int n = 524288;
    int64_t expected = 0, sum = 0;
    for (int i = 0; i < 8; ++i) {
        if (run_main__literal(i) != reference(i))
            exit(1);
        expected += reference(i);
    }
#ifdef COUNT_CALLS
    frames = buffers = chunks = 0;
#endif
    uint64_t start = now();
    for (int i = 0; i < n; ++i)
        sum += run_main__literal(i & 7);
    result("literal", start, sum, expected * (n / 8), n);
#ifdef COUNT_CALLS
    printf("frames %" PRId64 "\nbuffers %" PRId64 "\nchunks %" PRId64 "\n", frames, buffers,
           chunks);
#endif
}
#else
#ifdef REFERENCE
static _Atomic int64_t word;
static pthread_once_t once = PTHREAD_ONCE_INIT;
static void ready(void) {}
static int64_t run_main__once(int64_t n) {
    pthread_once(&once, ready);
    for (int64_t i = 0; i < n; ++i)
        pthread_once(&once, ready);
    return n;
}
static int64_t run_main__add(int64_t n) {
    atomic_store(&word, 0);
    for (int64_t i = 0; i < n; ++i)
        atomic_fetch_add(&word, 1);
    return atomic_load(&word);
}
static int64_t run_main__swap(int64_t n) {
    int64_t ok = 0;
    atomic_store(&word, 0);
    for (int64_t i = 0; i < n; ++i) {
        int64_t old = i;
        if (atomic_compare_exchange_strong(&word, &old, i + 1))
            ++ok;
    }
    return ok;
}
static int64_t run_main__mutex(int64_t n) {
    pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
    int64_t count = 0;
    for (int64_t i = 0; i < n; ++i) {
        pthread_mutex_lock(&lock);
        ++count;
        pthread_mutex_unlock(&lock);
    }
    pthread_mutex_destroy(&lock);
    return count;
}
static int64_t run_main__readers(int64_t n) {
    pthread_rwlock_t lock = PTHREAD_RWLOCK_INITIALIZER;
    int64_t count = 0;
    for (int64_t i = 0; i < n; ++i) {
        pthread_rwlock_rdlock(&lock);
        ++count;
        pthread_rwlock_unlock(&lock);
    }
    pthread_rwlock_destroy(&lock);
    return count;
}
#else
extern int64_t run_main__once(int64_t n);
extern int64_t run_main__mutex(int64_t n);
extern int64_t run_main__readers(int64_t n);
extern int64_t run_main__add(int64_t n);
extern int64_t run_main__swap(int64_t n);
extern int64_t run_main__group(int64_t n);
#endif

static void measure(void *unused) {
    (void)unused;
    const int n = 500000;
#define LOOP(name, key)                                                                            \
    do {                                                                                           \
        uint64_t start = now();                                                                    \
        int64_t check = run_main__##name(n);                                                       \
        result(key, start, check, n, n);                                                           \
    } while (0)
    LOOP(add, "atomic_add");
    LOOP(swap, "atomic_cas");
    LOOP(mutex, "mutex_pair");
    LOOP(readers, "read_pair");
    LOOP(once, "once_ready");
#ifndef REFERENCE
    LOOP(group, "wait_group");
#endif
}
#endif

#ifdef START_THREAD
static void *noop(void *unused) {
    return unused;
}
#endif

int main(void) {
#ifdef REFERENCE
#ifdef START_THREAD
    // glibc uses a separate path for an uncontended mutex until the
    // process has created a second thread. Exclude startup from the clock.
    pthread_t worker;
    if (pthread_create(&worker, NULL, noop, NULL) != 0 || pthread_join(worker, NULL) != 0)
        return 1;
#endif
    measure(NULL);
#else
    run_scheduler_init();
    run_spawn(measure, NULL);
    run_scheduler_run();
#endif
    return 0;
}
