// Control for Bionic's x86-64 GWP-ASan stack walk, without Run code.
//
// Run with GWP_ASAN_SAMPLE_RATE=1 GWP_ASAN_PROCESS_SAMPLING=1 so that every
// free records a backtrace with android_unsafe_frame_pointer_chase. The
// modes free sampled memory on the main thread's stack (main), on an mmap'd
// stack on the main thread (main-mmap) and on an mmap'd stack on a pthread
// (thread-mmap). Only main-mmap is expected to fault: the walk accepts the
// main thread's static TLS address, which libc leaves in rbp, and reads past
// the end of that mapping. This shows that the guest exercises the walk.
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>

static void churn(void) {
    for (int i = 0; i < 64; i++) {
        volatile char *p = malloc(32);
        p[0] = 1;
        free((void *)p);
    }
}

// Call fn on the stack ending at top. A zero rbp ends its frame chain.
static void on_stack(void (*fn)(void), char *top) {
    __asm__ volatile("mov %%rsp, %%rbx\n"
                     "mov %1, %%rsp\n"
                     "push %%rbx\n"
                     "push $0\n"
                     "xor %%ebp, %%ebp\n"
                     "call *%0\n"
                     "mov %%rbx, %%rsp\n"
                     :
                     : "r"(fn), "r"(top)
                     : "rbx", "rax", "rcx", "rdx", "rsi", "rdi", "r8", "r9", "r10", "r11", "memory", "cc");
}

static char *mapped_stack(void) {
    size_t size = 1 << 20;
    char *base = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (base == MAP_FAILED) abort();
    return base + size;
}

static void *thread_main(void *arg) {
    on_stack(churn, mapped_stack());
    return arg;
}

int main(int argc, char **argv) {
    const char *mode = argc > 1 ? argv[1] : "main";
    if (!strcmp(mode, "main")) {
        churn();
    } else if (!strcmp(mode, "main-mmap")) {
        on_stack(churn, mapped_stack());
    } else if (!strcmp(mode, "thread-mmap")) {
        pthread_t thread;
        if (pthread_create(&thread, NULL, thread_main, NULL) != 0 || pthread_join(thread, NULL) != 0) return 1;
    } else {
        return 2;
    }
    printf("%s ok\n", mode);
    return 0;
}
