//! A call-free function needs no outgoing area or spill slots. Save exactly
//! the nonvolatile registers it uses. RAX and RCX are scratch throughout.
const std = @import("std");
const Buffer = @import("native_cpu64.zig").Buffer;
const ir = @import("native_ir.zig");
const leaf = @import("native_leaf.zig");
const x64 = @import("native_x64.zig");
const Op = ir.Op;
const Slot = leaf.Slot;
const Branch = struct { offset: u32, target: u32 };

fn rex(wide: bool, reg: u5, rm: u5) u8 {
    return 0x40 | (@as(u8, @intFromBool(wide)) << 3) | (@as(u8, reg >> 3) << 2) | (rm >> 3);
}

fn modrm(reg: u5, rm: u5) u8 {
    return (@as(u8, reg & 7) << 3) | (rm & 7);
}

fn literal(buf: *Buffer, dst: u5, value: u64) !void {
    if (value == 0) {
        try buf.emit(&.{ rex(false, dst, dst), 0x31, 0xc0 | modrm(dst, dst) });
    } else if (value <= 0xffffffff) {
        if (dst >= 8) try buf.emit(&.{0x41});
        try buf.emit(&.{0xb8 | @as(u8, dst & 7)});
        try buf.word(@intCast(value));
    } else if (std.math.cast(i32, @as(i64, @bitCast(value))) != null) {
        try buf.emit(&.{ rex(true, 0, dst), 0xc7, 0xc0 | modrm(0, dst) });
        try buf.word(@truncate(value));
    } else {
        try buf.emit(&.{ rex(true, 0, dst), 0xb8 | @as(u8, dst & 7) });
        try buf.emit(&std.mem.toBytes(std.mem.nativeToLittle(u64, value)));
    }
}

fn materialize(buf: *Buffer, dst: u5, value: Slot) !void {
    if (value.reg) |src| {
        if (dst != src) try x64.move(buf, dst, src);
    } else try literal(buf, dst, value.literal.?);
}

fn operand(buf: *Buffer, tmp: u5, value: Slot) !u5 {
    if (value.reg) |reg| return reg;
    try literal(buf, tmp, value.literal.?);
    return tmp;
}

fn displacement(buf: *Buffer, reg: u5, base: u5, delta: i64) !void {
    const low = base & 7;
    const mode: u8 = if (delta == 0 and low != 5) 0 else if (std.math.cast(i8, delta) != null) 0x40 else 0x80;
    try buf.emit(&.{mode | modrm(reg, base)});
    if (low == 4) try buf.emit(&.{0x24}); // r12 needs a SIB even without an index
    if (mode == 0x40) try buf.emit(&.{@bitCast(@as(i8, @intCast(delta)))});
    if (mode == 0x80) try buf.word(@bitCast(@as(i32, @intCast(delta))));
}

fn access(buf: *Buffer, i: ir.Inst, dst: u5, v: Slot, values: []const Slot) !void {
    const load = i.op.unary();
    const base = try operand(buf, 0, values[i.a]);
    const reg = if (load) dst else try operand(buf, 1, values[i.b]);
    if (i.op == .store16) try buf.emit(&.{0x66});
    // Keep the REX prefix for byte stores through SIL, DIL and BPL too.
    try buf.emit(&.{rex(i.op == .load_word or i.op == .store_word, reg, base)});
    switch (i.op) {
        .load_byte => try buf.emit(&.{ 0x0f, 0xb6 }),
        .load16 => try buf.emit(&.{ 0x0f, 0xb7 }),
        .load32, .load_word => try buf.emit(&.{0x8b}),
        .store_byte => try buf.emit(&.{0x88}),
        .store16, .store32, .store_word => try buf.emit(&.{0x89}),
        else => unreachable,
    }
    try displacement(buf, reg, base, i.value);
    if (!load and v.reads != 0) try literal(buf, dst, 0);
}

fn condition(op: Op) ?u8 {
    return switch (op) {
        .eq => 4,
        .ne => 5,
        .ult => 2,
        .uge => 3,
        .lt => 0xc,
        .le => 0xe,
        .gt => 0xf,
        .ge => 0xd,
        else => null,
    };
}

