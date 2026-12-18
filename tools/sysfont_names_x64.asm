; Hook in gfx::SystemFonts::Initialize (function 0x7cceef0), immediately after
; SystemParametersInfoW(SPI_GETNONCLIENTMETRICS, 0x1f8, &metrics, 0) at 0x7ccef84.
; Displaced: 0x7ccef8a xorpd xmm0, xmm0 / movapd [rsp+0x20], xmm0; resume at 0x7ccef94.
;
; NONCLIENTMETRICSW lives at [rsp+0x40]; the five LOGFONTW.lfFaceName fields are
;   caption +0x74, small caption +0xd8, menu +0x13c, status +0x198, message +0x1f4.
; These names become CSS `font: menu | small-caption | status-bar` (renderer prefs)
; and on a zh-CN/ja-JP/ko-KR Windows reveal "Microsoft YaHei UI" etc. A stock
; Windows 10/11 in any Latin locale reports "Segoe UI" for all five, so the names
; are replaced with that. Sizes, weights and all other metrics stay untouched.
;
; Only when the process has a fingerprint= switch and its disable-spoofing value does
; not contain "font". Switches are found by cmdline_find; the value is read up to the
; first unquoted space/tab, toggling on unescaped quotes, so --disable-spoofing="canvas,
; font", "--disable-spoofing=canvas, font" and --disable-spoofing="canvas,"font all count.
; rax/rcx/rdx/r8-r11 are dead at the hook; esi (font id), rbx, rdi and rsp are
; preserved. No API calls.

lea r8, [rip + w_fingerprint]
call cmdline_find
test rax, rax
jz done
lea r8, [rip + w_disable]
call cmdline_find
test rax, rax
jz apply
scan_disable:
xor r9d, r9d
scan_next:
test rcx, rcx
jz apply
movzx edx, word ptr [rax]
test edx, edx
jz apply
cmp edx, 0x5c
jne scan_not_bs
inc r9d
jmp scan_advance_keep
scan_not_bs:
cmp edx, 0x22
jne scan_not_quote
test r9d, 1
jnz scan_plain
xor r8d, 1
xor r9d, r9d
jmp scan_advance
scan_not_quote:
test r8d, r8d
jnz scan_plain
cmp edx, 0x20
je apply
cmp edx, 0x09
je apply
scan_plain:
xor r9d, r9d
cmp rcx, 4
jb apply
cmp dword ptr [rax], 0x006f0066
jne scan_advance
cmp dword ptr [rax + 4], 0x0074006e
je done
scan_advance:
add rax, 2
dec rcx
jmp scan_next
scan_advance_keep:
add rax, 2
dec rcx
jmp scan_next
apply:
movabs rax, 0x006f006700650053
movabs rdx, 0x0049005500200065
mov qword ptr [rsp + 0x74], rax
mov qword ptr [rsp + 0x7c], rdx
mov word ptr [rsp + 0x84], 0
mov qword ptr [rsp + 0xd8], rax
mov qword ptr [rsp + 0xe0], rdx
mov word ptr [rsp + 0xe8], 0
mov qword ptr [rsp + 0x13c], rax
mov qword ptr [rsp + 0x144], rdx
mov word ptr [rsp + 0x14c], 0
mov qword ptr [rsp + 0x198], rax
mov qword ptr [rsp + 0x1a0], rdx
mov word ptr [rsp + 0x1a8], 0
mov qword ptr [rsp + 0x1f4], rax
mov qword ptr [rsp + 0x1fc], rdx
mov word ptr [rsp + 0x204], 0
done:
xorpd xmm0, xmm0
movapd xmmword ptr [rsp + 0x20], xmm0
jmp 0x7ccef94
w_fingerprint:
.utf16z "fingerprint="
w_disable:
.utf16z "disable-spoofing="
