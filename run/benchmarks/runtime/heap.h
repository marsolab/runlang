// A separate, untimed process runs a single main task with RUN_MAXPROCS=1.
// Only direct calls from the rewritten objects enter these probes. Record
// requested sizes, including allocations still owned by pools on return.
#include <stdlib.h>
#include <string.h>

static _Thread_local int recording;
static uint64_t mallocs, callocs, reallocs, frees, requested, live, peak;
static uint64_t live_count, peak_count, preexisting, copies, copied;

// Use static storage so tracking cannot add allocator calls to the trace.
// Zero is the end of a bucket chain or of the reusable entry list.
enum { buckets = 65536, entries = 262144 };
static unsigned heads[buckets], spare, next_entry = 1;
static struct {
    uintptr_t ptr;
    size_t size;
    unsigned next;
} records[entries];

static unsigned bucket(uintptr_t ptr) {
    return ((ptr >> 4) ^ (ptr >> 20)) & (buckets - 1);
}

static void remember(void *ptr, size_t bytes) {
    if (!ptr)
        abort();
    unsigned i = spare;
    if (i)
        spare = records[i].next;
    else if (next_entry < entries)
        i = next_entry++;
    else
        abort();
    unsigned h = bucket((uintptr_t)ptr);
    records[i].ptr = (uintptr_t)ptr;
    records[i].size = bytes;
    records[i].next = heads[h];
    heads[h] = i;
    requested += bytes;
    live += bytes;
    if (live > peak)
        peak = live;
    if (++live_count > peak_count)
        peak_count = live_count;
}

static void forget(uintptr_t ptr) {
    unsigned *link = &heads[bucket(ptr)];
    while (*link) {
        unsigned i = *link;
        if (records[i].ptr == ptr) {
            *link = records[i].next;
            records[i].next = spare;
            spare = i;
            live -= records[i].size;
            --live_count;
            return;
        }
        link = &records[i].next;
    }
    ++preexisting;
}

void *trace_malloc(size_t size) {
    void *ptr = malloc(size);
    if (recording) {
        ++mallocs;
        remember(ptr, size);
    }
    return ptr;
}

void *trace_calloc(size_t n, size_t size) {
    void *ptr = calloc(n, size);
    if (recording) {
        ++callocs;
        remember(ptr, n * size);
    }
    return ptr;
}

void *trace_realloc(void *old, size_t size) {
    uintptr_t address = (uintptr_t)old;
    void *ptr = realloc(old, size);
    if (recording) {
        ++reallocs;
        if (address)
            forget(address);
        if (size || ptr)
            remember(ptr, size);
    }
    return ptr;
}

void trace_free(void *ptr) {
    if (recording && ptr) {
        ++frees;
        forget((uintptr_t)ptr);
    }
    free(ptr);
}

// These counts cover external libc calls only. Inline transfers, loops
// and Run's own memory instructions are invisible here.
void *trace_memcpy(void *dst, const void *src, size_t n) {
    if (recording) {
        ++copies;
        copied += n;
    }
    return memcpy(dst, src, n);
}

void *trace_memmove(void *dst, const void *src, size_t n) {
    if (recording) {
        ++copies;
        copied += n;
    }
    return memmove(dst, src, n);
}

static void print_heap(void) {
    printf("malloc %" PRIu64 "\ncalloc %" PRIu64 "\nrealloc %" PRIu64 "\nfree %" PRIu64 "\n",
           mallocs, callocs, reallocs, frees);
    printf("requested_bytes %" PRIu64 "\npeak_bytes %" PRIu64 "\npeak_blocks %" PRIu64 "\n",
           requested, peak, peak_count);
    printf("remaining_bytes %" PRIu64 "\nremaining_blocks %" PRIu64 "\npreexisting %" PRIu64 "\n",
           live, live_count, preexisting);
    printf("external_copies %" PRIu64 "\nexternal_copy_bytes %" PRIu64 "\n", copies, copied);
}

// stage1 exits directly. Record the live set immediately before that call.
_Noreturn void trace_os_exit(int64_t status) {
    if (recording && status == 0) {
        recording = 0;
        print_heap();
    }
    run_os_exit(status);
    abort();
}
