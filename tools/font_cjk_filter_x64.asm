; Two hooks in FontCache::GetFontPlatformData share this cave:
;   entry 0 (hook 0xbe84309): the CJK filter below.
;   entry 5 (hook 0xbe84745): the exception to fingerprint-chromium's own random font
;           hiding (see random_hide_entry).
;
; The CJK filter runs after IsBasicFont
; and after --fingerprint / --disable-spoofing=font / kCreateFontByFamily /
; kLastResort checks have already passed. Family lookups and @font-face local()
; unique-name lookups both arrive here.
;
; [rbp+0x2f0] = libc++ std::string requested_family (UTF-8) at both hooks.
; The filter uses only scratch registers (rax, rcx, rdx, r8..r11) plus the stack for
; saved values and call/ret into lookup_suffixed and the shared cmdline_find; both entries
; preserve all callee-saved registers; no API calls or indirect branches (CFG-safe).
;
; Pass 0: allowlist of CJK fonts that ship in every Windows 10/11 image (Microsoft
;         YaHei/JhengHei, SimSun, NSimSun, SimSun-ExtB, the MingLiU *-ExtB faces, Yu
;         Gothic, MS Gothic): every family, full and PostScript name from their name
;         tables (all languages, e.g. 微软雅黑, MicrosoftYaHei-Bold, 游ゴシック Bold).
;         Exact match after case folding (ASCII and 2-byte Latin/Greek/Cyrillic
;         letters). If that misses, one trailing Blink weight or stretch suffix
;         (" regular", " medium", " semibold", " condensed", ...) is removed and the
;         allowlist is tried once more, as Blink does before giving up on a family
;         (lookup_suffixed). Hiding these fonts makes a "Windows" profile look unlike any
;         real Windows, while they say nothing about the user's language. They are allowed
;         only when the fingerprint-platform switch is absent, empty (fingerprint-chromium
;         then uses the host OS) or "windows"; for macos/linux they are blocked like
;         every other CJK family.
; Pass 1: block any other name containing UTF-8 CJK lead bytes (0xE3..0xE9, 0xEF).
; Pass 2: block names containing a token (language-pack zh-CN/zh-TW fonts,
;         Office/WPS/third-party CJK families).
;
; Tables after the entry stubs: allow and core entries (NUL-terminated, pre-folded) each
; ending with an empty entry; suffix entries (length byte + lower-case bytes) ending with a
; 0 byte; token entries (NUL-terminated) ending with an empty entry.
;
; On block: r15 = 0, dil = 0, jump to 0xbe84950 so requested_family is destroyed and
;           nullptr is returned.
; On allow: execute the displaced instructions from 0xbe84309 and jump to 0xbe84313.

jmp filter_entry
jmp random_hide_entry
w_platform:
.utf16z "fingerprint-platform="
allow_table:
.table allow
core_table:
.table core
suffix_table:
.suffixes suffixes
token_table:
.table tokens
filter_entry:
movsx rcx, byte ptr [rbp + 0x307]
lea rdx, [rbp + 0x2f0]
test rcx, rcx
jns sso_ok
mov rdx, qword ptr [rbp + 0x2f0]
mov rcx, qword ptr [rbp + 0x2f8]
sso_ok:
test rcx, rcx
jz allow
lea r8, [rip + allow_table]
call lookup_suffixed
test eax, eax
jz not_allowlisted
lea r8, [rip + w_platform]
call cmdline_find
test rax, rax
jz allow
test rcx, rcx
jz allow
movzx r9d, word ptr [rax]
test r9d, r9d
jz allow
cmp r9d, 0x22
je allow
test r8d, r8d
jnz platform_value
cmp r9d, 0x20
je allow
cmp r9d, 0x09
je allow
platform_value:
cmp rcx, 7
jb block_cjk
movabs r8, 0x0064006e00690077
cmp qword ptr [rax], r8
jne block_cjk
cmp dword ptr [rax + 8], 0x0077006f
jne block_cjk
cmp word ptr [rax + 12], 0x73
jne block_cjk
cmp rcx, 7
je allow
movzx r8d, word ptr [rax + 14]
test r8d, r8d
jz allow
cmp r8d, 0x22
je allow
cmp r8d, 0x20
je allow
cmp r8d, 0x09
je allow
jmp block_cjk
not_allowlisted:
xor r9d, r9d
utf8_loop:
movzx eax, byte ptr [rdx + r9]
cmp al, 0xef
je block_cjk
sub al, 0xe3
cmp al, 6
jbe block_cjk
inc r9
cmp r9, rcx
jb utf8_loop
lea r8, [rip + token_table]
next_token:
movzx eax, byte ptr [r8]
test al, al
jz allow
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
block_cjk:
xor r15d, r15d
xor edi, edi
jmp 0xbe84950
allow:
xorps xmm0, xmm0
movaps xmmword ptr [rbp + 0x2d0], xmm0
jmp 0xbe84313

