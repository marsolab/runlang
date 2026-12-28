extern int *address(void);
extern int check(int n, int *parent);
extern int unchanged(void);
extern int puts(const char *);
struct work { int *parent; int n, result; };

#ifdef _WIN32
typedef void *thread;
__declspec(dllimport) thread CreateThread(void *, unsigned long long, unsigned (*)(void *), void *, unsigned, void *);
__declspec(dllimport) unsigned WaitForSingleObject(thread, unsigned);
__declspec(dllimport) int CloseHandle(thread);
static unsigned worker(void *arg)
#else
typedef unsigned long thread;
extern int pthread_create(thread *, const void *, void *(*)(void *), void *);
extern int pthread_join(thread, void **);
static void *worker(void *arg)
#endif
{
    struct work *w = arg;
    w->result = check(w->n, w->parent);
    return 0;
}

int main(void) {
    int result = check(1, 0);
    if (result) return result;
    thread threads[3];
    struct work jobs[3];
    for (int i = 0; i < 3; ++i) {
        jobs[i] = (struct work){address(), i + 2, -1};
#ifdef _WIN32
        threads[i] = CreateThread(0, 0, worker, &jobs[i], 0, 0);
        if (!threads[i]) return 10;
#else
        if (pthread_create(&threads[i], 0, worker, &jobs[i])) return 10;
#endif
    }
    for (int i = 0; i < 3; ++i) {
#ifdef _WIN32
        if (WaitForSingleObject(threads[i], 10000) || !CloseHandle(threads[i])) return 11;
#else
        if (pthread_join(threads[i], 0)) return 11;
#endif
        if (jobs[i].result) return 20 + jobs[i].result;
    }
    if (!unchanged()) return 12;
    puts("tls ok");
    return 0;
}
