//! AArch64 fixed-argument scalar ABI. x29/x30 form a frame record, including
//! in leaves. x9-x11 are volatile on all supported ABIs. x18 is platform-owned.
const std = @import("std");
const Buffer = @import("native_cpu64.zig").Buffer;
const Op = @import("native_ir.zig").Op;

pub const scratch: u5 = 9;
const Base = enum { fp, sp };

fn movWide(buf: *Buffer, reg: u5, value: u64) !void {
    for (0..4) |half| {
        const chunk: u16 = @truncate(value >> @as(u6, @intCast(half * 16)));
        if (half != 0 and chunk == 0) continue;
        const op: u32 = if (half == 0) 0xd2800000 else 0xf2800000; // movz or movk
        try buf.word(op | (@as(u32, @intCast(half)) << 21) | (@as(u32, chunk) << 5) | reg);
    }
}

pub fn enter(buf: *Buffer, size: u32) !void {
    try buf.word(0xa9bf7bfd); // stp x29,x30,[sp,#-16]!
    try buf.word(0x910003fd); // mov x29,sp
    const pages = size / 4096;
    if (pages != 0) {
        try movWide(buf, 10, pages);
        try buf.word(0xd14007ff); // sub sp,sp,#1,lsl #12
        try buf.word(0xf90003ff); // str xzr,[sp]
        try buf.word(0xf100054a); // subs x10,x10,#1
        try buf.word(0x54ffffa1); // b.ne .-12
    }
    if (size % 4096 != 0) {
        try buf.word(0xd10003ff | ((size % 4096) << 10));
        try buf.word(0xf90003ff);
    }
}

pub fn leave(buf: *Buffer) !void {
    try buf.word(0x910003bf); // mov sp,x29
    try buf.word(0xa8c17bfd); // ldp x29,x30,[sp],#16
    try buf.word(0xd65f03c0); // ret
}

fn memory(buf: *Buffer, is_load: bool, reg: u5, base: Base, offset: u32) !void {
    const rn: u32 = if (base == .sp) 31 else 29;
    const load_bit: u32 = if (is_load) 0x00400000 else 0;
    if (offset / 8 <= 0xfff) {
        try buf.word(0xf9000000 | load_bit | ((offset / 8) << 10) | (rn << 5) | reg);
    } else {
        try movWide(buf, 11, offset);
        try buf.word(0xf8206800 | load_bit | (11 << 16) | (rn << 5) | reg); // [base,x11]
    }
}

pub fn load(buf: *Buffer, reg: u5, base: Base, offset: u32) !void {
    try memory(buf, true, reg, base, offset);
}

pub fn store(buf: *Buffer, reg: u5, offset: u32) !void {
    try memory(buf, false, reg, .sp, offset);
}

pub fn imm(buf: *Buffer, value: u64) !void {
    try movWide(buf, 0, value);
}

pub fn binary(buf: *Buffer, op: Op) !void {
    const opcode: u32 = switch (op) {
        .add => 0x8b010000,
        .sub => 0xcb010000,
        .mul => 0x9b017c00,
        .bit_and => 0x8a010000,
        .bit_or => 0xaa010000,
        .bit_xor => 0xca010000,
        .eq, .ne, .lt, .le, .gt, .ge => {
            const condition: u32 = switch (op) {
                .eq => 0,
                .ne => 1,
                .lt => 0xb,
                .le => 0xd,
                .gt => 0xc,
                .ge => 0xa,
                else => unreachable,
            };
            try buf.word(0xeb01001f); // cmp x0,x1
            try buf.word(0x9a9f07e0 | ((condition ^ 1) << 12)); // cset x0,cc = csinc x0,xzr,xzr,!cc
            return;
        },
        else => unreachable,
    };
    try buf.word(opcode);
}

pub fn floating(buf: *Buffer, fp: @import("native_ir.zig").FloatOp) !void {
    // FMOV transports the slot bits without integer conversion.
    try buf.word(if (fp.single) 0x1e270000 else 0x9e670000); // s0,w0 or d0,x0
    if (fp.kind == .convert) {
        try buf.word(if (fp.single) 0x1e22c000 else 0x1e624000); // fcvt d0,s0 or s0,d0
    } else {
        try buf.word(if (fp.single) 0x1e270021 else 0x9e670021);
        const precision: u32 = if (fp.single) 0 else 0x00400000;
        const opcode: u32 = switch (fp.kind) {
            .add => 0x1e212800,
            .sub => 0x1e213800,
            .mul => 0x1e210800,
            .div => 0x1e211800,
            else => {
                try buf.word(0x1e212000 | precision); // fcmp s0,s1 or d0,d1
                try buf.word(0x9a9f07e0 | ((fp.armCondition() ^ 1) << 12)); // cset x0,cc
                return;
            },
        };
        try buf.word(opcode | precision);
    }
    try buf.word(if (fp.singleResult()) 0x1e260000 else 0x9e660000); // fmov w0,s0 or x0,d0
}

pub fn indirect(buf: *Buffer) !void {
    try buf.word(0xd63f0120); // blr x9
}

pub fn call(buf: *Buffer) !u32 {
    const offset = buf.pos();
    try buf.word(0x94000000); // BL imm26=0
    return offset;
}

pub fn jump(buf: *Buffer, conditional: bool) !u32 {
    // CBNZ skips the unconditional B, so both forms get the full imm26
    // range even when the targeted IR block is more than one MiB away.
    if (conditional) try buf.word(0xb5000040);
    const offset = buf.pos();
    try buf.word(0x14000000);
    return offset;
}

pub fn patch(bytes: []u8, offset: u32, target: u32) !void {
    const words = @divExact(@as(i64, target) - offset, 4);
    const displacement = std.math.cast(i26, words) orelse return error.BranchOutOfRange;
    const bits: u26 = @bitCast(displacement);
    std.mem.writeInt(u32, bytes[offset..][0..4], 0x14000000 | @as(u32, bits), .little);
}
