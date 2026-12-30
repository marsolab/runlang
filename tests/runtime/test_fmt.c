#include "run_fmt.h"
#include "test_framework.h"

#include <fenv.h>
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

// Original policy object ABI, used before the packed decoder was added.
struct s_DecodedRune {
    int64_t m_scalar;
    int64_t m_width;
};
extern struct s_DecodedRune run_runtime_policy_decode_utf8(run_string_t input);

static void test_string_next_codepoint(void) {
    static const struct {
        const char *bytes;
        int64_t scalar;
        int64_t width;
    } cases[] = {
        {"\x7f", 0x7f, 1},
        {"\xc2\x80", 0x80, 2},
        {"\xdf\xbf", 0x7ff, 2},
        {"\xe0\xa0\x80", 0x800, 3},
        {"\xed\x9f\xbf", 0xd7ff, 3},
        {"\xee\x80\x80", 0xe000, 3},
        {"\xef\xbf\xbd", 0xfffd, 3},
        {"\xef\xbf\xbf", 0xffff, 3},
        {"\xf0\x90\x80\x80", 0x10000, 4},
        {"\xf4\x8f\xbf\xbf", 0x10ffff, 4},
        {"\x80", 0xfffd, 1},
        {"\xc0\x80", 0xfffd, 1},
        {"\xe0\x9f\xbf", 0xfffd, 1},
        {"\xf0\x8f\xbf\xbf", 0xfffd, 1},
        {"\xed\xa0\x80", 0xfffd, 1},
        {"\xed\xbf\xbf", 0xfffd, 1},
        {"\xf4\x90\x80\x80", 0xfffd, 1},
        {"\xf5\x80\x80\x80", 0xfffd, 1},
        {"\xf0\x90\x80", 0xfffd, 1},
        {"\xe1\x80!", 0xfffd, 1},
    };
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        int64_t offset = 0;
        run_string_t input = run_string_from_cstr(cases[i].bytes);
        int64_t scalar = run_string_next_codepoint(input, &offset);
        RUN_ASSERT_EQ(scalar, cases[i].scalar);
        RUN_ASSERT_EQ(offset, cases[i].width);
        struct s_DecodedRune legacy = run_runtime_policy_decode_utf8(input);
        RUN_ASSERT_EQ(legacy.m_scalar, scalar);
        RUN_ASSERT_EQ(legacy.m_width, offset);
    }
}

static void test_string_concat_zero_value(void) {
    run_string_t empty = {0};
    run_string_t text = run_string_from_parts("a\0b", 3);
    run_string_t left = run_string_concat(empty, text);
    run_string_t right = run_string_concat(text, empty);
    run_string_t both = run_string_concat(empty, empty);
    RUN_ASSERT(run_string_eq(left, text));
    RUN_ASSERT(run_string_eq(right, text));
    RUN_ASSERT(run_string_eq(both, empty));
    free((void *)left.ptr);
    free((void *)right.ptr);
    free((void *)both.ptr);
}

static void test_sprintf_basic_types(void) {
    run_string_t out =
        run_fmt_sprintf("int=%d float=%.2f bool=%s char=%c str=%s", 42, 3.14159, "true", 'x', "ok");
    RUN_ASSERT(out.ptr != NULL);
    RUN_ASSERT_EQ(out.len, 41);
    RUN_ASSERT_STR_EQ(out.ptr, "int=42 float=3.14 bool=true char=x str=ok");
    free((void *)out.ptr);
}

static void test_format_verbs(void) {
    run_any_t args[] = {run_any_int(42), run_any_float(1.25), run_any_int(7)};
    run_string_t format =
        run_string_from_cstr("%+06d|%-6.2f|%%|%000000000000000000000000000000d|%d|%.3");
    run_string_t out = run_fmt_sprintf_args(format, args, 3);
    RUN_ASSERT(
        run_string_eq(out, run_string_from_cstr("+00042|1.25  |%|7|%!(MISSING)|%!(NOVERB)")));
    free((void *)out.ptr);
}

