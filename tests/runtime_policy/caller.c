#include "run_core.h"
#include "run_scalar.h"

#include <string.h>

extern int64_t run_main__result(int64_t n);
extern int64_t run_words__repeated(int64_t, int64_t);
extern int64_t run_words__machine(void);
extern int64_t run_words__trailingZeros(int64_t);
extern int64_t run_words__leadingZeros(int64_t);
extern int64_t run_words__left(int64_t, int64_t);
extern int64_t run_words__right(int64_t, int64_t);
extern int64_t run_words__combine(int64_t, int64_t);
extern int64_t run_words__high(int64_t, int64_t);
extern int64_t run_words__quotient(int64_t, int64_t);
extern int64_t run_words__remainder(int64_t, int64_t);
extern uint64_t run_words__unsignedQuotient(uint64_t, uint64_t);
extern uint64_t run_words__unsignedRemainder(uint64_t, uint64_t);
extern int64_t run_words__exchange(int64_t, int64_t);
extern int64_t run_words__exchange16(int64_t, int64_t);
extern int64_t run_words__exchange32(int64_t, int64_t);
extern int64_t run_words__exchangeWord(int64_t, int64_t);
extern int64_t run_words__snapshot(int64_t, int64_t);
extern int64_t run_words__fill16(int64_t, int64_t);
extern int64_t run_words__streamFill(int64_t, int64_t);
extern int64_t run_words__firstDifferentWord(int64_t, int64_t);

// Independent shift-and-add reference also works without __int128.
static uint64_t high_product(uint64_t x, uint64_t y) {
    uint64_t hi = 0, lo = 0, top = 0;
    for (; y; y >>= 1) {
        if (y & 1) {
            lo += x;
            hi += top + (lo < x);
        }
        top = (top << 1) | (x >> 63);
        x <<= 1;
    }
    return hi;
}

// Exercise the actual freestanding object. Build UTF-8 from low six-bit
// groups and check the ABI result at a nonzero byte offset.
static int check_utf8(void) {
    const int64_t invalid = 0xfffd * 8 + 1;
    uint8_t buf[5] = {0};
    const uint8_t prefix[] = {0, 0, 0xc0, 0xe0, 0xf0};
    for (uint32_t cp = 0; cp <= 0x10ffff; cp++) {
        int width = cp < 0x80 ? 1 : cp < 0x800 ? 2 : cp < 0x10000 ? 3 : 4;
        uint32_t bits = cp;
        for (int i = width; i > 1; i--) {
            buf[i] = 0x80 | (bits & 63);
            bits >>= 6;
        }
        buf[1] = prefix[width] | bits;
        int64_t expected = cp >= 0xd800 && cp <= 0xdfff ? invalid : cp * 8 + width;
        if (run_rtcore__stringDecode(run_address(buf), 1 + width, 1) != expected)
            return 25;
        if (width > 1 && run_rtcore__stringDecode(run_address(buf), width, 1) != invalid)
            return 26;
    }
    const uint8_t malformed[][4] = {{0x80},
                                    {0xff},
                                    {0xc0, 0x80},
                                    {0xc1, 0xbf},
                                    {0xc2, 0xc0},
                                    {0xe0, 0x9f, 0xbf},
                                    {0xe1, 0x7f, 0xbf},
                                    {0xef, 0xbf, 0xc0},
                                    {0xf0, 0x8f, 0xbf, 0xbf},
                                    {0xf1, 0xbf, 0xbf, 0x7f},
                                    {0xf4, 0x90, 0x80, 0x80},
                                    {0xf5, 0x80, 0x80, 0x80}};
    for (size_t i = 0; i < sizeof(malformed) / sizeof(*malformed); ++i)
        if (run_rtcore__stringDecode(run_address(malformed[i]), 4, 0) != invalid)
            return 27;
    if (run_rtcore__stringDecode(0, 0, 0) != -1 || run_rtcore__stringDecode(0, 2, -1) != -1)
        return 28;
    return 0;
}

static int check_search(void) {
    unsigned char data[128];
    int values[] = {0, 1, 127, 128, -1, 0x1fe};
    if (run_rtcore__indexByte(0, 0, INT64_MIN) != -1 || run_rtcore__indexByte(0, 0, 0) != -1)
        return 29;
    if (run_rtcore__countByte(0, 0, INT64_MIN) != 0 || run_rtcore__countByte(0, 0, 0) != 0)
        return 32;
    for (size_t v = 0; v < sizeof(values) / sizeof(*values); ++v) {
        int value = values[v];
        // The adjacent xor-1 bytes exercise the borrow from a matching lane.
        memset(data, value ^ 1, sizeof(data));
        for (size_t offset = 0; offset < 16; ++offset) {
            unsigned char *p = data + offset;
            for (size_t n = 0; n <= 65; ++n) {
                p[n] = (unsigned char)value;
                if (run_rtcore__indexByte(run_address(p), value, n) != -1)
                    return 30;
                for (size_t i = n; i > 0; --i) {
                    p[i - 1] = (unsigned char)value;
                    unsigned char *hit = memchr(p, value, n);
                    if (!hit || run_rtcore__indexByte(run_address(p), value, n) != hit - p)
                        return 31;
                    if (run_rtcore__countByte(run_address(p), value, n) != 1)
                        return 33;
                    p[i - 1] ^= 1;
                }
                p[n] ^= 1;
            }
        }
    }
    return 0;
}

