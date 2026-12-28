#include <pthread.h>
#include <stdint.h>
#include <stdio.h>

extern int64_t run_main__observe(void);
extern int64_t run_main__change(int64_t);
extern int64_t run_main__otherChange(int64_t);

/* Race the first entry, then perform synchronized writes across threads.
 * Both independently linked Run modules have a variable called count. */
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t launch = PTHREAD_COND_INITIALIZER;
static int waiting;
static int start;

static void *reader(void *unused) {
    (void)unused;
    pthread_mutex_lock(&lock);
    ++waiting;
    pthread_cond_broadcast(&launch);
    while (!start)
        pthread_cond_wait(&launch, &lock);
    pthread_mutex_unlock(&lock);
    for (int i = 0; i < 100; ++i) {
        if (run_main__observe() != 22)
            return (void *)1;
    }
    return NULL;
}

static void *writer(void *unused) {
    (void)unused;
    return run_main__change(7) == 17 && run_main__otherChange(5) == 105 ? NULL : (void *)1;
}

int main(void) {
    enum { readers = 8 };
    pthread_t threads[readers];
    for (int i = 0; i < readers; ++i) {
        if (pthread_create(&threads[i], NULL, reader, NULL))
            return 1;
    }
    pthread_mutex_lock(&lock);
    while (waiting < readers)
        pthread_cond_wait(&launch, &lock);
    start = 1;
    pthread_cond_broadcast(&launch);
    pthread_mutex_unlock(&lock);
    void *status;
    for (int i = 0; i < readers; ++i) {
        if (pthread_join(threads[i], &status) || status)
            return 2;
    }
    if (pthread_create(&threads[0], NULL, writer, NULL) || pthread_join(threads[0], &status) ||
        status)
        return 3;
    if (run_main__observe() != 29 || run_main__otherChange(1) != 106)
        return 4;
    puts("once shared isolated");
    return 0;
}
