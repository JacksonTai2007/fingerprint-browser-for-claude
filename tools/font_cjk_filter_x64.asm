; Runs inside FontCache::GetFontPlatformData (0xbe84309), after IsBasicFont
; and after --fingerprint / --disable-spoofing=font / kCreateFontByFamily /
; kLastResort checks have already passed.
;
; [rbp+0x2f0] = libc++ std::string requested_family (UTF-8).
; Leaf routine: uses only scratch registers (rax, rcx, rdx, r8..r11), preserves
; rsp and all callee-saved registers on the allow path, and uses no calls or
; indirect branches (CFG-safe).
;
; Pass 1: Block any family name containing UTF-8 CJK bytes (0xE3..0xE9 or 0xEF),
;         covering all Chinese-character font names (微软雅黑, 微軟正黑體, 苹方, etc.).
; Pass 2: Case-insensitive ASCII substring search across two NUL-separated token
;         tables: table1 immediately following this code in .text slack, and
;         table2 in .rdata slack (patched by repair_canvas.py at lea r8, [rip+0]).
;
; On match: set return value r15=0 and dil=0, jump to 0xbe84950 so
;           requested_family is properly destroyed and nullptr is returned.
; On miss:  execute the displaced instructions from 0xbe84309 and jump to 0xbe84313.

movsx rcx, byte ptr [rbp + 0x307]
lea rdx, [rbp + 0x2f0]
test rcx, rcx
jns sso_ok
mov rdx, qword ptr [rbp + 0x2f0]
mov rcx, qword ptr [rbp + 0x2f8]
sso_ok:
test rcx, rcx
jz allow
xor r8d, r8d
utf8_loop:
movzx eax, byte ptr [rdx + r8]
cmp al, 0xef
je block_cjk
sub al, 0xe3
cmp al, 6
jbe block_cjk
inc r8
cmp r8, rcx
jb utf8_loop
lea r8, [rip + table1]
xor r11d, r11d
next_token:
movzx eax, byte ptr [r8]
test al, al
jz table_done
xor r9d, r9d
scan_pos:
cmp r9, rcx
jae advance_token
xor r10d, r10d
cmp_loop:
movzx eax, byte ptr [r8 + r10]
test al, al
jz block_cjk
mov rax, r9
add rax, r10
cmp rax, rcx
jae advance_token
movzx eax, byte ptr [rdx + rax]
cmp al, 0x41
jb no_lower
cmp al, 0x5a
ja no_lower
or al, 0x20
no_lower:
cmp al, byte ptr [r8 + r10]
jne next_pos
inc r10
jmp cmp_loop
next_pos:
inc r9
jmp scan_pos
advance_token:
inc r8
cmp byte ptr [r8 - 1], 0
jne advance_token
jmp next_token
table_done:
test r11d, r11d
jnz allow
inc r11d
lea r8, [rip + 0]
jmp next_token
block_cjk:
xor r15d, r15d
xor edi, edi
jmp 0xbe84950
allow:
xorps xmm0, xmm0
movaps xmmword ptr [rbp + 0x2d0], xmm0
jmp 0xbe84313
table1:
