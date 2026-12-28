// Exercise the same one-shot registrations on kqueue, io_uring and epoll.
#include "run_xev.h"

#include <assert.h>
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

enum driver_phase { before_init, initialized, after_close };

#ifdef __linux__
#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

// Run against the public archive. A successful setup syscall in a separate
// probe cannot tell whether the runtime accepted the ring's feature set.
typedef struct {
    int rings, polls;
} resources;

static resources current_resources(void) {
    resources count = {0};
    DIR *dir = opendir("/proc/self/fd");
    assert(dir);
    struct dirent *file;
    while ((file = readdir(dir))) {
        if (file->d_name[0] == '.')
            continue;
        char target[128];
        ssize_t n = readlinkat(dirfd(dir), file->d_name, target, sizeof target - 1);
        assert(n >= 0);
        target[n] = 0;
        if (!strncmp(target, "anon_inode:", 11)) {
            count.rings += strstr(target, "io_uring") != NULL;
            count.polls += strstr(target, "eventpoll") != NULL;
        }
    }
    assert(closedir(dir) == 0);
    return count;
}

static void check_driver(enum driver_phase phase) {
    const char *expected = getenv("RUN_EXPECT_POLLER");
    if (!expected && access("/proc/self/fd", R_OK | X_OK))
        return;
    static resources before;
    resources now = current_resources();
    if (phase == before_init) {
        before = now;
        return;
    }
    if (phase == after_close) {
        assert(now.rings == before.rings && now.polls == before.polls);
        return;
    }
    int ring = now.rings > before.rings;
    assert(ring != (now.polls > before.polls));
    const char *driver = ring ? "io_uring" : "epoll";
    printf("Linux event driver %s\n", driver);
    assert(!expected || !strcmp(expected, driver));
}
#else
static void check_driver(enum driver_phase phase) { (void)phase; }
#endif

// Enough registrations and queued cancellations to overflow the Linux CQ.
enum { capacity = 1536 };
static int watches;
static int pipes[capacity][2], seen[capacity], total;
static char old;
static atomic_bool posted;
static int duplex, reads, writes;

static void *notify(void *unused) {
    (void)unused;
    struct timespec delay = {.tv_nsec = 10000000};
    nanosleep(&delay, NULL);
    atomic_store(&posted, true);
    assert(run_xev_async_notify() == 0);
    return NULL;
}

static void check_wake(void) {
    pthread_t thread;
    atomic_store(&posted, false);
    assert(pthread_create(&thread, NULL, notify, NULL) == 0);
    assert(run_xev_tick_blocking(2000) == 0);
    assert(atomic_load(&posted));
    assert(pthread_join(thread, NULL) == 0);
    // A consumed notification must not make later waits spin.
    struct timespec before, after;
    assert(clock_gettime(CLOCK_MONOTONIC, &before) == 0);
    assert(run_xev_tick_blocking(12) == 0);
    assert(clock_gettime(CLOCK_MONOTONIC, &after) == 0);
    assert((after.tv_sec - before.tv_sec) * INT64_C(1000000000) + after.tv_nsec - before.tv_nsec >=
           5000000);
}

static void both(int fd, uint32_t events, void *reader, void *writer) {
    assert(fd == duplex);
    if (events == 1) {
        assert(reader == &reads && !writer);
        ++reads;
    } else {
        assert(events == 2 && writer == &writes && !reader);
        ++writes;
    }
}

static void check_duplex(void) {
    int ends[2];
    assert(socketpair(AF_UNIX, SOCK_STREAM, 0, ends) == 0);
    duplex = ends[0];
    assert(run_xev_init(both) == 0);
    assert(run_xev_open(duplex) == 0);
    for (int round = 1; round <= 32; ++round) {
        run_xev_poll_read(duplex, &reads);
        run_xev_poll_write(duplex, &writes);
        run_xev_cancel(duplex, false, &old);
        assert(write(ends[1], "x", 1) == 1);
        for (int i = 0; i < 5 && (reads < round || writes < round); ++i)
            assert(run_xev_tick_blocking(100) == 0);
        assert(run_xev_tick() == 0 && reads == round && writes == round);
        char c;
        assert(read(duplex, &c, 1) == 1);
    }
    run_xev_close_fd(duplex);
    close(duplex);
    close(ends[1]);
    run_xev_close();
}

static void ready(int fd, uint32_t events, void *reader, void *writer) {
    assert(reader && reader != &old && !writer && events == 1);
    int *value = reader;
    assert(value >= seen && value < seen + watches && *value == 0);
    assert(pipes[value - seen][0] == fd);
    *value = 1;
    ++total;
}

int main(void) {
    struct rlimit limit;
    assert(getrlimit(RLIMIT_NOFILE, &limit) == 0);
    assert(limit.rlim_cur >= 64);
    watches = limit.rlim_cur >= 2 * capacity + 32 ? capacity : (int)(limit.rlim_cur - 32) / 2;
    check_driver(before_init);
    check_duplex();
    check_driver(after_close);
    for (int round = 0; round < 3; ++round) {
        assert(run_xev_init(ready) == 0);
        check_driver(initialized);
        assert(run_xev_open(-1) != 0);
        assert(!run_xev_has_waiters());
        check_wake();
        // Bookkeeping for a sparse fd must not allocate every lower slot.
        assert(run_xev_open(INT_MAX) == 0);
        assert(run_xev_open(INT_MAX - 16384) == 0);
        assert(run_xev_open(INT_MAX) == 0);
        run_xev_close_fd(INT_MAX);
        assert(run_xev_has_waiters());
        run_xev_close_fd(INT_MAX - 16384);
        assert(!run_xev_has_waiters());
        total = 0;
        for (int i = 0; i < watches; ++i) {
            seen[i] = 0;
            assert(pipe(pipes[i]) == 0);
            int fd = pipes[i][0];
            assert(run_xev_open(fd) == 0);
            run_xev_poll_read(fd, &old);
            if (i % 2) {
                // Cancel a watch with a completion potentially already queued.
                assert(write(pipes[i][1], "a", 1) == 1);
                run_xev_close_fd(fd);
                char c;
                assert(read(fd, &c, 1) == 1);
                assert(run_xev_open(fd) == 0);
            }
            run_xev_poll_read(fd, &seen[i]);
        }
        assert(run_xev_has_waiters());
        assert(run_xev_async_notify() == 0);
        assert(run_xev_tick_blocking(100) == 0 && total == 0);
        for (int i = 0; i < watches; ++i)
            assert(write(pipes[i][1], "b", 1) == 1);
        for (int i = 0; i < 40 && total < watches; ++i)
            assert(run_xev_tick_blocking(100) == 0);
        assert(total == watches && run_xev_tick() == 0);
        for (int i = 0; i < watches; ++i) {
            assert(seen[i] == 1);
            run_xev_close_fd(pipes[i][0]);
            close(pipes[i][0]);
            close(pipes[i][1]);
        }
        assert(!run_xev_has_waiters());
        run_xev_close();
        check_driver(after_close);
    }
}
