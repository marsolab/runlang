#ifndef RUN_NATIVE_STRING_H
#define RUN_NATIVE_STRING_H

#include <stddef.h>
#include <stdint.h>

/* Private scalar backend ABI. Zero is the empty string. Parameters borrow;
 * a string result transfers one reference. Frames belong to one activation. */
int64_t run_native_str_frame_open(int64_t slots);
void run_native_str_frame_close(int64_t frame);
void run_native_str_store(int64_t frame, int64_t slot, int64_t borrowed);
void run_native_str_adopt(int64_t frame, int64_t slot, int64_t owned);
void run_native_str_retain(int64_t value);
void run_native_str_drop(int64_t value);
/* C runtime bridge: copy size bytes and transfer one native string reference. */
int64_t run_native_str_from_bytes(const char *bytes, size_t size);
/* Borrow exact bytes while value is alive; length is run_native_str_len(value). */
const char *run_native_str_bytes(int64_t value);

/* Literal construction: allocate once, fill consecutive little-endian chunks,
 * then publish the finished string. All published strings are immutable. */
int64_t run_native_str_new(int64_t size);
void run_native_str_chunk(int64_t value, int64_t offset, int64_t word, int64_t count);
int64_t run_native_str_concat(int64_t left, int64_t right);
int64_t run_native_str_equal(int64_t left, int64_t right);
int64_t run_native_str_len(int64_t value);
int64_t run_native_str_range(int64_t value, int64_t lo, int64_t hi);
int64_t run_native_str_index(int64_t value, int64_t index);
/* Returns Unicode scalar * 8 + UTF-8 width (1..4). */
int64_t run_native_str_decode(int64_t value, int64_t offset);
void run_native_str_write(int64_t err, int64_t value);

// Boxes are borrowed for the duration of an immediately following format call.
// Kinds: 0 int, 1 bool, 2 string, 3 byte, 4 i8, 5 i16, 6 i32, 7 u32, 8 uint.
// Kinds 9 f64, 10 f32, 11 any, 12 null.
// Modes 0 sprintf, 1 sprint, 2 sprintln, 3 printf, 4 print, 5 println, 6 eprintln.
// finish consumes the list.
int64_t run_native_str_fmt_open(int64_t count);
void run_native_str_fmt_arg(int64_t list, int64_t kind, int64_t value);
int64_t run_native_str_fmt_slice(int64_t slice);
int64_t run_native_str_fmt_finish(int64_t list, int64_t mode, int64_t format);

#endif
