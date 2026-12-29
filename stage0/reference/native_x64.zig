//! x86-64 scalar machine instructions (Intel register numbering).
const std = @import("std");
const Buffer = @import("native_cpu64.zig").Buffer;
const Op = @import("native_ir.zig").Op;

pub const scratch: u5 = 0; // rax, outside both argument register sequences
// Leave rax, rcx and rdx for arithmetic. rsi and rdi are callee-saved on Win64.
pub const leaf_registers = [_]u5{ 8, 9, 10, 11, 6, 7 };
const Base = enum { fp, sp };

// RCX points to an aligned word. RAX is the operand (and result), RDX
// holds the replacement for CAS. XCHG is implicitly locked on memory.
pub fn atomic(buf: *Buffer, op: @import("native_ir.zig").Atomic, _: bool) !void {
    switch (op) {
        .load => try buf.emit(&.{ 0x48, 0x8b, 0x01 }), // mov rax,[rcx]
        .store, .swap => try buf.emit(&.{ 0x48, 0x87, 0x01 }), // xchg [rcx],rax
        .add => {
            try move(buf, 2, 0);
            try buf.emit(&.{ 0xf0, 0x48, 0x0f, 0xc1, 0x01 }); // lock xadd [rcx],rax
            try buf.emit(&.{ 0x48, 0x01, 0xd0 }); // add rax,rdx (new value)
        },
        .cas => {
            try buf.emit(&.{ 0xf0, 0x48, 0x0f, 0xb1, 0x11 }); // lock cmpxchg [rcx],rdx
            try buf.emit(&.{ 0x0f, 0x94, 0xc0, 0x0f, 0xb6, 0xc0 }); // sete al; movzx eax,al
        },
    }
}

pub fn move(buf: *Buffer, dst: u5, src: u5) !void {
    const rex: u8 = 0x48 | (@as(u8, src >> 3) << 2) | (dst >> 3);
    try buf.emit(&.{ rex, 0x89, 0xc0 | (@as(u8, src & 7) << 3) | (dst & 7) });
}

pub fn enter(buf: *Buffer, size: u32) !void {
    try buf.emit(&.{ 0x55, 0x48, 0x89, 0xe5 }); // push rbp; mov rbp,rsp
    // Touch each crossed page, including the final partial step, before any
    // call or store can reach below it. r11 is volatile on both ABIs.
    const pages = size / 4096;
    if (pages != 0) {
        try buf.emit(&.{ 0x41, 0xbb }); // mov r11d,pages
        try buf.word(pages);
        const loop = buf.pos();
        try subProbe(buf, 4096);
        try buf.emit(&.{ 0x49, 0xff, 0xcb, 0x75 }); // dec r11; jne loop
        const delta: i8 = @intCast(@as(i64, loop) - buf.pos() - 1);
        try buf.emit(&.{@bitCast(delta)});
    }
    if (size % 4096 != 0) try subProbe(buf, size % 4096);
}

fn subProbe(buf: *Buffer, amount: u32) !void {
    try buf.emit(&.{ 0x48, 0x81, 0xec });
    try buf.word(amount);
    try buf.emit(&.{ 0xc6, 0x04, 0x24, 0 }); // mov byte ptr [rsp],0
}

pub fn leave(buf: *Buffer) !void {
    // LEA from the frame register is also a recognizable Win64 epilogue.
    try buf.emit(&.{ 0x48, 0x8d, 0x65, 0x00, 0x5d, 0xc3 }); // lea rsp,[rbp]; pop rbp; ret
}

fn memory(buf: *Buffer, opcode: u8, reg: u5, base: Base, offset: u32) !void {
    const rex: u8 = if (reg >= 8) 0x4c else 0x48;
    const rm: u8 = if (base == .sp) 4 else 5;
    const short = offset <= 127;
    const mode: u8 = if (short) 0x40 else 0x80;
    try buf.emit(&.{ rex, opcode, mode | (@as(u8, reg & 7) << 3) | rm });
    if (base == .sp) try buf.emit(&.{0x24}); // SIB: [rsp+disp]
    if (short) try buf.emit(&.{@intCast(offset)}) else try buf.word(offset);
}

pub fn load(buf: *Buffer, reg: u5, base: Base, offset: u32) !void {
    try memory(buf, 0x8b, reg, base, offset);
}

pub fn store(buf: *Buffer, reg: u5, offset: u32) !void {
    try memory(buf, 0x89, reg, .sp, offset);
}

pub fn imm(buf: *Buffer, value: u64) !void {
    try buf.emit(&.{ 0x48, 0xb8 });
    try buf.emit(&std.mem.toBytes(std.mem.nativeToLittle(u64, value)));
}

