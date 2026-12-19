/* Symbolicate in-process. Mobile apps cannot invoke desktop developer tools. */
#include "run_stacktrace.h"

#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <unwind.h>

typedef struct {
    run_stack_entry_t *entries;
    size_t capacity;
    size_t count;
    size_t skip;
} mobile_trace_t;

static _Unwind_Reason_Code record_frame(struct _Unwind_Context *context, void *arg) {
    mobile_trace_t *trace = arg;
    if (trace->skip) {
        trace->skip--;
        return _URC_NO_REASON;
    }
    void *ip = (void *)(uintptr_t)_Unwind_GetIP(context);
    if (!ip)
        return _URC_END_OF_STACK;
    run_stack_entry_t *entry = &trace->entries[trace->count++];
    *entry = (run_stack_entry_t){.ip = ip};
    Dl_info info;
    if (dladdr(ip, &info)) {
        if (info.dli_sname)
            snprintf(entry->function, sizeof(entry->function), "%s", info.dli_sname);
        if (info.dli_fname)
            snprintf(entry->file, sizeof(entry->file), "%s", info.dli_fname);
    }
    return trace->count == trace->capacity ? _URC_END_OF_STACK : _URC_NO_REASON;
}

size_t run_stacktrace_capture(run_stack_entry_t *out, size_t max_count, size_t skip) {
    if (!out || !max_count || skip == SIZE_MAX)
        return 0;
    mobile_trace_t trace = {.entries = out, .capacity = max_count, .skip = skip + 1};
    _Unwind_Backtrace(record_frame, &trace);
    return trace.count;
}