// ADD, OR, AND, SUB, XOR and CMP use the same /n field and register
// instruction ordering. All immediate operands are sign-extended to 64 bits.
fn alu(buf: *Buffer, n: u5, left: u5, right: Slot) !void {
    if (right.literal) |bits| {
        const signed: i64 = @bitCast(bits);
        if (std.math.cast(i8, signed)) |byte| {
            try buf.emit(&.{ rex(true, 0, left), 0x83, 0xc0 | modrm(n, left), @bitCast(byte) });
            return;
        }
        if (std.math.cast(i32, signed)) |word| {
            try buf.emit(&.{ rex(true, 0, left), 0x81, 0xc0 | modrm(n, left) });
            try buf.word(@bitCast(word));
            return;
        }
    }
    const reg = try operand(buf, 1, right);
    try buf.emit(&.{ rex(true, reg, left), 1 | (@as(u8, n) << 3), 0xc0 | modrm(reg, left) });
}

fn shift(buf: *Buffer, dst: u5, right: bool, amount: u6) !void {
    if (amount != 0) try buf.emit(&.{ rex(true, 0, dst), 0xc1, 0xc0 | modrm(if (right) 5 else 4, dst), amount });
}

fn arithmetic(buf: *Buffer, op: Op, dst: u5, left: Slot, right: Slot) !void {
    // LEA is a non-destructive three-register add. None of the available
    // index registers is RSP (REX.X distinguishes R12).
    if (op == .add and left.reg != null and right.reg != null and left.reg != dst) {
        const base = left.reg.?;
        const index = right.reg.?;
        const prefix = rex(true, dst, base) | (@as(u8, index >> 3) << 1);
        const mode: u8 = if (base & 7 == 5) 0x40 else 0;
        try buf.emit(&.{ prefix, 0x8d, mode | modrm(dst, 4), modrm(index, base) });
        if (mode != 0) try buf.emit(&.{0});
        return;
    }
    // Two-address operations cannot destroy the right input before reading it.
    const tmp: u5 = if (right.reg == dst and left.reg != dst) 0 else dst;
    try materialize(buf, tmp, left);
    switch (op) {
        .add => try alu(buf, 0, tmp, right),
        .bit_or => try alu(buf, 1, tmp, right),
        .bit_and => try alu(buf, 4, tmp, right),
        .sub => try alu(buf, 5, tmp, right),
        .bit_xor => try alu(buf, 6, tmp, right),
        .word_shl, .word_shr => {
            if (right.literal) |v| {
                try shift(buf, tmp, op == .word_shr, @truncate(v));
            } else {
                try materialize(buf, 1, right);
                try buf.emit(&.{ rex(true, 0, tmp), 0xd3, 0xc0 | modrm(if (op == .word_shr) 5 else 4, tmp) });
            }
        },
        .mul => {
            const amount = if (right.literal) |bits| leaf.pow2Shift(bits) else null;
            if (amount) |k| {
                try shift(buf, tmp, false, k);
            } else {
                const rhs = try operand(buf, 1, right);
                try buf.emit(&.{ rex(true, tmp, rhs), 0x0f, 0xaf, 0xc0 | modrm(tmp, rhs) });
            }
        },
        else => unreachable,
    }
    if (tmp != dst) try x64.move(buf, dst, tmp);
}

fn save(buf: *Buffer, reg: u5, pop: bool) !void {
    if (reg >= 8) try buf.emit(&.{0x41});
    try buf.emit(&.{@as(u8, if (pop) 0x58 else 0x50) | (reg & 7)});
}

