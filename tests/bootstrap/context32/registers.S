/* Load distinct sentinels immediately before a yield and capture the live
 * hardware registers immediately after resumption, without compiler spills. */
.text
#if defined(__i386__)
.globl checked_switch
.type checked_switch,@function
checked_switch:
    pushl %ebx
    pushl %ebp
    pushl %esi
    pushl %edi
    subl $4, %esp
    movl 32(%esp), %eax
    movl 0(%eax), %ebx
    movl 4(%eax), %ebp
    movl 8(%eax), %esi
    movl 12(%eax), %edi
    pushl 28(%esp)
    pushl 28(%esp)
    call run_context_switch
    addl $12, %esp
    movl 32(%esp), %eax
    movl %ebx, 0(%eax)
    movl %ebp, 4(%eax)
    movl %esi, 8(%eax)
    movl %edi, 12(%eax)
    popl %edi
    popl %esi
    popl %ebp
    popl %ebx
    ret
.size checked_switch, .-checked_switch

.globl checked_entry
.type checked_entry,@function
checked_entry:
    leal 4(%esp), %eax
    testl $15, %eax
    jnz .Lbadstack
    jmp context_body
.Lbadstack:
    ud2
.size checked_entry, .-checked_entry

#elif defined(__arm__)
.syntax unified
.arch armv7-a
.fpu vfpv3-d16
.arm
.global checked_switch
.type checked_switch,%function
checked_switch:
    push {r3-r11, lr}
    vpush {d8-d15}
    ldmia r2!, {r4-r11}
    vldmia r2, {d8-d15}
    bl run_context_switch
    ldr r3, [sp, #64]
    stmia r3!, {r4-r11}
    vstmia r3, {d8-d15}
    vpop {d8-d15}
    pop {r3-r11, pc}
.size checked_switch, .-checked_switch

/* Deliberately enter in Thumb state to exercise blx and the saved LR bit. */
.thumb
.thumb_func
.global checked_entry
.type checked_entry,%function
checked_entry:
    mov r1, sp
    tst r1, #7
    bne .Lbadstack
    b.w context_body
.Lbadstack:
    udf #0
.size checked_entry, .-checked_entry
#endif
.section .note.GNU-stack,"",%progbits
