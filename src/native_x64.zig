//! x86-64 scalar machine instructions (Intel register numbering).
const std = @import("std");
const Buffer = @import("native_cpu64.zig").Buffer;
const Op = @import("native_ir.zig").Op;

pub const scratch: u5 = 0; // rax, outside both argument register sequences
const Base = enum { fp, sp };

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
        .mul => try buf.emit(&.{ 0x48, 0x0f, 0xaf, 0xc1 }), // imul rax,rcx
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
        .eq, .ne, .lt, .le, .gt, .ge => {
            const cc: u8 = switch (op) {
                .eq => 4,
                .ne => 5,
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
