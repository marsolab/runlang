#undef NDEBUG
#include "run_owner.h"
#include <assert.h>
#include <string.h>

typedef struct { double x, y, z; } triple;
typedef struct { float x, y; } pair;
typedef struct { int64_t count; double weight; } mixed;
typedef struct { int32_t data[3]; } digits;
typedef struct {
    int tag;
    union { int64_t number; run_string_t text; } data;
} choice;

extern double run_main__scale(double, int16_t, float);
extern int32_t run_main__small(int8_t, uint16_t);
extern void run_main__bump(run_gen_ref_t);
extern choice run_main__selectText(choice);
extern triple run_main__turn(triple, double);
extern pair run_main__transform(pair, pair (*)(pair));
extern mixed run_main__measure(int64_t, mixed);
extern digits run_main__digits(digits);
extern void run_main__post(run_chan_t *);
extern int64_t run_main__fetch(run_chan_t *);
extern run_chan_t *run_main__channel(void);
extern run_string_t run_main__readMessage(run_chan_t *);

static pair transpose(pair v) { return (pair){v.y + 1, v.x - 1}; }

int main(void) {
    assert(run_main__scale(2.5, -4, 0.25f) == -9.75);
    assert(run_main__small(-7, 50000) == 49993);
    int64_t x = 40;
    run_main__bump(run_gen_ref_stack(&x));
    assert(x == 42);
    choice val = run_main__selectText((choice){0});
    assert(val.tag == 1 && val.data.number == 42);
    val = run_main__selectText((choice){2, {.text = run_string_from_cstr("Hi")}});
    assert(val.tag == 2 && val.data.text.len == 3 && !memcmp(val.data.text.ptr, "Hi!", 3));
    run_owner_string_drop(&val.data.text);
    digits d = run_main__digits((digits){{1, 2, 3}});
    assert(d.data[0] == 3 && d.data[1] == 1 && d.data[2] == 2);
    triple t = run_main__turn((triple){1.25, -2.5, 7}, 1.5);
    assert(t.x == 7 && t.y == 1.25 && t.z == -1);
    pair p = run_main__transform((pair){5, -1}, transpose);
    assert(p.x == 0 && p.y == 4);
    mixed m = run_main__measure(3, (mixed){39, 2.75});
    assert(m.count == 42 && m.weight == 3.25);

    run_chan_t *ints = run_chan_new(sizeof(int64_t), 1);
    run_main__post(ints);
    int64_t n = 0;
    run_chan_recv(ints, &n);
    assert(n == 42);
    n = -17;
    run_chan_send(ints, &n);
    assert(run_main__fetch(ints) == -17);
    run_chan_close(ints);
    run_chan_release(ints);
    run_chan_t *texts = run_main__channel();
    run_string_t text;
    run_chan_recv(texts, &text);
    assert(text.len == 6 && memcmp(text.ptr, "native", 6) == 0);
    run_owner_string_drop(&text);
    text = run_string_from_cstr("host");
    run_chan_send(texts, &text);
    text = run_main__readMessage(texts);
    assert(text.len == 4 && memcmp(text.ptr, "host", 4) == 0);
    run_owner_string_drop(&text);
    run_chan_close(texts);
    run_chan_release(texts);
    return 0;
}
