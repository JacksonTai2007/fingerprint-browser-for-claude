; Runs after the original command-line seed loader, within ShuffleSubchannelColorData.
; rbx = SkImageInfo*, [rbp+8] = pixel buffer, [rbp+0x18] = optional rowBytes.
; [rbp+0x100] = original libc++ seed string. Original prologue/seed destructor/epilogue remain.
; Supports opaque RGBA8888/BGRA8888 only. Never reads a neighboring pixel.
; Hash masked canonical RGB + seed; replace only RGB low bits. Idempotent and crop-independent.

mov r15d, dword ptr [rbx+8]
cmp r15d, 4
je supported
cmp r15d, 6
jne finish
supported:
mov r12d, dword ptr [rbx+0x10]
mov r13d, dword ptr [rbx+0x14]
mov r14, qword ptr [rbp+0x18]
mov eax, r12d
shl rax, 2
test r14, r14
cmovz r14, rax
cmp r14, rax
jb finish
mov rdi, qword ptr [rbp+8]
test rdi, rdi
jz finish
lea rcx, [rbp+0x100]
movsx rdx, byte ptr [rbp+0x117]
test rdx, rdx
jns seed_ready
mov rcx, qword ptr [rbp+0x100]
mov rdx, qword ptr [rbp+0x108]
seed_ready:
mov eax, 2166136261
test rdx, rdx
jz seed_done
seed_loop:
movzx r8d, byte ptr [rcx]
xor eax, r8d
imul eax, eax, 16777619
inc rcx
dec rdx
jnz seed_loop
seed_done:
mov r10d, eax
row:
mov rsi, rdi
mov ebx, r12d
pixel:
cmp byte ptr [rsi+3], 255
jne next_pixel
mov eax, dword ptr [rsi]
and eax, 0x00fefefe
cmp r15d, 6
jne canonical
bswap eax
shr eax, 8
canonical:
mov edx, eax
xor edx, r10d
mov r8d, edx
shr r8d, 16
xor edx, r8d
imul edx, edx, 0x7feb352d
mov r8d, edx
shr r8d, 15
xor edx, r8d
mov r8d, edx
and r8d, 1
mov r9d, edx
shl r9d, 7
and r9d, 0x100
or r8d, r9d
shl edx, 14
and edx, 0x10000
or r8d, edx
or eax, r8d
cmp r15d, 6
jne store_pixel
bswap eax
shr eax, 8
store_pixel:
or eax, 0xff000000
mov dword ptr [rsi], eax
next_pixel:
add rsi, 4
dec ebx
jnz pixel
add rdi, r14
dec r13d
jnz row
finish:
jmp 0xc397482