static void test_binary_format(void) {
    run_any_t args[] = {run_any_uint(0), run_any_uint(10), run_any_int(-1)};
    run_string_t out = run_fmt_sprintf_args(run_string_from_cstr("%b %b %b"), args, 3);
    RUN_ASSERT(run_string_eq(
        out, run_string_from_cstr(
                 "0 1010 1111111111111111111111111111111111111111111111111111111111111111")));
    free((void *)out.ptr);
}

static void test_integer_formats_match_libc(void) {
    const char *flags[] = {"",        "0",    "+06",   " 20",    "-12",   "#", "#024", ".0", "08.4",
                           "#-22.13", "08.0", "#08.4", "+012.5", "-08.4", " ", " #.0", " 07"};
    const uint64_t cases[] = {0, 1, 7, 10, 127, 65535, INT64_MAX, UINT64_MAX, UINT64_C(1) << 63};
    const char *suffix[] = {PRId64, PRIu64, PRIx64, PRIo64};
    int mismatches = 0;
    for (size_t f = 0; f < sizeof(flags) / sizeof(*flags); ++f) {
        for (size_t i = 0; i < sizeof(cases) / sizeof(*cases); ++i) {
            for (size_t k = 0; k < sizeof(suffix) / sizeof(*suffix); ++k) {
                char input[64], spec[64], expected[128];
                snprintf(input, sizeof(input), "%%%s%c", flags[f], "ddxo"[k]);
                snprintf(spec, sizeof(spec), "%%%s%s", flags[f], suffix[k]);
                run_any_t arg = k ? run_any_uint(cases[i]) : run_any_int((int64_t)cases[i]);
                // Windows CRTs disagree on suppressed octal zero. C11 7.21.6.1
                // requires one digit for the alternate form, even at precision 0.
                if (cases[i] == 0 && strcmp(input, "% #.0o") == 0) {
                    strcpy(expected, "0");
                } else if (k) {
                    snprintf(expected, sizeof(expected), spec, cases[i]);
                } else {
                    snprintf(expected, sizeof(expected), spec, (int64_t)cases[i]);
                }
                run_string_t out = run_fmt_sprintf_args(run_string_from_cstr(input), &arg, 1);
                if (!run_string_eq(out, run_string_from_cstr(expected))) {
                    // Name the case: a libc may differ from Run on flag combinations.
                    // Keep going so one run lists every difference.
                    if (++mismatches <= 40) {
                        fprintf(stderr,
                                "\n    format mismatch: input \"%s\" value %" PRIu64
                                " expected \"%s\" run \"%.*s\"",
                                input, cases[i], expected, (int)out.len, out.ptr);
                    }
                }
                free((void *)out.ptr);
            }
        }
    }
    RUN_ASSERT_EQ(mismatches, 0);
}

// Fixed expectations for the combinations where printf implementations have
// historically disagreed. test_integer_formats_match_libc uses the host libc as
// the oracle, so a branch that Run only takes for one ABI (for example under
// _WIN32) is checked only where that libc agrees with it. These strings come
// from C11 7.21.6.1 and are the same on every target.
static void test_integer_format_fixed_expectations(void) {
    struct {
        const char *format;
        bool is_signed;
        uint64_t value;
        const char *expected;
    } cases[] = {
        {"%#o", false, 0, "0"},
        {"%#.0o", false, 0, "0"},
        {"% #.0o", false, 0, "0"},
        {"%#.0o", false, 8, "010"},
        {"%#o", false, 8, "010"},
        {"%#.3o", false, 8, "010"},
        {"%#.5o", false, 8, "00010"},
        {"%#8.0o", false, 0, "       0"},
        {"%-#8.0o|", false, 0, "0       |"},
        {"%.0o", false, 0, ""},
        {"%.0d", true, 0, ""},
        {"%+.0d", true, 0, "+"},
        {"%.0x", false, 0, ""},
        {"%#.0x", false, 0, ""},
        {"%#x", false, 0, "0"},
        {"%#x", false, 255, "0xff"},
        {"%08.4d", true, 0, "    0000"},
        {"%08.4d", true, 42, "    0042"},
        {"%-08.4d|", true, 42, "0042    |"},
        {"%08d", true, 42, "00000042"},
        {"%+08d", true, 42, "+0000042"},
        {"%+.0d", true, 5, "+5"},
        {"% d", true, 42, " 42"},
        {"% d", true, (uint64_t)-42, "-42"},
    };
    for (size_t i = 0; i < sizeof(cases) / sizeof(*cases); ++i) {
        run_any_t arg = cases[i].is_signed ? run_any_int((int64_t)cases[i].value)
                                           : run_any_uint(cases[i].value);
        run_string_t out = run_fmt_sprintf_args(run_string_from_cstr(cases[i].format), &arg, 1);
        bool ok = run_string_eq(out, run_string_from_cstr(cases[i].expected));
        if (!ok) {
            fprintf(stderr, "\n    fixed mismatch: format \"%s\" expected \"%s\" run \"%.*s\"",
                    cases[i].format, cases[i].expected, (int)out.len, out.ptr);
        }
        RUN_ASSERT(ok);
        free((void *)out.ptr);
    }
}

static bool check_decimal(double x, const char *spec) {
    // Even %.1074f on DBL_MAX fits. The reference is independent of the
    // decimal powers and the two rounding paths in system/decimal.run.
    char expected[1536];
    int n = snprintf(expected, sizeof(expected), spec, x);
    if (n <= 0 || (size_t)n >= sizeof(expected))
        return false;
    run_any_t arg = run_any_float(x);
    run_string_t out = run_fmt_sprintf_args(run_string_from_cstr(spec), &arg, 1);
    bool same = out.len == n && !memcmp(expected, out.ptr, (size_t)n);
    if (!same) {
        uint64_t word;
        memcpy(&word, &x, sizeof(word));
        fprintf(stderr, "binary64 %016" PRIx64 " formatted with %s expected [%s], got [%.*s]\n",
                word, spec, expected, (int)out.len, out.ptr);
    }
    free((void *)out.ptr);
    return same;
}

static void test_float_formats_match_libc(void) {
    static const double boundaries[] = {
        0.0,
        -0.0,
        0.1,
        0.5,
        -0.5,
        2.5,
        3.5,
        1.125,
        -1.375,
        9.5,
        99.5,
        999999.5,
        0.00009999999999999999,
        1e-4,
        1e-5,
        1e9,
        12000,
        -1e23,
        1e100,
        1e-310,
        -0x1.fffffffffffffp1023,
        0x1p-1074,
        0x1p-1022,
        0x0.fffffffffffffp-1022,
        INFINITY,
        -INFINITY,
        NAN,
        -NAN,
    };
    static const char *specs[] = {
        "%E",       "%.17G",   "%+012.3E", "%G",     "%g",       "%+06g",     "%#.0g",
        "%#.2g",    "%#g",     "% 020.9g", "%-.17g", "%#24.19g", "%+014.12g", "%e",
        "%+014.2e", "%.16e",   "%#.18e",   "%.80e",  "%f",       "%.0f",      "%#-.2f",
        "% 010.1f", "%+20.5f", "%.17f",    "%.80f",  "%.324f",   "%.1074f",
    };
    for (size_t i = 0; i < sizeof(boundaries) / sizeof(*boundaries); ++i)
        for (size_t j = 0; j < sizeof(specs) / sizeof(*specs); ++j)
            RUN_ASSERT(check_decimal(boundaries[i], specs[j]));

    const char *trials = getenv("RUN_FLOAT_CASES");
    unsigned long count = trials ? strtoul(trials, NULL, 10) : 1024;
    uint64_t seed = 123;
    const int precisions[] = {0, 1, 2, 5, 6, 8, 10, 12, 15, 16, 17, 18, 19, 27, 64, 100, 324, 1074};
    const char *flags[] = {"", "+", "0", "#", " ", "#-20", "+014", "#012", " 020", "-8"};
    for (unsigned long i = 0; i < count; ++i) {
        seed = seed * UINT64_C(6364136223846793005) + UINT64_C(1442695040888963407);
        double x;
        memcpy(&x, &seed, sizeof(x));
        char spec[32];
        snprintf(spec, sizeof(spec), "%%%s.%d%c", flags[(seed >> 30) % 10],
                 precisions[(seed >> 14) % 18], "efg"[(seed >> 5) % 3]);
        RUN_ASSERT(check_decimal(x, spec));
    }
}

