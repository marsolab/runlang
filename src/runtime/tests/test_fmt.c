#include "test_framework.h"
#include "../run_fmt.h"

#include <stdlib.h>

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
    run_string_t out = run_fmt_sprintf("int=%d float=%.2f bool=%s char=%c str=%s", 42, 3.14159, "true", 'x', "ok");
    RUN_ASSERT(out.ptr != NULL);
    RUN_ASSERT_EQ(out.len, 41);
    RUN_ASSERT_STR_EQ(out.ptr, "int=42 float=3.14 bool=true char=x str=ok");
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
    RUN_TEST(test_snprintf_width_precision);
    RUN_TEST(test_snprintf_truncation_reports_full_size);
    RUN_TEST(test_printf_and_printfln_counts);
}