; random_hide_entry (hook 0xbe84745, replacing `jbe 0xbe847fb`): fingerprint-chromium hides a
; family when hash(seed + name) * 2^-32 < 0.02 while the spoofed platform equals the host
; (windows). Flags still hold that ucomisd (0.02 vs value). Fonts that ship in every
; Windows 10/11 image (core table) and the allowlisted CJK core names are never hidden,
; because a real Windows always has them - also with one Blink weight/stretch suffix
; ("Arial Medium"), which Blink resolves to the base family; every other family keeps the
; seeded 2% hiding, so environments still differ in their Office / user-installed fonts.
; Keep -> 0xbe847fb (dil = 1), hide -> 0xbe8474b (dil = 0). All registers are preserved;
; flags are dead at both targets.
random_hide_entry:
jbe rh_keep
push rax
push rcx
push rdx
push r8
push r9
push r10
push r11
movsx rcx, byte ptr [rbp + 0x307]
lea rdx, [rbp + 0x2f0]
test rcx, rcx
jns rh_sso_ok
mov rdx, qword ptr [rbp + 0x2f0]
mov rcx, qword ptr [rbp + 0x2f8]
rh_sso_ok:
xor eax, eax
test rcx, rcx
jz rh_decide
lea r8, [rip + core_table]
call lookup_suffixed
test eax, eax
jnz rh_decide
lea r8, [rip + allow_table]
call lookup_suffixed
rh_decide:
test eax, eax
pop r11
pop r10
pop r9
pop r8
pop rdx
pop rcx
pop rax
jnz rh_keep
jmp 0xbe8474b
rh_keep:
jmp 0xbe847fb

; lookup_suffixed: rdx = name, rcx = length, r8 = table. eax = 1 if the table holds the name,
; or else the name without the first Blink weight/stretch suffix it ends with (suffix_table
; order, name longer than the suffix, ASCII case-insensitive), else 0. That is the one retry
; Blink makes for a family it cannot find. Clobbers r9, r10, r11; preserves rdx, rcx, r8.
lookup_suffixed:
call table_lookup
test eax, eax
jnz ls_done
push rcx
push r8
lea r8, [rip + suffix_table]
ls_next:
movzx eax, byte ptr [r8]
test eax, eax
jz ls_out
mov rcx, qword ptr [rsp + 8]
cmp rcx, rax
jbe ls_skip
mov r9, rcx
sub r9, rax
xor r10d, r10d
ls_cmp:
cmp r10, rax
je ls_hit
movzx r11d, byte ptr [rdx + r9]
cmp r11d, 0x41
jb ls_nolower
cmp r11d, 0x5a
ja ls_nolower
or r11d, 0x20
ls_nolower:
cmp r11b, byte ptr [r8 + r10 + 1]
jne ls_skip
inc r9
inc r10
jmp ls_cmp
ls_hit:
sub rcx, rax
mov r8, qword ptr [rsp]
call table_lookup
jmp ls_out
ls_skip:
movzx eax, byte ptr [r8]
lea r8, [r8 + rax + 1]
jmp ls_next
ls_out:
pop r8
pop rcx
ls_done:
ret

