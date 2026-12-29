/* Android armeabi-v7a provides VFPv3-D16 even with softfp parameter passing.
 * bx/blx honor the low Thumb bit on saved return PCs and entry functions. */
.syntax unified
.arch armv7-a
.fpu vfpv3-d16
.arm
.text
.p2align 2
.global run_context_switch
.type run_context_switch,%function
run_context_switch:
    stmia   r0, {sp, lr}
    add     ip, r0, #8
    stmia   ip!, {r4-r11}
    vstmia  ip!, {d8-d15}
    vmrs    r2, fpscr
    str     r2, [ip]

    add     ip, r1, #8
    ldmia   ip!, {r4-r11}
    vldmia  ip!, {d8-d15}
    ldr     r2, [ip]
    vmsr    fpscr, r2
    ldmia   r1, {sp, lr}
    bx      lr
.size run_context_switch, .-run_context_switch

.p2align 2
.global run_context_init
.type run_context_init,%function
run_context_init:
    bic     r1, r1, #7
    str     r1, [r0]
    adr     ip, .Lentry
    str     ip, [r0, #4]
    str     r2, [r0, #8]       /* r4 = entry */
    str     r3, [r0, #12]      /* r5 = arg */
    mov     ip, #0
    str     ip, [r0, #16]
    str     ip, [r0, #20]
    str     ip, [r0, #24]
    str     r9, [r0, #28]      /* retain the platform register */
    str     ip, [r0, #32]
    str     ip, [r0, #36]      /* root frame pointer */
    add     ip, r0, #40
    vstmia  ip!, {d8-d15}
    vmrs    r1, fpscr
    str     r1, [ip]
    bx      lr
.size run_context_init, .-run_context_init

.type .Lentry,%function
.Lentry:
    .fnstart
    .cantunwind
    mov     r0, r5
    blx     r4
    bl      run_g_exit
    udf     #0
    .fnend
.size .Lentry, .-.Lentry
.section .note.GNU-stack,"",%progbits
