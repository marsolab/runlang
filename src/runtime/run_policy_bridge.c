// Keep generated names private to the runtime and the snapshot reproducible.
#define run_main__normalizeCpuCount run_runtime_policy_normalize_cpu_count
#define run_main__decodeUtf8 run_runtime_policy_decode_utf8
#include "run_policy_snapshot.inc"

int64_t run_string_next_codepoint(run_string_t s, int64_t *offset) {
    size_t start = (size_t)*offset;
    if (start >= s.len)
        return run_string_byte_at(s, start); // Preserve the string index diagnostic.

    size_t remaining = s.len - start;
    run_string_t window = run_string_from_parts(s.ptr + start, remaining < 4 ? remaining : 4);
    s_DecodedRune decoded = run_runtime_policy_decode_utf8(window);
    *offset += decoded.m_width;
    return decoded.m_scalar;
}
