#include "run_owner.h"
typedef void (*stage1_fn)(void);
typedef struct { bool is_error; run_string_t error_msg; int64_t value; } result_int;
typedef struct { bool is_error; run_string_t error_msg, value; } result_string;
typedef struct s_DecodedRune s_DecodedRune;
struct s_DecodedRune {
int64_t m_scalar;
int64_t m_width;
};

#define f_normalizeCpuCount run_main__normalizeCpuCount
#define f_decodeUtf8 run_main__decodeUtf8
static s_DecodedRune owner_1_copy(s_DecodedRune, bool);
static bool owner_1_visit(void *, run_move_target_t *);
static void owner_1_claim(s_DecodedRune *, run_owner_root_t *, int);
static s_DecodedRune owner_1_move(s_DecodedRune, run_owner_root_t *, int);
static s_DecodedRune owner_1_copy(s_DecodedRune v, bool ro) {
return v; }
static bool owner_1_visit(void *slot, run_move_target_t *target) { s_DecodedRune *v = slot;
return false; }
static void owner_1_claim(s_DecodedRune *v, run_owner_root_t *roots, int depth) {
}
static s_DecodedRune owner_1_move(s_DecodedRune v, run_owner_root_t *roots, int depth) {
v = owner_1_copy(v, false); owner_1_claim(&v, roots, depth); return v; }


int64_t run_main__normalizeCpuCount(int64_t p0);
s_DecodedRune run_main__decodeUtf8(run_string_t p0);


int64_t run_main__normalizeCpuCount(int64_t p0) {
run_owner_root_t *owners = NULL;
{ char probe; run_stack_check(&probe); }
void *lifetime0 __attribute__((cleanup(run_owner_stack_end))) = NULL;
{
void *lifetime1 __attribute__((cleanup(run_owner_stack_end))) = NULL;
int64_t t1 = p0;
bool t2 = t1 < INT64_C(1);
if (t2)
{
void *lifetime2 __attribute__((cleanup(run_owner_stack_end))) = NULL;
return INT64_C(1);
}
int64_t t3 = p0;
return t3;
}
}