pub fn binary(buf: *Buffer, op: Op) !void {
    switch (op) {
        .can_zero_block => try buf.emit(&.{ 0x31, 0xc0 }), // xor eax,eax
        .zero_block => try buf.emit(&.{ 0x0f, 0x0b }), // ud2
        .move_block32, .move_block, .stream_block, .fill_block16, .fill_block32, .fill_block, .stream_fill_block, .equal_block, .equal16, .first_different_word => try @import("native_x86_block.zig").emit(buf, op),
        .word_shl => try buf.emit(&.{ 0x48, 0xd3, 0xe0 }), // shl rax,cl
        .word_shr => try buf.emit(&.{ 0x48, 0xd3, 0xe8 }), // shr rax,cl
        .clz => {
            // BSR returns the highest set bit. Use 127 for zero so
            // XOR with 63 produces 64 without requiring LZCNT.
            try buf.emit(&.{ 0xb9, 0x7f, 0, 0, 0 });
            try buf.emit(&.{ 0x48, 0x0f, 0xbd, 0xc0 }); // bsr rax,rax
            try buf.emit(&.{ 0x0f, 0x44, 0xc1, 0x83, 0xf0, 0x3f }); // cmovz eax,ecx; xor eax,63
        },
        .ctz => {
            // BSF is available without BMI1. Its destination is unspecified
            // for zero, so select the word width on that path.
            try buf.emit(&.{ 0xb9, 0x40, 0, 0, 0 }); // mov ecx,64
            try buf.emit(&.{ 0x48, 0x0f, 0xbc, 0xc0 }); // bsf rax,rax
            try buf.emit(&.{ 0x48, 0x0f, 0x44, 0xc1 }); // cmovz rax,rcx
        },
        .load16 => try buf.emit(&.{ 0x0f, 0xb7, 0x00 }), // movzx eax,word ptr [rax]
        .store16 => try buf.emit(&.{ 0x66, 0x89, 0x08, 0x31, 0xc0 }), // mov [rax],cx; xor eax,eax
        .load32 => try buf.emit(&.{ 0x8b, 0x00 }), // mov eax,[rax]
        .store32 => try buf.emit(&.{ 0x89, 0x08, 0x31, 0xc0 }), // mov [rax],ecx; xor eax,eax
        .load_word => try buf.emit(&.{ 0x48, 0x8b, 0x00 }), // mov rax,[rax]
        .store_word => try buf.emit(&.{ 0x48, 0x89, 0x08, 0x31, 0xc0 }), // mov [rax],rcx; xor eax,eax
        .load_byte => try buf.emit(&.{ 0x0f, 0xb6, 0x00 }), // movzx eax,byte [rax]
        .store_byte => try buf.emit(&.{ 0x88, 0x08, 0x31, 0xc0 }), // mov [rax],cl; xor eax,eax
        .idiv, .irem, .udiv, .urem => {
            if (op == .idiv or op == .irem) {
                // Negation wraps INT64_MIN, whereas idiv by -1 would fault.
                try buf.emit(&.{ 0x48, 0x83, 0xf9, 0xff, 0x75, 0x07 }); // cmp rcx,-1; jne divide
                try buf.emit(&.{ 0x48, 0xf7, 0xd8, 0x31, 0xd2, 0xeb, 0x05 }); // neg rax; xor edx,edx; jmp done
                try buf.emit(&.{ 0x48, 0x99, 0x48, 0xf7, 0xf9 }); // cqo; idiv rcx
            } else {
                try buf.emit(&.{ 0x31, 0xd2, 0x48, 0xf7, 0xf1 }); // xor edx,edx; div rcx
            }
            if (op == .irem or op == .urem) try buf.emit(&.{ 0x48, 0x89, 0xd0 }); // mov rax,rdx
        },
        .mul => try buf.emit(&.{ 0x48, 0x0f, 0xaf, 0xc1 }), // imul rax,rcx
        .mul_high => try buf.emit(&.{ 0x48, 0xf7, 0xe1, 0x48, 0x89, 0xd0 }), // mul rcx; mov rax,rdx
        .add, .sub, .bit_and, .bit_or, .bit_xor => {
            const opcode: u8 = switch (op) {
                .add => 0x01,
                .sub => 0x29,
                .bit_and => 0x21,
                .bit_or => 0x09,
                .bit_xor => 0x31,
                else => unreachable,
            };
            try buf.emit(&.{ 0x48, opcode, 0xc8 }); // op rax,rcx
        },
        .eq, .ne, .ult, .uge, .lt, .le, .gt, .ge => {
            const cc: u8 = switch (op) {
                .eq => 4,
                .ne => 5,
                .ult => 2,
                .uge => 3,
                .lt => 0xc,
                .le => 0xe,
                .gt => 0xf,
                .ge => 0xd,
                else => unreachable,
            };
            try buf.emit(&.{ 0x48, 0x39, 0xc8, 0x0f, 0x90 | cc, 0xc0, 0x0f, 0xb6, 0xc0 }); // cmp; setcc al; movzx eax,al
        },
        else => unreachable,
    }
}

pub fn floating(buf: *Buffer, fp: @import("native_ir.zig").FloatOp) !void {
    try buf.emit(&.{ 0x66, 0x48, 0x0f, 0x6e, 0xc0 }); // movq xmm0,rax
    if (fp.kind != .convert) try buf.emit(&.{ 0x66, 0x48, 0x0f, 0x6e, 0xc9 }); // movq xmm1,rcx
    if (try @import("native_sse.zig").scalar(buf, fp) == .xmm0) {
        try buf.emit(&.{ 0x66, 0x48, 0x0f, 0x7e, 0xc0 }); // movq rax,xmm0
    }
}

pub fn indirect(buf: *Buffer) !void {
    try buf.emit(&.{ 0xff, 0xd0 }); // call rax
}

pub fn call(buf: *Buffer) !u32 {
    try buf.emit(&.{0xe8});
    const offset = buf.pos();
    try buf.word(0);
    return offset;
}

pub fn jump(buf: *Buffer, conditional: bool) !u32 {
    if (conditional) try buf.emit(&.{ 0x48, 0x85, 0xc0, 0x0f, 0x84 }) else try buf.emit(&.{0xe9});
    const offset = buf.pos();
    try buf.word(0);
    return offset;
}

pub fn patch(bytes: []u8, offset: u32, target: u32) !void {
    const delta = std.math.cast(i32, @as(i64, target) - offset - 4) orelse return error.BranchOutOfRange;
    std.mem.writeInt(i32, bytes[offset..][0..4], delta, .little);
}
