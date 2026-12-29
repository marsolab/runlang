// Minimal Linux startup for a static link without libc. Derive the TLS
// template from AT_PHDR so the same object also works with LLD's layout.
typedef unsigned long word;
struct header { unsigned type, flags; word offset, address, physical, filesz, memsz, align; };
extern int check(int, int *);
extern int unchanged(void);

#ifdef __x86_64__
__asm__(".global _start\n_start: mov %rsp,%rdi; call start");
static void set_tp(word tp) {
    *(word *)tp = tp;
    __asm__ volatile("syscall" : : "a"(158), "D"(0x1002), "S"(tp) : "rcx", "r11", "memory");
}
static void finish(int status) {
    __asm__ volatile("syscall" : : "a"(60), "D"(status) : "rcx", "r11", "memory");
}
#else
__asm__(".global _start\n_start: mov x0,sp; bl start");
static void set_tp(word tp) {
    __asm__ volatile("msr tpidr_el0, %0" : : "r"(tp) : "memory");
}
static void finish(int status) {
    register word result __asm__("x0") = status;
    register word number __asm__("x8") = 93;
    __asm__ volatile("svc 0" : : "r"(number), "r"(result) : "memory");
}
#endif

void start(word *stack) {
    word *aux = stack + stack[0] + 2;
    while (*aux++) {}
    struct header *headers = 0;
    word count = 0;
    for (; *aux; aux += 2) {
        if (*aux == 3) headers = (struct header *)aux[1];
        if (*aux == 5) count = aux[1];
    }
    for (word i = 0; i < count; ++i) {
        struct header h = headers[i];
        if (h.type != 7 || h.memsz > 512 || h.align != 64) continue;
        _Alignas(64) volatile unsigned char block[640];
        volatile unsigned char *data = block + 64;
        for (word j = 0; j < h.memsz; ++j)
            data[j] = j < h.filesz ? ((unsigned char *)h.address)[j] : 0;
#ifdef __x86_64__
        set_tp((word)data + ((h.memsz + 63) & ~63UL));
#else
        set_tp((word)block);
#endif
        finish(check(1, 0) || !unchanged());
    }
    finish(9);
}
