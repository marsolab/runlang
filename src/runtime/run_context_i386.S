/* Linux/Android i386 SysV cdecl. Save the post-return stack and the caller's
 * PC directly; restoring them resumes the suspended call on its own stack. */
.text
.p2align 4
.globl run_context_switch
.type run_context_switch,@function
run_context_switch:
    movl    4(%esp), %eax
    movl    8(%esp), %edx
    leal    4(%esp), %ecx
    movl    %ecx, 0(%eax)
    movl    (%esp), %ecx
    movl    %ecx, 4(%eax)
    movl    %ebx, 8(%eax)
    movl    %ebp, 12(%eax)
    movl    %esi, 16(%eax)
    movl    %edi, 20(%eax)
#ifdef __SSE__
    stmxcsr 24(%eax)
    ldmxcsr 24(%edx)
#endif
    fnstcw  28(%eax)
    fldcw   28(%edx)
    movl    8(%edx), %ebx
    movl    12(%edx), %ebp
    movl    16(%edx), %esi
    movl    20(%edx), %edi
    movl    0(%edx), %esp
    jmp     *4(%edx)
.size run_context_switch, .-run_context_switch

.p2align 4
.globl run_context_init
.type run_context_init,@function
run_context_init:
    movl    4(%esp), %eax
    movl    8(%esp), %ecx
    andl    $-16, %ecx
    movl    %ecx, 0(%eax)
    /* Both labels are local to .text. This also sets up the GOT base that
     * i386 PLT calls require, independent of the caller's shared object. */
    call    .Lhere
.Lhere:
    popl    %edx
    leal    .Lentry-.Lhere(%edx), %ecx
    movl    %ecx, 4(%eax)
    addl    $_GLOBAL_OFFSET_TABLE_+(.-.Lhere), %edx
    movl    %edx, 8(%eax)
    movl    $0, 12(%eax)
    movl    12(%esp), %ecx
    movl    %ecx, 16(%eax)
    movl    16(%esp), %ecx
    movl    %ecx, 20(%eax)
#ifdef __SSE__
    stmxcsr 24(%eax)
#endif
    fnstcw  28(%eax)
    ret
.size run_context_init, .-run_context_init

.type .Lentry,@function
.Lentry:
    .cfi_startproc
    .cfi_undefined %eip
    subl    $12, %esp
    pushl   %edi
    call    *%esi
    addl    $16, %esp
    call    run_g_exit@PLT
    ud2
    .cfi_endproc
.size .Lentry, .-.Lentry
.section .note.GNU-stack,"",@progbits
