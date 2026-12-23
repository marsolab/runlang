//! AArch64 fixed-argument scalar ABI. Functions with a stack frame save
//! x29/x30. Volatile x9-x11 serve as scratch. x18 is platform-owned.
const std = @import("std");
const Buffer = @import("native_cpu64.zig").Buffer;
const Op = @import("native_ir.zig").Op;

pub const scratch: u5 = 9;
// Volatile registers outside the arithmetic, addressing and probe scratch set.
pub const leaf_registers = [_]u5{ 3, 4, 5, 6, 7, 8, 12, 13, 14, 15 };
const Base = enum { fp, sp };

// X3 holds the acquired value until the final instruction. Inputs can
// share registers with the result, but must survive exclusive retries.
pub fn atomic(buf: *Buffer, op: @import("native_ir.zig").Atomic, lse: bool, ptr: u5, value: u5, dst: u5, used: bool) !void {
    const rn = @as(u32, ptr) << 5;
    const rs = @as(u32, value) << 16;
    switch (op) {
        .load => try buf.word(0xc8dffc00 | rn | dst), // ldar
        .store => try buf.word(0xc89ffc00 | rn | value), // stlr
        .swap, .add => if (lse) {
            if (op == .swap) {
                // A real destination is required for acquire semantics.
                try buf.word(0xf8e08000 | rs | rn | dst); // swpal
            } else {
                try buf.word(0xf8e00003 | rs | rn); // ldaddal
                if (used) try buf.word(0x8b000060 | rs | dst); // add dst,x3,value
            }
        } else {
            try buf.word(0xc85ffc03 | rn); // ldaxr x3,[ptr]
            if (op == .add) try buf.word(0x8b000063 | rs); // add x3,x3,value
            try buf.word(0xc804fc00 | rn | (if (op == .add) @as(u5, 3) else value)); // stlxr
            try buf.word(if (op == .add) 0x35ffffa4 else 0x35ffffc4); // cbnz w4,retry
            if (used) try move(buf, dst, 3);
        },
        .cas => unreachable, // handled by compareSwap
    }
}

// X3 and W4 are reserved during atomic instructions. The successful store
// leaves the comparison flags intact, as do CBNZ, B and CLREX. A following
// conditional branch can consume EQ directly on both CPU paths.
pub fn compareSwap(buf: *Buffer, lse: bool, ptr: u5, expected: u5, replacement: u5, dst: u5, flags_only: bool) !void {
    const rn = @as(u32, ptr) << 5;
    const cmp = 0xeb00007f | (@as(u32, expected) << 16); // cmp x3,expected
    if (lse) {
        try move(buf, 3, expected);
        try buf.word(0xc8e3fc00 | rn | replacement); // casal x3,replacement,[ptr]
        try buf.word(cmp);
    } else {
        try buf.word(0xc85ffc03 | rn); // ldaxr x3,[ptr]
        try buf.word(cmp);
        try buf.word(0x54000081); // b.ne mismatch
        try buf.word(0xc804fc00 | rn | replacement); // stlxr w4,replacement,[ptr]
        try buf.word(0x35ffff84); // cbnz w4,retry
        try buf.word(0x14000002); // b done
        try buf.word(0xd5033f5f); // clrex
    }
    if (!flags_only) try buf.word(0x9a9f17e0 | @as(u32, dst)); // cset dst,eq
}

pub fn move(buf: *Buffer, dst: u5, src: u5) !void {
    try buf.word(0xaa0003e0 | (@as(u32, src) << 16) | dst); // orr dst,xzr,src
}

// Logical immediates encode a rotated run of ones in a repeated 2..64 bit
// element. There must be exactly one 0-to-1 transition per element.
fn logicalImmediate(value: u64) ?u32 {
    if (value == 0 or value == ~@as(u64, 0)) return null;
    var width: u32 = 64;
    while (width > 2 and std.math.rotr(u64, value, width / 2) == value) width /= 2;
    const starts = value & ~std.math.rotl(u64, value, 1);
    const repeats = 64 / width;
    if (@popCount(starts) != repeats) return null;
    const ones = @as(u32, @popCount(value)) / repeats;
    const rotation = (width - @ctz(starts)) & (width - 1);
    const size = ((0 -% (2 * width)) | (ones - 1)) & 63;
    const n: u32 = @intFromBool(width == 64);
    return (n << 22) | (rotation << 16) | (size << 10);
}

