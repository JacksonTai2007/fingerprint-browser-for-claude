; Hook in the Windows TTS voice enumeration worker (function 0x4316f50), at the
; merge point 0x431788c just before `voices->push_back(voice)`.
; Displaced: 0x431788c mov r12, [rsp+0x38] / cmp r12, [rsp+0x40]; keep -> 0x4317896 (jae).
; Drop -> 0x43178c3: the compiler's own per-voice cleanup (CoTaskMemFree language,
; release attributes, CoTaskMemFree description, release token, ~VoiceData), which
; is also what the loop runs after a successful push_back; r12 is zeroed there and
; the loop continues with the next token.
;
; voice.lang is a libc++ std::string at [rsp+0xa8] (SSO size byte at +0x17, sign
; bit = heap mode with ptr +0 / size +8), filled from the token's Attributes\Language
; via LCIDToLocaleName, e.g. "zh-CN".
;
; Keep a voice only when its primary subtag equals the primary subtag of the
; browser's lang switch (ASCII case-insensitive; parsed like base::CommandLine by
; cmdline_find: --lang= / -lang= / /lang=, any case, quoted values, last one wins),
; e.g. --lang=en-US keeps en-US and en-GB voices and drops zh-CN ones. Without a
; lang switch (or with an empty value) every voice is kept. A voice without a
; language is dropped while a lang value is present.
;
; Live at the hook: rbx (index), rbp (&voice), rsi, rdi, r13, r14, xmm6; r15 must be
; 0x7fffffffffffffff on the drop path (the loop uses it as a std::string size mask;
; the keep path reloads it at 0x431789f). rax/rcx/rdx/r8-r11 and flags are dead.

lea r8, [rip + w_lang]
call cmdline_find
test rax, rax
jz keep
movsx r8, byte ptr [rsp + 0xbf]
lea rdx, [rsp + 0xa8]
test r8, r8
jns lang_ready
mov rdx, qword ptr [rsp + 0xa8]
mov r8, qword ptr [rsp + 0xb0]
lang_ready:
xor r9d, r9d
compare:
xor r10d, r10d
cmp r9, rcx
jae a_end
movzx r10d, word ptr [rax + r9*2]
cmp r10d, 0x2d
je a_end_zero
cmp r10d, 0x5f
je a_end_zero
cmp r10d, 0x20
je a_end_zero
cmp r10d, 0x22
je a_end_zero
cmp r10d, 0x09
je a_end_zero
cmp r10d, 0x2c
je a_end_zero
cmp r10d, 0x7f
ja drop
lea r11d, [r10 - 0x41]
cmp r11d, 25
ja a_ready
or r10d, 0x20
jmp a_ready
a_end_zero:
xor r10d, r10d
a_end:
a_ready:
test r10d, r10d
jnz a_nonempty
test r9, r9
jz keep
a_nonempty:
xor r11d, r11d
cmp r9, r8
jae b_ready
movzx r11d, byte ptr [rdx + r9]
cmp r11d, 0x2d
je b_end_zero
cmp r11d, 0x5f
je b_end_zero
cmp r11d, 0x41
jb b_ready
cmp r11d, 0x5a
ja b_ready
or r11d, 0x20
jmp b_ready
b_end_zero:
xor r11d, r11d
b_ready:
cmp r10d, r11d
jne mismatch
test r10d, r10d
jz keep
inc r9
jmp compare
keep:
mov r12, qword ptr [rsp + 0x38]
cmp r12, qword ptr [rsp + 0x40]
jmp 0x4317896
mismatch:
drop:
movabs r15, 0x7fffffffffffffff
jmp 0x43178c3
w_lang:
.utf16z "lang="
