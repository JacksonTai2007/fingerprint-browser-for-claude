; Shared subroutine appended to hooks that need a command-line switch value.
; Reads the current process command line from the PEB (no API calls), so it works
; in sandboxed renderers too.
;
; in : r8  = switch name plus '=', UTF-16LE, lower-case ASCII, NUL-terminated, without
;            any prefix (for example L"lang=")
; out: rax = pointer to the first UTF-16 unit of the value (after an opening quote), or 0
;      rcx = UTF-16 units left in the command line from rax (0 if absent)
;      r8  = 1 if the value starts inside double quotes (spaces do not end it), else 0
; clobbers: rdx, r9, r10, r11, flags. rbx, rsi, rdi, r12-r14 are saved on the stack.
;
; Splitting follows CommandLineToArgvW: argv[0] runs to its closing quote (or the first
; space/tab) and the next argument may start right after it; arguments split on
; unquoted spaces/tabs; '"' toggles quoting unless preceded by an odd number of
; backslashes; inside quotes '""' is a literal quote and ends quoting.
; Switches follow base::CommandLine on Windows: leading whitespace of an argument is
; trimmed (the Unicode set of base::TrimWhitespace); "--name=", "-name=" or "/name=" at
; the start of an argument (after its opening quote, if any), the name compared
; ASCII-case-insensitively; a bare "--" ends switch parsing; the LAST occurrence wins.
; Not modeled: --single-argument, quotes inside a switch name ("--l"ang=), and escape
; sequences inside a value beyond what each caller handles. The launcher and Chromium's
; own child command lines never produce these.

cmdline_find:
push rbx
push rsi
push rdi
push r12
push r13
push r14
mov rax, qword ptr gs:[0x60]
mov rax, qword ptr [rax + 0x20]
movzx ecx, word ptr [rax + 0x70]
mov rdx, qword ptr [rax + 0x78]
shr ecx, 1
xor r9d, r9d
xor ebx, ebx
xor esi, esi
xor edi, edi
xor r12d, r12d
xor r13d, r13d
test rcx, rcx
jz cf_done
cmp word ptr [rdx], 0x22
jne cf_arg0_plain
inc r9
cf_arg0_quoted:
cmp r9, rcx
jae cf_done
movzx r10d, word ptr [rdx + r9*2]
inc r9
test r10d, r10d
jz cf_done
cmp r10d, 0x22
jne cf_arg0_quoted
mov esi, 1
jmp cf_loop
cf_arg0_plain:
cmp r9, rcx
jae cf_done
movzx r10d, word ptr [rdx + r9*2]
test r10d, r10d
jz cf_done
cmp r10d, 0x20
je cf_loop
cmp r10d, 0x09
je cf_loop
inc r9
jmp cf_arg0_plain
cf_loop:
cmp r9, rcx
jae cf_done
movzx r10d, word ptr [rdx + r9*2]
test r10d, r10d
jz cf_done
test ebx, ebx
jnz cf_not_sep
cmp r10d, 0x20
je cf_sep
cmp r10d, 0x09
jne cf_not_sep
cf_sep:
mov esi, 1
xor r13d, r13d
inc r9
jmp cf_loop
cf_not_sep:
test esi, esi
jz cf_not_lead
cmp r10d, 0x20
je cf_lead_ws
cmp r10d, 0x09
jb cf_not_lead
cmp r10d, 0x0d
jbe cf_lead_ws
cmp r10d, 0x85
je cf_lead_ws
cmp r10d, 0xa0
je cf_lead_ws
cmp r10d, 0x1680
je cf_lead_ws
cmp r10d, 0x2000
jb cf_not_lead
cmp r10d, 0x200a
jbe cf_lead_ws
cmp r10d, 0x2028
je cf_lead_ws
cmp r10d, 0x2029
je cf_lead_ws
cmp r10d, 0x202f
je cf_lead_ws
cmp r10d, 0x205f
je cf_lead_ws
cmp r10d, 0x3000
jne cf_not_lead
cf_lead_ws:
inc r9
jmp cf_loop
cf_not_lead:
cmp r10d, 0x5c
jne cf_not_bs
inc r13d
xor esi, esi
inc r9
jmp cf_loop
cf_not_bs:
cmp r10d, 0x22
jne cf_plain
test r13d, 1
jnz cf_literal
xor r13d, r13d
test ebx, ebx
jz cf_toggle
lea r14, [r9 + 1]
cmp r14, rcx
jae cf_toggle
cmp word ptr [rdx + r14*2], 0x22
jne cf_toggle
xor ebx, ebx
xor esi, esi
add r9, 2
jmp cf_loop
cf_toggle:
xor ebx, 1
inc r9
jmp cf_loop
cf_literal:
xor r13d, r13d
xor esi, esi
inc r9
jmp cf_loop
cf_plain:
xor r13d, r13d
test esi, esi
jz cf_next
xor esi, esi
cmp r10d, 0x2d
jne cf_prefix
lea r14, [r9 + 1]
cmp r14, rcx
jae cf_prefix
cmp word ptr [rdx + r14*2], 0x2d
jne cf_prefix
lea r14, [r9 + 2]
cmp r14, rcx
jae cf_done
movzx r11d, word ptr [rdx + r14*2]
test r11d, r11d
jz cf_done
cmp r11d, 0x20
je cf_done
cmp r11d, 0x09
je cf_done
cmp r11d, 0x22
jne cf_prefix
test ebx, ebx
jnz cf_done
cf_prefix:
lea r11, [r9 + 1]
cmp r10d, 0x2f
je cf_name
cmp r10d, 0x2d
jne cf_next
cmp r11, rcx
jae cf_name
cmp word ptr [rdx + r11*2], 0x2d
jne cf_name
inc r11
cf_name:
xor r10d, r10d
cf_name_loop:
movzx eax, word ptr [r8 + r10*2]
test eax, eax
jz cf_match
lea r14, [r11 + r10]
cmp r14, rcx
jae cf_next
movzx r14d, word ptr [rdx + r14*2]
cmp r14d, 0x41
jb cf_cmp
cmp r14d, 0x5a
ja cf_cmp
or r14d, 0x20
cf_cmp:
cmp r14d, eax
jne cf_next
inc r10
jmp cf_name_loop
cf_match:
lea rdi, [r11 + r10]
mov r12d, ebx
test ebx, ebx
jnz cf_store
cmp rdi, rcx
jae cf_store
cmp word ptr [rdx + rdi*2], 0x22
jne cf_store
inc rdi
mov r12d, 1
cf_store:
inc rdi
cf_next:
inc r9
jmp cf_loop
cf_done:
xor eax, eax
xor r8d, r8d
test rdi, rdi
jz cf_none
dec rdi
lea rax, [rdx + rdi*2]
sub rcx, rdi
mov r8d, r12d
jmp cf_ret
cf_none:
xor ecx, ecx
cf_ret:
pop r14
pop r13
pop r12
pop rdi
pop rsi
pop rbx
ret