pub fn emit(buf: *Buffer, a: std.mem.Allocator, p: leaf.Plan, args: []const u5, win: bool) !void {
    const labels = try a.alloc(u32, p.body.len);
    var branches: std.ArrayList(Branch) = .empty;
    var saved: [8]u5 = undefined;
    var count: usize = 0;
    var used: u32 = 0;
    for (p.values) |v| if (v.reg) |r| {
        used |= @as(u32, 1) << r;
    };
    for ([_]u5{ 3, 5, 12, 13, 14, 15, 6, 7 }) |r| {
        if ((r == 6 or r == 7) and !win) continue;
        if (used & (@as(u32, 1) << r) == 0) continue;
        try save(buf, r, false);
        saved[count] = r;
        count += 1;
    }
    for (args, 0..) |reg, n| {
        const dst = p.values[n].reg orelse continue;
        if (dst != reg) try x64.move(buf, dst, reg);
    }

    var fused: ?u8 = null;
    var skip_to: usize = 0;
    for (p.body, 0..) |i, pc| {
        labels[pc] = buf.pos();
        if (pc < skip_to) continue;
        const v = switch (i.op) {
            .jump, .jump_zero, .ret => p.values[0],
            else => p.values[i.dst],
        };
        if (p.vector(i)) |vec| {
            const base = try operand(buf, 0, p.values[i.a]);
            try buf.emit(&.{ 0xf3, rex(false, vec, base), 0x0f, if (i.op == .load_word) @as(u8, 0x6f) else 0x7f }); // movdqu
            try displacement(buf, vec, base, i.value);
            continue;
        }
        const dst = v.reg orelse 0;
        switch (i.op) {
            .ret => {
                if (i.has_value) try materialize(buf, 0, p.values[i.a]);
                var n = count;
                while (n > 0) {
                    n -= 1;
                    try save(buf, saved[n], true);
                }
                try buf.emit(&.{0xc3});
            },
            .jump, .jump_zero => {
                const flags = fused;
                fused = null;
                if (i.target == pc + 1) continue;
                if (i.op == .jump) {
                    try buf.emit(&.{0xe9});
                } else if (flags) |cc| {
                    try buf.emit(&.{ 0x0f, 0x80 | (cc ^ 1) });
                } else {
                    const r = try operand(buf, 0, p.values[i.a]);
                    try buf.emit(&.{ rex(true, r, r), 0x85, 0xc0 | modrm(r, r), 0x0f, 0x84 });
                }
                try branches.append(a, .{ .offset = buf.pos(), .target = i.target });
                try buf.word(0);
            },
            .imm => if (v.literal == null and v.reads != 0) try literal(buf, dst, @bitCast(i.value)),
            .copy => if (v.reads != 0) try materialize(buf, dst, p.values[i.a]),
            .load_byte, .load16, .load32, .load_word, .store_byte, .store16, .store32, .store_word => try access(buf, i, dst, v, p.values),
            .eq, .ne, .ult, .uge, .lt, .le, .gt, .ge => {
                const lhs = try operand(buf, 0, p.values[i.a]);
                try alu(buf, 7, lhs, p.values[i.b]);
                const cc = condition(i.op).?;
                if (p.flagUse(pc)) |use| {
                    fused = cc ^ @as(u8, @intFromBool(use.invert));
                    skip_to = use.branch;
                    continue;
                }
                try buf.emit(&.{ 0x0f, 0x90 | cc, 0xc0, rex(false, dst, 0), 0x0f, 0xb6, 0xc0 | modrm(dst, 0) });
            },
            .move_block32, .move_block, .stream_block, .fill_block16, .fill_block32, .fill_block, .stream_fill_block => {
                try materialize(buf, 0, p.values[i.a]);
                try materialize(buf, 1, p.values[i.b]);
                try @import("native_x86_block.zig").write(buf, i.op, v.reads != 0);
                if (v.reads != 0 and dst != 0) try x64.move(buf, dst, 0);
            },
            .equal_block, .equal16, .first_different_word => {
                try materialize(buf, 0, p.values[i.a]);
                try materialize(buf, 1, p.values[i.b]);
                const consumer = if (i.op == .first_different_word) null else p.flagUse(pc);
                try @import("native_x86_block.zig").equal(buf, i.op, consumer != null);
                if (consumer) |use| {
                    fused = if (use.invert) 5 else 4;
                    skip_to = use.branch;
                } else if (dst != 0) try x64.move(buf, dst, 0);
            },
            .add, .sub, .mul, .word_shl, .word_shr, .bit_and, .bit_or, .bit_xor => try arithmetic(buf, i.op, dst, p.values[i.a], p.values[i.b]),
            else => {
                if (i.op == .udiv or i.op == .urem) {
                    if (p.values[i.b].literal) |c| {
                        if (leaf.pow2Shift(c)) |k| {
                            if (k <= 31) {
                                try materialize(buf, dst, p.values[i.a]);
                                if (i.op == .udiv) try shift(buf, dst, true, k) else try alu(buf, 4, dst, .{ .literal = c - 1, .source = 0 });
                                continue;
                            }
                        }
                    }
                }
                try materialize(buf, 0, p.values[i.a]);
                if (!i.op.unary()) try materialize(buf, 1, p.values[i.b]);
                try x64.binary(buf, i.op);
                if (v.reads != 0 and dst != 0) try x64.move(buf, dst, 0);
            },
        }
    }
    for (branches.items) |br| try x64.patch(buf.data.items, br.offset, labels[br.target]);
}
