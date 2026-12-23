extern _Thread_local int initialized;
extern _Thread_local int zero[8];
extern int *address(void);
static _Thread_local int local = 7;

#ifdef _WIN32
extern _Thread_local int last;
extern _Thread_local char first[4104];
typedef void (*callback)(void *, unsigned, void *);
static _Thread_local int order;
static void later(void *module, unsigned reason, void *reserved) {
    if (reason == 1 || reason == 2) order = order * 10 + 2;
}
static void earlier(void *module, unsigned reason, void *reserved) {
    if (reason == 1 || reason == 2) order = 1;
}
__attribute__((section(".CRT$XLC"), used)) callback second_callback = later;
__attribute__((section(".CRT$XLB"), used)) callback first_callback = earlier;
#endif

int check(int n, int *parent) {
    if (address() != &initialized || address() == parent) return 1;
    if (initialized != 41 || zero[3] != 0 || local != 7) return 2;
#ifdef _WIN32
    if (last != 91 || first[0] != 1 || (unsigned long long)&last < (unsigned long long)first + 4104) return 3;
    if (order != 12) return 4;
#else
    if ((unsigned long long)address() % 64) return 5;
#endif
    *address() += n;
    zero[3] += n;
    local += n;
    return initialized != 41 + n || zero[3] != n || local != 7 + n;
}

int unchanged(void) { return initialized == 42 && zero[3] == 1 && local == 8; }