s_DecodedRune run_main__decodeUtf8(run_string_t p0) {
run_owner_root_t *owners = NULL;
{ char probe; run_stack_check(&probe); }
void *lifetime0 __attribute__((cleanup(run_owner_stack_end))) = NULL;
{
void *lifetime1 __attribute__((cleanup(run_owner_stack_end))) = NULL;
s_DecodedRune t4 = {0};
run_owner_root_t t4_root __attribute__((cleanup(run_owner_pop)));
run_owner_push(&t4_root, &owners, &t4, owner_1_visit, 1, true);
t4.m_scalar = INT64_C(65533);
t4.m_width = INT64_C(1);
s_DecodedRune t5 = owner_1_move(t4, owners, 1);
run_owner_root_t t5_root __attribute__((cleanup(run_owner_pop)));
run_owner_push(&t5_root, &owners, &t5, owner_1_visit, 1, false);
uint8_t t6 = run_string_byte_at(p0, INT64_C(0));
int64_t t7 = (int64_t)(t6);
int64_t t8 = t7;
int64_t t9 = t8;
bool t10 = t9 < INT64_C(128);
if (t10)
{
void *lifetime2 __attribute__((cleanup(run_owner_stack_end))) = NULL;
s_DecodedRune t11 = {0};
run_owner_root_t t11_root __attribute__((cleanup(run_owner_pop)));
run_owner_push(&t11_root, &owners, &t11, owner_1_visit, 2, true);
int64_t t12 = t8;
t11.m_scalar = t12;
t11.m_width = INT64_C(1);
return owner_1_move(t11, owners, -1);
}
int64_t t13 = t8;
bool t14 = t13 < INT64_C(194);
bool t15 = t14;
if (!t15) {
int64_t t16 = t8;
bool t17 = t16 > INT64_C(244);
t15 = t17; }
if (t15)
{
void *lifetime2 __attribute__((cleanup(run_owner_stack_end))) = NULL;
s_DecodedRune t18 = owner_1_copy(t5, false);
run_owner_root_t t18_root __attribute__((cleanup(run_owner_pop)));
run_owner_push(&t18_root, &owners, &t18, owner_1_visit, 2, true);
return owner_1_move(t18, owners, -1);
}
int64_t t19 = INT64_C(2);
int64_t t20 = t8;
int64_t t21 = (int64_t)((uint64_t)(t20) - (uint64_t)(INT64_C(192)));
int64_t t22 = t21;
int64_t t23 = INT64_C(128);
int64_t t24 = t8;
bool t25 = t24 >= INT64_C(240);
if (t25)
{
void *lifetime2 __attribute__((cleanup(run_owner_stack_end))) = NULL;
t19 = INT64_C(4);
int64_t t26 = t8;
int64_t t27 = (int64_t)((uint64_t)(t26) - (uint64_t)(INT64_C(240)));
t22 = t27;
t23 = INT64_C(65536);
}
else {
int64_t t28 = t8;
bool t29 = t28 >= INT64_C(224);
if (t29)
{
void *lifetime2 __attribute__((cleanup(run_owner_stack_end))) = NULL;
t19 = INT64_C(3);
int64_t t30 = t8;
int64_t t31 = (int64_t)((uint64_t)(t30) - (uint64_t)(INT64_C(224)));
t22 = t31;
t23 = INT64_C(2048);
}
}
int64_t t32 = (p0).len;
int64_t t33 = t19;
bool t34 = t32 < t33;
if (t34)
{
void *lifetime2 __attribute__((cleanup(run_owner_stack_end))) = NULL;
s_DecodedRune t35 = owner_1_copy(t5, false);
run_owner_root_t t35_root __attribute__((cleanup(run_owner_pop)));
run_owner_push(&t35_root, &owners, &t35, owner_1_visit, 2, true);
return owner_1_move(t35, owners, -1);
}
int64_t t36 = INT64_C(1);
for (;;) {
run_preemption_check();
int64_t t37 = t36;
int64_t t38 = t19;
bool t39 = t37 < t38;
if (!(t39)) break;
{
void *lifetime2 __attribute__((cleanup(run_owner_stack_end))) = NULL;
int64_t t40 = t36;
uint8_t t41 = run_string_byte_at(p0, t40);
int64_t t42 = (int64_t)(t41);
int64_t t43 = t42;
int64_t t44 = t43;
bool t45 = t44 < INT64_C(128);
bool t46 = t45;
if (!t46) {
int64_t t47 = t43;
bool t48 = t47 >= INT64_C(192);
t46 = t48; }
if (t46)
{
void *lifetime3 __attribute__((cleanup(run_owner_stack_end))) = NULL;
s_DecodedRune t49 = owner_1_copy(t5, false);
run_owner_root_t t49_root __attribute__((cleanup(run_owner_pop)));
run_owner_push(&t49_root, &owners, &t49, owner_1_visit, 3, true);
return owner_1_move(t49, owners, -1);
}
int64_t t50 = t22;
int64_t t51 = (int64_t)((uint64_t)(t50) * (uint64_t)(INT64_C(64)));
int64_t t52 = t43;
int64_t t53 = (int64_t)((uint64_t)(t51) + (uint64_t)(t52));
int64_t t54 = (int64_t)((uint64_t)(t53) - (uint64_t)(INT64_C(128)));
t22 = t54;
int64_t t55 = t36;
int64_t t56 = (int64_t)((uint64_t)(t55) + (uint64_t)(INT64_C(1)));
t36 = t56;
}
}
int64_t t57 = t22;
int64_t t58 = t23;
bool t59 = t57 < t58;
bool t60 = t59;
if (!t60) {
int64_t t61 = t22;
bool t62 = t61 > INT64_C(1114111);
t60 = t62; }
if (t60)
{
void *lifetime2 __attribute__((cleanup(run_owner_stack_end))) = NULL;
s_DecodedRune t63 = owner_1_copy(t5, false);
run_owner_root_t t63_root __attribute__((cleanup(run_owner_pop)));
run_owner_push(&t63_root, &owners, &t63, owner_1_visit, 2, true);
return owner_1_move(t63, owners, -1);
}
int64_t t64 = t22;
bool t65 = t64 >= INT64_C(55296);
bool t66 = t65;
if (t66) {
int64_t t67 = t22;
bool t68 = t67 <= INT64_C(57343);
t66 = t68; }
if (t66)
{
void *lifetime2 __attribute__((cleanup(run_owner_stack_end))) = NULL;
s_DecodedRune t69 = owner_1_copy(t5, false);
run_owner_root_t t69_root __attribute__((cleanup(run_owner_pop)));
run_owner_push(&t69_root, &owners, &t69, owner_1_visit, 2, true);
return owner_1_move(t69, owners, -1);
}
s_DecodedRune t70 = {0};
run_owner_root_t t70_root __attribute__((cleanup(run_owner_pop)));
run_owner_push(&t70_root, &owners, &t70, owner_1_visit, 1, true);
int64_t t71 = t22;
t70.m_scalar = t71;
int64_t t72 = t19;
t70.m_width = t72;
return owner_1_move(t70, owners, -1);
}
}