pub fn movWide(buf: *Buffer, reg: u5, value: u64) !void {
    var zero: u3 = 0;
    var ones: u3 = 0;
    for (0..4) |half| {
        const chunk: u16 = @truncate(value >> @as(u6, @intCast(half * 16)));
        zero += @intFromBool(chunk == 0);
        ones += @intFromBool(chunk == 0xffff);
    }
    if (@max(ones, zero) < 3) {
        if (logicalImmediate(value)) |mask| return buf.word(0xb20003e0 | mask | reg); // orr xd,xzr,#mask
    }
    // Pick the cheaper initial fill. MOVN is particularly useful for -1.
    const invert = ones > zero;
    var first = true;
    for (0..4) |half| {
        const chunk: u16 = @truncate(value >> @as(u6, @intCast(half * 16)));
        if (chunk == @as(u16, if (invert) 0xffff else 0) and !(first and half == 3)) continue;
        const op: u32 = if (!first) 0xf2800000 else if (invert) 0x92800000 else 0xd2800000;
        const part = if (first and invert) ~chunk else chunk;
        try buf.word(op | (@as(u32, @intCast(half)) << 21) | (@as(u32, part) << 5) | reg);
        first = false;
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

fn vectorIsZero(buf: *Buffer, dst: u5, flags_only: bool) !void {
    try buf.word(0x6e30a800); // umaxv b0,v0.16b
    try buf.word(0x0e013c00 | @as(u32, dst)); // umov wd,v0.b[0]
    try buf.word(0x7100001f | (@as(u32, dst) << 5)); // cmp wd,#0
    if (!flags_only) try buf.word(0x1a9f17e0 | @as(u32, dst)); // cset wd,eq
}

pub fn condition(op: Op) ?u32 {
    return switch (op) {
        .eq => 0,
        .ne => 1,
        .ult => 3,
        .uge => 2,
        .lt => 0xb,
        .le => 0xd,
        .gt => 0xc,
        .ge => 0xa,
        else => null,
    };
}

pub fn loadSize(op: Op) ?u2 {
    return switch (op) {
        .load_byte => 0,
        .load16 => 1,
        .load32 => 2,
        .load_word => 3,
        else => null,
    };
}

pub fn indexedLoad(buf: *Buffer, size: u2, dst: u5, base: u5, index: u5) !void {
    // ldr Rt, [Xn, Xm, lsl #size]
    try buf.word(0x38607800 | (@as(u32, size) << 30) | (@as(u32, index) << 16) | (@as(u32, base) << 5) | dst);
}

// The size occupies bits 31..30 on both the scaled and unscaled forms.
// Folded displacements are in [-256,255], including unaligned byte offsets.
pub fn scalarAccess(buf: *Buffer, op: Op, dst: u5, left: u5, right: u5, used: bool, delta: i64) !void {
    const size: u2 = switch (op) {
        .load_byte, .store_byte => 0,
        .load16, .store16 => 1,
        .load32, .store32 => 2,
        .load_word, .store_word => 3,
        else => unreachable,
    };
    const load_op = op.unary();
    const width = @as(i64, 1) << size;
    const offset: u32 = if (delta >= 0 and delta & (width - 1) == 0)
        0x39000000 | (@as(u32, @intCast(delta >> size)) << 10)
    else
        0x38000000 | (@as(u32, @as(u9, @bitCast(@as(i9, @intCast(delta))))) << 12);
    const access = (@as(u32, size) << 30) | offset | (@as(u32, @intFromBool(load_op)) << 22);
    try buf.word(access | (@as(u32, left) << 5) | (if (load_op) dst else right));
    if (!load_op and used) try buf.word(0xd2800000 | @as(u32, dst));
}

pub fn binary(buf: *Buffer, op: Op) !void {
    return registerOp(buf, op, 0, 0, 1, 2, true, 0, false);
}

// Operands are read before the destination is overwritten. The quotient
// scratch register must be distinct from both inputs of a remainder.
pub fn registerOp(buf: *Buffer, op: Op, dst: u5, left: u5, right: u5, quotient: u5, used: bool, delta: i64, flags_only: bool) !void {
    const rn = @as(u32, left) << 5;
    const rm = @as(u32, right) << 16;
    const opcode: u32 = switch (op) {
        .add => 0x8b000000,
        .sub => 0xcb000000,
        .word_shl => 0x9ac02000,
        .word_shr => 0x9ac02400,
        .clz => return buf.word(0xdac01000 | rn | dst),
        .ctz => {
            try buf.word(0xdac00000 | rn | dst); // rbit
            return buf.word(0xdac01000 | (@as(u32, dst) << 5) | dst);
        },
        .load_byte, .load16, .load32, .load_word, .store_byte, .store16, .store32, .store_word => return scalarAccess(buf, op, dst, left, right, used, delta),
        .can_zero_block => {
            const rd = @as(u32, dst) << 5;
            try buf.word(0xf240141f | rn); // tst left,#63
            try buf.word(0xd53b00e0 | @as(u32, dst)); // mrs dst,DCZID_EL0
            try buf.word(0x92401000 | rd | dst); // and dst,dst,#31
            try buf.word(0xfa440800 | rd); // ccmp dst,#4,#0,eq
            return buf.word(0x9a9f17e0 | @as(u32, dst)); // cset dst,eq
        },
        .zero_block => {
            try buf.word(0xd50b7420 | @as(u32, left)); // dc zva,left
            if (used) try buf.word(0xd2800000 | @as(u32, dst));
            return;
        },
        .equal16 => {
            try buf.word(0x3dc00000 | (@as(u32, right) << 5)); // ldr q0,[right]
            try buf.word(0x3dc00004 | rn); // ldr q4,[left]
            try buf.word(0x6e241c00); // eor v0.16b,v0.16b,v4.16b
            return vectorIsZero(buf, dst, flags_only);
        },
        .move_block32, .move_block, .stream_block, .equal_block, .first_different_word => {
            // Snapshot both halves before a possibly overlapping store.
            const pair: u32 = if (op == .stream_block) 0xac000000 else 0xad000000;
            const src = @as(u32, right) << 5;
            try buf.word(pair | 0x400400 | src); // ldp/ldnp q0,q1,[src]
            if (op.blockBytes() == 64) try buf.word(pair | 0x410c02 | src); // ldp/ldnp q2,q3,[src,#32]
            if (op != .equal_block and op != .first_different_word) {
                try buf.word(pair | 0x000400 | rn);
                if (op.blockBytes() == 64) try buf.word(pair | 0x010c02 | rn);
                if (used) try buf.word(0xd2800000 | @as(u32, dst));
                return;
            }
            try buf.word(0xad401404 | rn); // ldp q4,q5,[left]
            try buf.word(0xad411c06 | rn); // ldp q6,q7,[left,#32]
            for (0..4) |n| {
                const i: u32 = @intCast(n);
                try buf.word(0x6e241c00 | (i << 16) | (i << 5) | i);
            }
            if (op == .first_different_word) {
                // Three levels reduce each group of eight XOR bytes.
                // RBIT and CLZ return 64 for an all-zero summary.
                try buf.word(0x6e21a400); // umaxp v0.16b,v0.16b,v1.16b
                try buf.word(0x6e23a442); // umaxp v2.16b,v2.16b,v3.16b
                try buf.word(0x6e22a400); // umaxp v0.16b,v0.16b,v2.16b
                try buf.word(0x6e20a400); // umaxp v0.16b,v0.16b,v0.16b
                try buf.word(0x9e660000 | @as(u32, dst)); // fmov dst,d0
                const self = (@as(u32, dst) << 5) | dst;
                try buf.word(0xdac00000 | self); // rbit
                try buf.word(0xdac01000 | self); // clz
                return buf.word(0x927d0c00 | self); // and dst,dst,#120
            }
            try buf.word(0x4ea11c00); // orr v0.16b,v0.16b,v1.16b
            try buf.word(0x4ea31c42); // orr v2.16b,v2.16b,v3.16b
            try buf.word(0x4ea21c00); // orr v0.16b,v0.16b,v2.16b
            return vectorIsZero(buf, dst, flags_only);
        },
        .fill_block16, .fill_block32, .fill_block, .stream_fill_block => {
            try buf.word(0x4e010c00 | (@as(u32, right) << 5)); // dup v0.16b,wm
            if (op == .fill_block16) {
                try buf.word(0x3d800000 | rn); // str q0,[xn]
            } else {
                const pair: u32 = if (op == .stream_fill_block) 0xac000000 else 0xad000000;
                try buf.word(pair | rn); // stnp or stp q0,q0,[xn]
                if (op.blockBytes() == 64) try buf.word(pair | 0x10000 | rn);
            }
            if (used) try buf.word(0xd2800000 | @as(u32, dst));
            return;
        },
        .idiv, .irem, .udiv, .urem => {
            // AArch64 division by zero produces zero. Trap instead.
            try buf.word(0xb5000040 | @as(u32, right)); // cbnz divisor,+8
            try buf.word(0xd4200000);
            const div: u32 = if (op == .idiv or op == .irem) 0x9ac00c00 else 0x9ac00800;
            if (op == .idiv or op == .udiv) return buf.word(div | rm | rn | dst);
            try buf.word(div | rm | rn | quotient);
            return buf.word(0x9b008000 | rm | (@as(u32, left) << 10) | (@as(u32, quotient) << 5) | dst);
        },
        .mul => 0x9b007c00,
        .mul_high => 0x9bc07c00, // umulh
        .bit_and => 0x8a000000,
        .bit_or => 0xaa000000,
        .bit_xor => 0xca000000,
        .eq, .ne, .ult, .uge, .lt, .le, .gt, .ge => {
            try buf.word(0xeb00001f | rm | rn);
            if (!flags_only) try buf.word(0x9a9f07e0 | ((condition(op).? ^ 1) << 12) | dst);
            return;
        },
        else => unreachable,
    };
    try buf.word(opcode | rm | rn | dst);
}

const leaf = @import("native_leaf.zig");

// The leaf allocator uses x0..x14. x15 is available for dead results and
// division, x16 and x17 materialize constants. No value lives across a call.
fn operand(buf: *Buffer, value: leaf.Slot, temp: u5) !u5 {
    if (value.reg) |reg| return reg;
    try movWide(buf, temp, value.literal.?);
    return temp;
}

fn addImmediate(value: u64) ?u32 {
    if (value < 4096) return @as(u32, @intCast(value)) << 10;
    if (value < 1 << 24 and value & 4095 == 0)
        return (1 << 22) | (@as(u32, @intCast(value >> 12)) << 10);
    return null;
}

pub fn immediate(buf: *Buffer, op: Op, dst: u5, left: u5, value: u64, fused: bool) !bool {
    const rn = @as(u32, left) << 5;
    if (op == .add or op == .sub) {
        const negative = value >> 63 != 0;
        const bits = addImmediate(if (negative) 0 -% value else value) orelse return false;
        const code: u32 = if ((op == .add) != negative) 0x91000000 else 0xd1000000;
        try buf.word(code | bits | rn | dst);
        return true;
    }
    if (condition(op)) |cc| {
        const bits = addImmediate(value) orelse return false;
        try buf.word(0xf100001f | bits | rn);
        if (!fused) try buf.word(0x9a9f07e0 | ((cc ^ 1) << 12) | dst);
        return true;
    }
    // Never turn division by zero into a mask or shift. Signed division
    // truncates towards zero, so it cannot use a plain shift either.
    if ((op == .urem or op == .udiv or op == .mul) and (value == 0 or !std.math.isPowerOfTwo(value))) return false;
    switch (op) {
        .word_shl, .word_shr, .mul, .udiv => {
            const k: u32 = if (op == .mul or op == .udiv) @ctz(value) else @intCast(value & 63);
            const lsl = op == .mul or op == .word_shl;
            const r = if (lsl) (64 - k) & 63 else k;
            const s = if (lsl) 63 - k else 63;
            try buf.word(0xd3400000 | (r << 16) | (s << 10) | rn | dst); // ubfm
        },
        .bit_and, .bit_or, .bit_xor, .urem => {
            const mask = if (op == .urem) value - 1 else value;
            const encoding = logicalImmediate(mask) orelse return false;
            const opcode: u32 = if (op == .bit_or) 0xb2000000 else if (op == .bit_xor) 0xd2000000 else 0x92000000;
            try buf.word(opcode | encoding | rn | dst);
        },
        else => return false,
    }
    return true;
}

// Pair consecutive ordinary word accesses after register allocation.
// The scaled immediate covers all aligned offsets from foldAddresses.
// The first load must leave the second address unchanged, and LDP
// requires distinct destinations. A live store result still needs zero.
fn scalarPair(buf: *Buffer, plan: leaf.Plan, pc: usize) !?usize {
    const first = plan.body[pc];
    const reading = first.op == .load_word;
    if ((!reading and first.op != .store_word) or first.value & 7 != 0) return null;
    const pos = plan.adjacent(pc) orelse return null;
    const second = plan.body[pos];
    if (plan.vector(second) != null) return null;
    const base = plan.values[first.a].reg orelse return null;
    const x = plan.values[if (reading) first.dst else first.b].reg orelse return null;
    const y = plan.values[if (reading) second.dst else second.b].reg orelse return null;
    if (reading) {
        if (x == base or x == y) return null;
    } else if (plan.values[first.dst].reads != 0 or plan.values[second.dst].reads != 0) return null;
    const code: u32 = if (reading) 0xa9400000 else 0xa9000000;
    const offset: u7 = @bitCast(@as(i7, @intCast(first.value >> 3)));
    try buf.word(code | (@as(u32, offset) << 15) | (@as(u32, y) << 10) | (@as(u32, base) << 5) | x);
    return pos;
}

const LocalBranch = struct { offset: u32, target: u32, opcode: u32 };

/// A register-only leaf does not adjust SP or LR. Direct conditional
/// branches reach any point in the bounded kernel, including loop headers.
pub fn emitLeaf(buf: *Buffer, a: std.mem.Allocator, plan: leaf.Plan) !void {
    const labels = try a.alloc(u32, plan.body.len + 1);
    var branches: std.ArrayList(LocalBranch) = .empty;
    var fused: ?u32 = null;
    var skip_to: usize = 0;
    for (plan.body, 0..) |i, pc| {
        labels[pc] = buf.pos();
        if (pc < skip_to) continue;
        const v = switch (i.op) {
            .jump, .jump_zero, .ret => plan.values[0],
            else => plan.values[i.dst],
        };
        if (plan.vector(i)) |vec| {
            const base = try operand(buf, plan.values[i.a], 16);
            const code: u32 = if (i.op == .load_word) 0x3cc00000 else 0x3c800000; // ldur/stur q
            const delta: u9 = @bitCast(@as(i9, @intCast(i.value)));
            try buf.word(code | (@as(u32, delta) << 12) | (@as(u32, base) << 5) | vec);
            continue;
        }
        if (try scalarPair(buf, plan, pc)) |last| {
            skip_to = last + 1;
            continue;
        }
        const dst = v.reg orelse 15;
        switch (i.op) {
            .jump, .jump_zero => {
                var opcode: u32 = 0x14000000;
                if (i.op == .jump_zero) {
                    if (fused) |cc| {
                        opcode = 0x54000000 | (cc ^ 1);
                        fused = null;
                    } else {
                        const reg = try operand(buf, plan.values[i.a], 16);
                        opcode = 0xb4000000 | @as(u32, reg);
                    }
                }
                if (i.target == pc + 1) continue;
                // A leaf with its result already in x0 needs no epilogue.
                if (i.op == .jump and i.target < plan.body.len) {
                    const dest = plan.body[i.target];
                    if (dest.op == .ret and (!dest.has_value or plan.values[dest.a].reg == 0)) {
                        try buf.word(0xd65f03c0);
                        continue;
                    }
                }
                try branches.append(a, .{ .offset = buf.pos(), .target = i.target, .opcode = opcode });
                try buf.word(0);
            },
            .imm => if (v.literal == null and v.reads != 0) try movWide(buf, dst, @bitCast(i.value)),
            .ret, .copy => {
                if (i.op == .copy or i.has_value) {
                    const dest = if (i.op == .copy) dst else 0;
                    const src = try operand(buf, plan.values[i.a], dest);
                    if (dest != src) try move(buf, dest, src);
                }
                if (i.op == .ret) try buf.word(0xd65f03c0);
            },
            else => {
                const left = try operand(buf, plan.values[i.a], 16);
                var right: u5 = 0;
                if (!i.op.unary()) {
                    const vector = i.op == .equal_block or i.op == .equal16;
                    const cc: ?u32 = if (vector) 0 else condition(i.op);
                    if (cc != null) {
                        if (plan.flagUse(pc)) |use| {
                            fused = cc.? ^ @as(u32, @intFromBool(use.invert));
                            skip_to = use.branch;
                        }
                    }
                    const b = plan.values[i.b];
                    if (b.literal) |literal| {
                        if (try immediate(buf, i.op, dst, left, literal, fused != null)) continue;
                    }
                    right = try operand(buf, b, 17);
                    if (fused != null and !vector) {
                        try buf.word(0xeb00001f | (@as(u32, right) << 16) | (@as(u32, left) << 5));
                        continue;
                    }
                }
                try registerOp(buf, i.op, dst, left, right, 15, v.reads != 0, i.value, fused != null);
            },
        }
    }
    labels[plan.body.len] = buf.pos();
    for (branches.items) |br| {
        const dest = labels[br.target];
        if (br.opcode == 0x14000000) {
            try patch(buf.data.items, br.offset, dest);
        } else {
            const words = @divExact(@as(i64, dest) - br.offset, 4);
            const delta = std.math.cast(i19, words) orelse return error.BranchOutOfRange;
            const bits: u19 = @bitCast(delta);
            std.mem.writeInt(u32, buf.data.items[br.offset..][0..4], br.opcode | (@as(u32, bits) << 5), .little);
        }
    }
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

// B.cond and CBZ both use a signed 19-bit word displacement. Re-emit
// the function with long branch pairs if any destination is out of reach.
pub fn patchShort(bytes: []u8, offset: u32, target: u32) !void {
    const words = @divExact(@as(i64, target) - offset, 4);
    const displacement = std.math.cast(i19, words) orelse return error.ShortBranchOutOfRange;
    const bits: u19 = @bitCast(displacement);
    const field = bytes[offset..][0..4];
    std.mem.writeInt(u32, field, std.mem.readInt(u32, field, .little) | (@as(u32, bits) << 5), .little);
}

pub fn patch(bytes: []u8, offset: u32, target: u32) !void {
    const words = @divExact(@as(i64, target) - offset, 4);
    const displacement = std.math.cast(i26, words) orelse return error.BranchOutOfRange;
    const bits: u26 = @bitCast(displacement);
    std.mem.writeInt(u32, bytes[offset..][0..4], 0x14000000 | @as(u32, bits), .little);
}

test "logical immediates cover every rotated repeating mask and reject disjoint runs" {
    var count: usize = 0;
    for (1..7) |log| {
        const width = @as(u32, 1) << @intCast(log);
        for (1..width) |ones| {
            var pattern = (@as(u64, 1) << @intCast(ones)) - 1;
            var step = width;
            while (step < 64) : (step *= 2) pattern |= pattern << @intCast(step);
            for (0..width) |rotation| {
                const value = std.math.rotr(u64, pattern, rotation);
                const bits = logicalImmediate(value) orelse return error.MissingMask;
                const n = (bits >> 22) & 1;
                const r = (bits >> 16) & 63;
                const s = (bits >> 10) & 63;
                const len = 31 - @clz((n << 6) | (~s & 63));
                try std.testing.expectEqual(log, len);
                try std.testing.expectEqual(rotation, r);
                try std.testing.expectEqual(ones, (s & (width - 1)) + 1);
                count += 1;
            }
        }
    }
    try std.testing.expectEqual(5334, count);
    for ([_]u64{ 0, ~@as(u64, 0), 5, 0x10000000001, 0x0707070707070706 }) |bad|
        try std.testing.expect(logicalImmediate(bad) == null);
}

test "literal zero divisors retain the trapping register path" {
    var buf = Buffer{ .allocator = std.testing.allocator };
    defer buf.data.deinit(std.testing.allocator);
    for ([_]Op{ .urem, .udiv, .irem, .idiv, .mul }) |op|
        try std.testing.expect(!try immediate(&buf, op, 0, 1, 0, false));
    try std.testing.expectEqual(0, buf.data.items.len);
}
