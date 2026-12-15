# From PAX boot/tree.S at 0684f80fcc20a30c635bf4853454edd50f04303b (GPL-3.0-or-later).
        .text
        .globl pax_scan_nul
        .type pax_scan_nul, @function
pax_scan_nul:
        xorl    %eax, %eax
1:      cmpq    %rsi, %rax              /* the head: to an 8-aligned address */
        jae     5f
        leaq    (%rdi,%rax), %rcx
        testb   $7, %cl
        jz      2f
        cmpb    $0, (%rdi,%rax)
        je      6f
        incq    %rax
        jmp     1b
2:      movabsq $0x0101010101010101, %r8
        movabsq $0x8080808080808080, %r9
3:      movq    %rsi, %rdx              /* the body: while eight bytes are left */
        subq    %rax, %rdx
        cmpq    $8, %rdx
        jb      4f
        movq    (%rdi,%rax), %rcx
        movq    %rcx, %rdx
        subq    %r8, %rdx
        notq    %rcx
        andq    %rcx, %rdx
        andq    %r9, %rdx
        jnz     7f
        addq    $8, %rax
        jmp     3b
4:      cmpq    %rsi, %rax              /* the tail */
        jae     5f
        cmpb    $0, (%rdi,%rax)
        je      6f
        incq    %rax
        jmp     4b
5:      movq    %rsi, %rax              /* no zero byte */
6:      ret
7:      bsfq    %rdx, %rdx              /* the lowest flag: the first zero byte */
        shrq    $3, %rdx
        addq    %rdx, %rax
        ret
        .size pax_scan_nul, . - pax_scan_nul

        .section .note.GNU-stack, "", @progbits
