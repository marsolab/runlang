#undef NDEBUG /* Keep ABI assertions active in optimized cross builds. */
#include "run_scheduler.h"

#include <assert.h>
#include <fenv.h>
#include <string.h>

enum { worker_count = 2, rounds = 128 };

struct registers {
#if defined(__arm__)
    uint32_t integer[8];
    uint64_t vfp[8];
#else
    uint32_t integer[4];
#endif
};

struct worker {
    run_context_t context;
    unsigned char stack[32768];
    int yields;
    bool done;
};

static run_context_t parent;
static struct worker workers[worker_count];
static struct worker *current;

extern void checked_entry(void *);
extern void checked_switch(run_context_t *, run_context_t *, const struct registers *, struct registers *);

void context_body(void *arg) {
    struct worker *w = arg;
    assert(w == current);
    struct registers sent, observed;
    const uintptr_t local = (uintptr_t)&sent;
    assert(local >= (uintptr_t)w->stack && local < (uintptr_t)(w->stack + sizeof(w->stack)));
    const int mode = w == &workers[0] ? FE_DOWNWARD : FE_UPWARD;
    assert(fegetround() == FE_TONEAREST);
    assert(fesetround(mode) == 0);
#if defined(__i386__)
    uint32_t mxcsr;
    __asm__ volatile("stmxcsr %0" : "=m"(mxcsr));
    const uint32_t wanted = (mxcsr & ~0x6000u) | (w == &workers[0] ? 0x2000u : 0x4000u);
    __asm__ volatile("ldmxcsr %0" : : "m"(wanted));
#endif
    for (int i = 0; i < rounds; i++) {
        for (size_t j = 0; j < sizeof(sent); j++)
            ((unsigned char *)&sent)[j] = (unsigned char)(j + i + (w == &workers[0] ? 17 : 83));
        w->yields++;
        checked_switch(&w->context, &parent, &sent, &observed);
        assert(!memcmp(&sent, &observed, sizeof(sent)));
        assert(fegetround() == mode);
#if defined(__i386__)
        __asm__ volatile("stmxcsr %0" : "=m"(mxcsr));
        assert((wanted & 0x6000u) == (mxcsr & 0x6000u));
#endif
    }
}

void run_g_exit(void) {
    assert(current && !current->done && current->yields == rounds);
    current->done = true;
    run_context_switch(&current->context, &parent);
    abort();
}

int main(void) {
    for (size_t i = 0; i < worker_count; i++) {
        struct worker *w = &workers[i];
        /* init must impose ABI alignment on an arbitrary high address. */
        run_context_init(&w->context, w->stack + sizeof(w->stack) - 3, checked_entry, w);
    }
    for (int i = 0; i <= rounds; i++) {
        for (size_t j = 0; j < worker_count; j++) {
            current = &workers[j];
            run_context_switch(&parent, &current->context);
            assert(fegetround() == FE_TONEAREST);
            assert(current->yields == (i == rounds ? rounds : i + 1));
            assert(current->done == (i == rounds));
#if defined(__arm__)
            uintptr_t sp = (uintptr_t)current->context.sp;
#else
            uintptr_t sp = (uintptr_t)current->context.esp;
#endif
            assert(sp >= (uintptr_t)current->stack && sp < (uintptr_t)(current->stack + sizeof(current->stack)));
        }
    }
    puts("256 checked yields, 2 trampoline exits");
    return 0;
}