; table_lookup: rdx = name, rcx = length, r8 = table. eax = 1 if an entry equals the name after
; case folding, else 0. Folding (same as repair_canvas.fold, which pre-folds the table):
; ASCII A-Z, and 2-byte UTF-8 letters of Latin-1 (U+00C0-00DE except U+00D7), Latin
; Extended-A pairs (not U+0130/0131; U+0178 -> U+00FF), Greek (tonos capitals, U+0391-03AB)
; and Cyrillic (U+0400-042F). Folding never changes a sequence's UTF-8 length, so name and
; entry advance together. Clobbers r9, r10, r11; preserves rdx, rcx, r8.
table_lookup:
push r8
al_next:
cmp byte ptr [r8], 0
je al_miss
xor r9d, r9d
al_cmp:
movzx eax, byte ptr [r8 + r9]
test eax, eax
jz al_entry_end
cmp r9, rcx
jae al_skip
movzx r10d, byte ptr [rdx + r9]
cmp r10d, 0x80
jb al_ascii
cmp r10d, 0xc2
jb al_byte
cmp r10d, 0xdf
ja al_byte
lea r11, [r9 + 1]
cmp r11, rcx
jae al_byte
movzx r11d, byte ptr [rdx + r11]
mov r10d, r11d
and r10d, 0xc0
cmp r10d, 0x80
jne al_raw_lead
movzx r10d, byte ptr [rdx + r9]
and r10d, 0x1f
shl r10d, 6
and r11d, 0x3f
or r10d, r11d
cmp r10d, 0xc0
jb fold_done
cmp r10d, 0xde
ja fold_ext_a
cmp r10d, 0xd7
je fold_done
add r10d, 0x20
jmp fold_done
fold_ext_a:
cmp r10d, 0x100
jb fold_done
cmp r10d, 0x17f
ja fold_greek
cmp r10d, 0x130
je fold_done
cmp r10d, 0x131
je fold_done
cmp r10d, 0x178
jne fold_ext_a_pairs
mov r10d, 0xff
jmp fold_done
fold_ext_a_pairs:
cmp r10d, 0x137
jbe fold_even
cmp r10d, 0x148
jbe fold_odd_from_139
cmp r10d, 0x149
je fold_done
cmp r10d, 0x177
jbe fold_even
cmp r10d, 0x17e
jbe fold_odd
jmp fold_done
fold_odd_from_139:
cmp r10d, 0x139
jb fold_done
fold_odd:
test r10d, 1
jz fold_done
inc r10d
jmp fold_done
fold_even:
test r10d, 1
jnz fold_done
inc r10d
jmp fold_done
fold_greek:
cmp r10d, 0x386
jne fold_greek_2
mov r10d, 0x3ac
jmp fold_done
fold_greek_2:
cmp r10d, 0x388
jb fold_done
cmp r10d, 0x38a
ja fold_greek_3
add r10d, 0x25
jmp fold_done
fold_greek_3:
cmp r10d, 0x38c
jne fold_greek_4
mov r10d, 0x3cc
jmp fold_done
fold_greek_4:
cmp r10d, 0x38e
jb fold_done
cmp r10d, 0x38f
ja fold_greek_5
add r10d, 0x3f
jmp fold_done
fold_greek_5:
cmp r10d, 0x391
jb fold_done
cmp r10d, 0x3ab
ja fold_cyrillic
cmp r10d, 0x3a2
je fold_done
add r10d, 0x20
jmp fold_done
fold_cyrillic:
cmp r10d, 0x400
jb fold_done
cmp r10d, 0x40f
ja fold_cyrillic_2
add r10d, 0x50
jmp fold_done
fold_cyrillic_2:
cmp r10d, 0x42f
ja fold_done
add r10d, 0x20
fold_done:
mov r11d, r10d
shr r11d, 6
or r11d, 0xc0
cmp r11d, eax
jne al_skip
and r10d, 0x3f
or r10d, 0x80
cmp r10b, byte ptr [r8 + r9 + 1]
jne al_skip
add r9, 2
jmp al_cmp
al_raw_lead:
movzx r10d, byte ptr [rdx + r9]
jmp al_byte
al_ascii:
lea r11d, [r10 - 0x41]
cmp r11d, 25
ja al_byte
or r10d, 0x20
al_byte:
cmp r10d, eax
jne al_skip
inc r9
jmp al_cmp
al_entry_end:
cmp r9, rcx
je al_hit
al_skip:
inc r8
cmp byte ptr [r8 - 1], 0
jne al_skip
jmp al_next
al_hit:
mov eax, 1
pop r8
ret
al_miss:
xor eax, eax
pop r8
ret

