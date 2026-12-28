#ifdef _WIN32
#ifdef _MSC_VER
#define TLS __declspec(thread)
#else
#define TLS _Thread_local
#endif
#define ALIGN 8
// Input order deliberately differs from suffix order. Force nonzero
// high and scaled low immediates in the Arm64 section-relative pair.
__attribute__((section(".tls$Z"))) TLS int last = 91;
__attribute__((section(".tls$A"))) TLS char first[4104] = {1};
#else
#define TLS _Thread_local
#define ALIGN 64
#endif
_Alignas(ALIGN) TLS int initialized = 41;
TLS int zero[8];

int *address(void) { return &initialized; }