int main(int argc, char **argv) {
    int64_t (*address)(const void *) = &run_address;
    if (address(argv) != (int64_t)(uintptr_t)argv || address(NULL) != 0)
        return 34;
    if (argc > 1) {
        if (argv[1][0] == 'q')
            return (int)run_words__quotient(17, 0);
        return (int)run_words__unsignedRemainder(17, 0);
    }
    for (int start = -12; start < 12; ++start) {
        int expected = 0;
        for (int count = 0; count < 24; ++count) {
            if (run_words__repeated(start, count) != expected)
                return 69;
            int n = start + count;
            expected += n == 0 ? 20 : 3 * n + 10 + 2 * (n < 0 ? -n : n);
        }
    }
    if (run_words__trailingZeros(0) != 64 || run_words__leadingZeros(0) != 64)
        return 8;
#if defined(__aarch64__) || defined(_M_ARM64)
    if (run_words__machine() != 8)
        return 32;
#elif defined(__x86_64__) || defined(_M_X64)
    if (run_words__machine() != 9)
        return 32;
#elif defined(__wasm32__)
    if (run_words__machine() != 10)
        return 32;
#else
    if (run_words__machine() != 7)
        return 32;
#endif
    int utf8 = check_utf8();
    if (utf8)
        return utf8;
    int search = check_search();
    if (search)
        return search;
    for (int pos = 0; pos <= 64; ++pos) {
        uint8_t a[67] = {0}, b[67] = {0};
        b[2 + pos] = (uint8_t)(1u << (pos % 8));
        if (pos < 63)
            b[2 + 63] = 255;
        if (run_words__firstDifferentWord(run_address(a + 1), run_address(b + 2)) != (pos & ~7) ||
            run_words__firstDifferentWord(run_address(b + 2), run_address(a + 1)) != (pos & ~7))
            return 35;
    }
    for (size_t dst = 1; dst <= 65; ++dst) {
        unsigned char actual[130], expected[130];
        for (size_t i = 0; i < sizeof(actual); ++i)
            actual[i] = expected[i] = (unsigned char)(i * 37);
        memmove(expected + dst, expected + 33, 32);
        if (run_words__snapshot(run_address(actual + dst), run_address(actual + 33)) !=
                run_address(actual + dst) ||
            memcmp(expected, actual, sizeof(actual)))
            return 33;
        memset(expected + dst, -257, 16);
        if (run_words__fill16(run_address(actual + dst), -257) != run_address(actual + dst) ||
            memcmp(expected, actual, sizeof(actual)))
            return 36;
        memset(expected + dst, 0x81, 64);
        if (run_words__streamFill(run_address(actual + dst), -127) != run_address(actual + dst) ||
            memcmp(expected, actual, sizeof(actual)))
            return 78;
    }
    for (int i = 0; i < 64; i++)
        if (run_words__trailingZeros((int64_t)(UINT64_MAX << i)) != i ||
            run_words__leadingZeros((int64_t)(UINT64_C(1) << i)) != 63 - i)
            return 9;
    const int64_t inputs[] = {INT64_MIN, INT64_MIN + 1, -17, -2, -1, 0, 1, 2, 17, INT64_MAX};
    for (size_t i = 0; i < sizeof(inputs) / sizeof(*inputs); i++) {
        for (int n = -65; n <= 129; n++) {
            uint64_t x = (uint64_t)inputs[i];
            unsigned amount = (unsigned)n & 63;
            if ((uint64_t)run_words__left(inputs[i], n) != (x << amount) ||
                (uint64_t)run_words__right(inputs[i], n) != (x >> amount) ||
                run_words__combine(inputs[i], n) != (inputs[i] | n))
                return 10;
        }
        for (size_t j = 0; j < sizeof(inputs) / sizeof(*inputs); j++) {
            int64_t a = inputs[i], b = inputs[j];
            if ((uint64_t)run_words__high(a, b) != high_product(a, b))
                return 24;
            if (!b)
                continue;
            int overflow = a == INT64_MIN && b == -1;
            if (run_words__quotient(a, b) != (overflow ? INT64_MIN : a / b) ||
                run_words__remainder(a, b) != (overflow ? 0 : a % b) ||
                run_words__unsignedQuotient(a, b) != (uint64_t)a / (uint64_t)b ||
                run_words__unsignedRemainder(a, b) != (uint64_t)a % (uint64_t)b)
                return 1;
        }
    }
    uint8_t bytes[] = {1, 255, 3};
    if (run_words__exchange((intptr_t)&bytes[1], 0x180) != 255 || bytes[0] != 1 ||
        bytes[1] != 128 || bytes[2] != 3)
        return 2;
    char buffer[66];
    memset(buffer, '!', sizeof(buffer));
    if (run_rtpolicy__binaryDigits((intptr_t)(buffer + 1), UINT64_MAX) != 0 || buffer[0] != '!' ||
        buffer[65] != '!')
        return 3;
    for (int i = 1; i <= 64; i++)
        if (buffer[i] != '1')
            return 4;
    uint8_t raw[34];
    for (int offset = 1; offset <= 16; ++offset) {
        memset(raw, 0xff, sizeof(raw));
        int64_t at = run_address(raw + offset);
        if (run_words__exchange16(at, -2) != UINT16_MAX ||
            run_words__exchange16(at, 65536) != UINT16_MAX - 1 || raw[offset - 1] != 255 ||
            raw[offset] || raw[offset + 1] || raw[offset + 2] != 255)
            return 22;
        memset(raw, 0xff, sizeof(raw));
        if (run_words__exchange32(at, -2) != UINT32_MAX ||
            run_words__exchange32(at, INT64_C(4294967296)) != UINT32_MAX - 1 ||
            raw[offset - 1] != 255 || raw[offset] || raw[offset + 1] || raw[offset + 2] ||
            raw[offset + 3] || raw[offset + 4] != 255)
            return 23;
    }
    memset(raw, 0x5a, sizeof(raw));
    int64_t marker = INT64_MIN + 37;
    int64_t written = 0;
    if (run_words__exchangeWord(run_address(raw + 1), marker) != INT64_C(0x5a5a5a5a5a5a5a5a))
        return 5;
    memcpy(&written, raw + 1, sizeof(written));
    if (written != marker || raw[0] != 0x5a || raw[9] != 0x5a)
        return 6;
    int64_t dst = run_address(raw);
    if (run_rtcore__memmove(dst + 2, dst + 1, 31) != dst + 2 ||
        run_rtcore__memcmp(dst + 2, run_address(&marker), sizeof(marker)) != 0 ||
        run_rtcore__memcpy(0, dst, -1) != 0 || run_rtcore__memset(0, 0, -1) != 0)
        return 7;
    uint8_t source[8192], actual[8192], expected[8192];
    for (size_t i = 0; i < sizeof(source); i++)
        source[i] = (uint8_t)(i * 131 + i / 61);
    const int lengths[] = {1,   3,   4,   7,   8,   15,  31,  63,  64,   65,   127,  128,  129,
                           255, 256, 257, 383, 384, 385, 511, 512, 1023, 1024, 4095, 4096, 4097};
    for (size_t j = 0; j < sizeof(lengths) / sizeof(*lengths); j++) {
        int n = lengths[j];
        int64_t a = run_address(actual), b = run_address(expected);
        for (int offset = -129; offset <= 129; offset += 3) {
            memcpy(expected, source, sizeof(source));
            run_rtcore__memcpy(a, run_address(source), sizeof(source));
            memmove(expected + 259 + offset, expected + 259, n);
            run_rtcore__memmove(a + 259 + offset, a + 259, n);
            if (memcmp(actual, expected, sizeof(actual)) ||
                run_rtcore__memcmp(a, b, sizeof(actual)))
                return 10;
            memset(expected + 3, 0xfe, n);
            run_rtcore__memset(a + 3, -2, n);
            if (memcmp(actual, expected, sizeof(actual)))
                return 11;
            expected[n + 2] = 1;
            if (run_rtcore__memcmp(a + 3, b + 3, n) != 253)
                return 12;
        }
    }
    // Check boundaries with the freestanding machine code too. A DC ZVA
    // applied to either partial line would clobber a sentinel here.
    static _Alignas(64) unsigned char large[524288 + 256], expected_large[sizeof(large)];
    for (int i = 0; i < 64; ++i) {
        memset(large, 0xfe, sizeof(large));
        memset(expected_large, 0xfe, sizeof(expected_large));
        int64_t addr = (intptr_t)(large + 64 + i);
        size_t n = 524288 - i / 2;
        memset(expected_large + 64 + i, 0, n);
        if (run_rtcore__memset(addr, -256, n) != addr ||
            memcmp(large, expected_large, sizeof(large)))
            return 77;
    }
    return run_main__result(6) != INT64_C(4294967470) || run_rtpolicy__sizeClass(17, 16, 17) != 1 ||
           run_rtpolicy__mapNeedsGrowth(6, 8) != 1 || run_rtcore__sliceCapacity(8, 15) != -1 ||
           run_rtpolicy__formatCapacity(0, 129, INT64_MAX) != 256;
}
