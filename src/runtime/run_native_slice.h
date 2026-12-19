#ifndef RUN_NATIVE_SLICE_H
#define RUN_NATIVE_SLICE_H

#include "run_slice.h"

#include <stdint.h>

/* Private native backend ABI. Every nonzero slice handle names one descriptor.
 * Fresh results from new/range/append/args/escape must each be adopted once.
 * A descriptor can borrow backing storage; its generation is checked by the
 * regular Run slice runtime. Zero is not an empty descriptor. */
enum {
    RUN_NATIVE_SLICE_WORD,
    RUN_NATIVE_SLICE_STRING,
    RUN_NATIVE_SLICE_BYTE,
    RUN_NATIVE_SLICE_OBJECT,
    RUN_NATIVE_SLICE_REF,
    RUN_NATIVE_SLICE_SLICE,
    RUN_NATIVE_SLICE_CHANNEL,
};
run_slice_t *run_native_slice_ptr(int64_t slice);
int64_t run_native_slice_kind(int64_t slice);
int64_t run_native_slice_value_kind(int64_t slice_kind);
int64_t run_native_slice_owned(run_slice_t slice, int64_t kind);
int64_t run_native_slice_copy(int64_t slice, bool read_only);
void run_native_slice_drop(int64_t slice);
void run_native_slice_append_owned(int64_t slice, int64_t owned);
int64_t run_native_slice_append_value(int64_t frame, int64_t src, int64_t elem);
void run_native_slice_set_value(int64_t frame, int64_t src, int64_t index, int64_t elem);
int64_t run_native_slice_new(int64_t kind, int64_t capacity);
int64_t run_native_slice_range(int64_t src, int64_t lo, int64_t hi);
int64_t run_native_slice_append(int64_t src, int64_t elem);
int64_t run_native_slice_args(void);
/* Conversions copy bytes; adopt the result in its corresponding frame. */
int64_t run_native_slice_to_string(int64_t src);
int64_t run_native_slice_from_string(int64_t src);
int64_t run_native_slice_len(int64_t src);
/* For string elements get transfers one reference, set/append borrow elem. */
int64_t run_native_slice_get(int64_t src, int64_t index);
void run_native_slice_set(int64_t src, int64_t index, int64_t elem);

int64_t run_native_slice_frame_open(int64_t slots);
void run_native_slice_frame_close(int64_t frame);
void run_native_slice_frame_leave(int64_t frame, int64_t depth);
/* adopt consumes a fresh descriptor. store and borrow copy the header before
 * replacing the destination. All three return the destination's tracked handle.
 * depth is always lexical, including for adopted expression temporaries. */
int64_t run_native_slice_adopt(int64_t frame, int64_t index, int64_t owned, int64_t depth);
int64_t run_native_slice_store(int64_t frame, int64_t index, int64_t src, int64_t depth);
int64_t run_native_slice_borrow(int64_t frame, int64_t index, int64_t src, int64_t depth);
int64_t run_native_slice_escape(int64_t frame, int64_t src);

#endif