#if defined(__APPLE__) || defined(__linux__)
static void test_float_rounding_mode(void) {
    int saved = fegetround();
    bool matched = true;
    const int modes[] = {FE_UPWARD, FE_DOWNWARD, FE_TOWARDZERO, FE_TONEAREST};
    for (size_t i = 0; i < sizeof(modes) / sizeof(*modes); ++i) {
        if (fesetround(modes[i]))
            continue;
        matched = matched && check_decimal(2.5, "%.0f") && check_decimal(-0.125, "%.2f") &&
                  check_decimal(-0x1p-1074, "%.1f") && check_decimal(1.89, "%.1g") &&
                  check_decimal(0.9999999, "%#.5e");
    }
    RUN_ASSERT_EQ(fesetround(saved), 0);
    RUN_ASSERT(matched);
}
#endif

static void test_format_boundaries(void) {
    run_any_t args[] = {run_any_string(run_string_from_parts("a\0b", 3)),
                        run_any_uint(UINT64_MAX),
                        run_any_bool(true),
                        run_any_int(65),
                        run_any_null(),
                        run_any_float(0.25)};
    run_string_t out =
        run_fmt_sprintf_args(run_string_from_cstr("%-5s|%d|%t|%c|%v|%.80f"), args, 6);
    const char expected[] =
        "a\0b  |18446744073709551615|true|A|null|0.25"
        "000000000000000000000000000000000000000000000000000000000000000000000000000000";
    RUN_ASSERT(run_string_eq(out, run_string_from_parts(expected, sizeof(expected) - 1)));
    free((void *)out.ptr);
    out = run_fmt_sprintf_args(run_string_from_cstr("%T %T %T %T %T %T"), args, 6);
    RUN_ASSERT(run_string_eq(out, run_string_from_cstr("string u64 bool int null f64")));
    free((void *)out.ptr);
    out = run_fmt_sprintf_args(run_string_from_cstr("%z"), args + 3, 2);
    RUN_ASSERT(run_string_eq(out, run_string_from_cstr("%!z(BAD)%!(EXTRA null)")));
    free((void *)out.ptr);
}

static void test_snprintf_width_precision(void) {
    char buf[32] = {0};
    int n = run_fmt_snprintf(buf, sizeof(buf), "|%8.2f|", 12.3);
    RUN_ASSERT_EQ(n, 10);
    RUN_ASSERT_STR_EQ(buf, "|   12.30|");
}

static void test_snprintf_truncation_reports_full_size(void) {
    char buf[6] = {0};
    int n = run_fmt_snprintf(buf, sizeof(buf), "abcdefghi");
    RUN_ASSERT_EQ(n, 9);
    RUN_ASSERT_STR_EQ(buf, "abcde");
}

static void test_printf_and_printfln_counts(void) {
    int n1 = run_fmt_printf("%s", "");
    RUN_ASSERT_EQ(n1, 0);

    int n2 = run_fmt_printfln("%s", "");
    RUN_ASSERT_EQ(n2, 1);
}

void run_test_fmt(void) {
    TEST_SUITE("fmt");
    RUN_TEST(test_string_next_codepoint);
    RUN_TEST(test_string_concat_zero_value);
    RUN_TEST(test_sprintf_basic_types);
    RUN_TEST(test_format_verbs);
    RUN_TEST(test_binary_format);
    RUN_TEST(test_integer_formats_match_libc);
    RUN_TEST(test_integer_format_fixed_expectations);
    RUN_TEST(test_float_formats_match_libc);
#if defined(__APPLE__) || defined(__linux__)
    RUN_TEST(test_float_rounding_mode);
#endif
    RUN_TEST(test_format_boundaries);
    RUN_TEST(test_snprintf_width_precision);
    RUN_TEST(test_snprintf_truncation_reports_full_size);
    RUN_TEST(test_printf_and_printfln_counts);
}
