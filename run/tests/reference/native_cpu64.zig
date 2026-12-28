//! Instruction selection for the fixed-signature scalar IR. Calls use
//! eight-byte slots. Leaf functions may keep all slots in registers.
//! SP stays fixed, with outgoing stack arguments below the local slots.
const std = @import("std");
const ir = @import("native_ir.zig");
const Target = @import("link_target.zig").Target;
const arm = @import("native_aarch64.zig");
const x86 = @import("native_x64.zig");

const Abi = struct {
    registers: []const u5,
    shadow: u32 = 0,
    lse: bool = false,

    fn select(target: Target) !Abi {
        const supported = switch (target.os) {
            .macos => target.abi == .none,
            .ios => target.abi == .simulator or (target.arch == .aarch64 and target.abi == .none),
            .linux => switch (target.abi) {
                .none, .gnu, .musl, .android => true,
                else => false,
            },
            .windows => switch (target.abi) {
                .none, .gnu, .msvc => true,
                else => false,
            },
            else => false,
        };
        if (!supported) return error.UnsupportedTarget;
        return switch (target.arch) {
            .aarch64 => .{ .registers = &@import("native_leaf.zig").arm_args, .lse = target.os == .macos },
            .x86_64 => if (target.os == .windows)
                .{ .registers = &.{ 1, 2, 8, 9 }, .shadow = 32 }
            else
                .{ .registers = &.{ 7, 6, 2, 1, 8, 9 } },
            else => error.UnsupportedTarget,
        };
    }

    fn stackArg(self: Abi, index: usize) !u32 {
        const count = index - self.registers.len;
        if (count > std.math.maxInt(i32) / 8) return error.FrameTooLarge;
        return self.shadow + @as(u32, @intCast(count)) * 8;
    }
};

pub const Buffer = struct {
    allocator: std.mem.Allocator,
    data: std.ArrayList(u8) = .empty,

    pub fn pos(self: *const Buffer) u32 {
        return @intCast(self.data.items.len);
    }

    pub fn emit(self: *Buffer, bytes: []const u8) !void {
        if (bytes.len > std.math.maxInt(u32) - self.pos()) return error.CodeTooLarge;
        try self.data.appendSlice(self.allocator, bytes);
    }

    pub fn word(self: *Buffer, value: u32) !void {
        try self.emit(&std.mem.toBytes(std.mem.nativeToLittle(u32, value)));
    }
};

const Branch = struct { offset: u32, target: u32, short: bool = false };

// Reuse volatile registers only within one straight-line stretch. A slot
// live across a branch or a call needs its own register, or a stack home.
const Location = struct {
    definition: u32 = 0,
    last_use: u32 = 0,
    pinned: bool = false,
    saved: bool = false,
    loop_uses: u32 = 0,
    reads: u32 = 0,
    literal: ?u64 = null,
    reg: ?u5 = null,

    fn singleUse(self: Location) bool {
        return !self.pinned and self.reads == 1;
    }

    fn read(self: *Location, pos: u32, block: u32, loop: bool) void {
        self.reads +|= 1;
        if (self.definition < block) self.pinned = true;
        if (loop) self.loop_uses +|= 1;
        self.last_use = pos;
    }
};

fn frameLocations(comptime machine: type, a: std.mem.Allocator, f: ir.Function, abi: Abi, targets: []u32) ![]Location {
    // A sparse slot declaration must not turn a small object into a large allocation.
    // Explicit inline expansion can leave holes in the slot numbering.
    if (f.slots > f.body.len + f.params and f.slots > @import("native_inline.zig").hosted_slots) return &.{};
    var memory = false;
    var calls = false;
    var first_call: u32 = std.math.maxInt(u32);
    for (f.body, 1..) |i, pos| switch (i.op) {
        .call, .indirect, .atomic => {
            calls = true;
            if (i.op != .atomic) first_call = @min(first_call, @as(u32, @intCast(pos)));
        },
        .load_byte, .load16, .load32, .load_word, .store_byte, .store16, .store32, .store_word, .move_block32, .move_block, .stream_block, .fill_block16, .fill_block32, .fill_block, .stream_fill_block, .can_zero_block, .zero_block, .equal_block, .equal16, .first_different_word => memory = true,
        else => {},
    };
    if (!memory and !calls) return &.{};
    @memset(targets, 0);
    for (f.body, 1..) |i, pos| {
        if (i.op == .jump or i.op == .jump_zero)
            targets[i.target] = @max(targets[i.target], @as(u32, @intCast(pos)));
    }
    const loc = try a.alloc(Location, f.slots);
    @memset(loc, .{});
    var block: u32 = 1;
    var loop_end: u32 = 0;
    for (f.body, 0..) |i, pc| {
        const pos: u32 = @intCast(pc + 1);
        if (targets[pc] != 0) block = pos;
        if (targets[pc] >= pos) loop_end = @max(loop_end, targets[pc]);
        const loop = loop_end >= pos;
        switch (i.op) {
            .jump => continue,
            .jump_zero, .ret => {
                if (i.op == .jump_zero or i.has_value) loc[i.a].read(pos, block, loop);
                continue;
            },
            .call, .indirect, .atomic => {
                if (i.op == .indirect) loc[i.a].read(pos, block, loop);
                for (i.args) |arg| loc[arg].read(pos, block, loop);
                if (i.op != .atomic) block = pos;
                if (!i.has_value) continue;
            },
            .imm, .addr, .literal, .literal_table => {},
            else => {
                loc[i.a].read(pos, block, loop);
                if (!i.op.unary()) loc[i.b].read(pos, block, loop);
            },
        }
        if (loc[i.dst].definition != 0) loc[i.dst].pinned = true;
        if (machine == arm) {
            loc[i.dst].literal = if (i.op == .imm and i.dst >= f.params and loc[i.dst].definition == 0)
                @bitCast(i.value)
            else
                null;
        }
        loc[i.dst].definition = pos;
    }
    var pool: []const u5 = if (machine == x86 and abi.shadow != 0) machine.leaf_registers[0..4] else &machine.leaf_registers;
    if (calls) {
        // Keep argument registers out of the pool, even when the same
        // source is needed more than once by a single call.
        pool = if (machine == arm) &.{ 8, 12, 13, 14, 15 } else &.{ 10, 11 };
        const saved: []const u5 = if (machine == arm) &.{ 19, 20, 21, 22, 23, 24, 25, 26, 27, 28 } else &.{ 3, 12, 13, 14, 15 };
        if (loop_end != 0) for (saved) |reg| {
            var best: ?*Location = null;
            for (loc) |*s| {
                if (!s.pinned or s.saved or s.loop_uses == 0 or s.literal != null) continue;
                if (best == null or s.loop_uses > best.?.loop_uses) best = s;
            }
            const s = best orelse break;
            s.reg = reg;
            s.saved = true;
        };
    }
    // In acyclic code an argument or merged result last read by the
    // first call cannot be live after it. Give these values dedicated
    // non-argument registers, even when the call is on a cold path.
    if (!calls or (loop_end == 0 and machine == arm)) {
        for (loc) |*s| {
            if (pool.len == 0) break;
            if (!s.pinned or s.last_use == 0 or s.literal != null or s.last_use > first_call) continue;
            s.reg = pool[0];
            pool = pool[1..];
        }
    }
    var busy = [_]u32{0} ** 32;
    for (f.body, 1..) |i, pos| {
        if (i.op == .jump or i.op == .jump_zero or i.op == .ret) continue;
        if ((i.op == .call or i.op == .indirect or i.op == .atomic) and !i.has_value) continue;
        const s = &loc[i.dst];
        if (s.pinned or s.last_use == 0 or s.literal != null) continue;
        for (pool) |reg| {
            if (busy[reg] > pos) continue;
            s.reg = reg;
            busy[reg] = s.last_use;
            break;
        }
    }
    return loc;
}

fn loadSlot(comptime machine: type, buf: *Buffer, loc: []const Location, locals: u32, reg: u5, index: u32) !void {
    if (loc.len != 0) {
        if (loc[index].reg) |src| {
            if (src != reg) try machine.move(buf, reg, src);
            return;
        }
        if (machine == arm) {
            if (loc[index].literal) |bits| return arm.movWide(buf, reg, bits);
        }
    }
    try machine.load(buf, reg, .sp, locals + index * 8);
}

fn armOperand(buf: *Buffer, loc: []const Location, locals: u32, temp: u5, index: u32) !u5 {
    if (loc.len != 0) {
        if (loc[index].reg) |reg| return reg;
    }
    try loadSlot(arm, buf, loc, locals, temp, index);
    return temp;
}

// Match adjacent single-use address calculations while the branch
// marks for later instructions are still available. No intermediate
// register is read beyond its live interval.
fn armLoad(buf: *Buffer, loc: []const Location, locals: u32, body: []const ir.Inst, targets: []const u32) !usize {
    const i = body[0];
    if (i.op != .add and i.op != .sub and i.op != .word_shl) return 0;
    if (body.len < 2 or targets[1] != 0 or !loc[i.dst].singleUse()) return 0;
    const literal = loc[i.b].literal orelse return 0;
    const next = body[1];
    const count: usize = if (i.op == .word_shl) 3 else 2;
    if (body.len < count or targets[count - 1] != 0) return 0;
    const load = body[count - 1];
    const size = arm.loadSize(load.op) orelse return 0;
    const result = loc[load.dst];
    const dst = result.reg orelse 0;
    if (i.op == .word_shl) {
        if (literal != size or next.op != .add or next.dst != load.a or !loc[next.dst].singleUse()) return 0;
        const base = if (next.a == i.dst) next.b else if (next.b == i.dst) next.a else return 0;
        const ptr = try armOperand(buf, loc, locals, 0, base);
        const index = try armOperand(buf, loc, locals, 1, i.a);
        try arm.indexedLoad(buf, size, dst, ptr, index);
    } else {
        if (load.a != i.dst) return 0;
        const delta: i64 = @bitCast(if (i.op == .add) literal else 0 -% literal);
        if (delta < -256 or delta > 255) return 0;
        const ptr = try armOperand(buf, loc, locals, 0, i.a);
        try arm.scalarAccess(buf, load.op, dst, ptr, 0, true, delta);
    }
    if (result.reg == null and result.reads != 0) try arm.store(buf, dst, locals + load.dst * 8);
    return count;
}

// Inlined return blocks often branch directly to another branch. Limit
// traversal so loops of jumps and very long chains stay cheap to compile.
fn destination(body: []const ir.Inst, first: u32) u32 {
    var next = first;
    for (0..8) |_| {
        if (body[next].op != .jump or body[next].target == next) break;
        next = body[next].target;
    }
    return next;
}

fn slot(f: ir.Function, index: u32) !void {
    if (index >= f.slots) return error.InvalidSlot;
}

fn validName(name: []const u8) bool {
    return name.len != 0 and std.mem.indexOfScalar(u8, name, 0) == null;
}

fn validate(f: ir.Function, abi: Abi) !u32 {
    if (!validName(f.name)) return error.InvalidSymbol;
    if (f.params > f.slots) return error.InvalidParameterCount;
    if (f.body.len == 0) return error.MissingReturn;
    if (f.body.len > std.math.maxInt(u32)) return error.CodeTooLarge;
    var outgoing: u32 = 0;
    for (f.body) |i| switch (i.op) {
        .imm => try slot(f, i.dst),
        .literal, .literal_table => {
            if (i.symbol.len == 0) return error.InvalidStringLiteral;
            try slot(f, i.dst);
        },
        .addr => {
            if (!validName(i.symbol)) return error.InvalidSymbol;
            try slot(f, i.dst);
        },
        .copy, .ftos, .stof, .clz, .ctz, .load_byte, .load16, .load32, .load_word => {
            try slot(f, i.a);
            try slot(f, i.dst);
        },
        else => {
            try slot(f, i.a);
            try slot(f, i.b);
            try slot(f, i.dst);
        },
        .jump, .jump_zero => {
            if (i.op == .jump_zero) try slot(f, i.a);
            if (i.target >= f.body.len) return error.InvalidBranchTarget;
        },
        .atomic => {
            _ = try i.atomicOperation();
            if (i.has_value) try slot(f, i.dst);
            for (i.args) |arg| try slot(f, arg);
        },
        .call, .indirect => {
            if (i.op == .indirect) {
                try slot(f, i.a);
            } else {
                if (!validName(i.symbol)) return error.InvalidSymbol;
                if (std.mem.eql(u8, i.symbol, f.name) and
                    (i.args.len != f.params or i.has_value != f.returns_value)) return error.InvalidRecursiveCall;
            }
            if (i.has_value) try slot(f, i.dst);
            for (i.args) |arg| try slot(f, arg);
            outgoing = @max(outgoing, try abi.stackArg(@max(i.args.len, abi.registers.len)));
        },
        .ret => {
            if (i.has_value != f.returns_value) return error.ReturnTypeMismatch;
            if (i.has_value) try slot(f, i.a);
        },
    };
    return outgoing;
}

// Dead code after an unconditional return/jump is legal. Reject any reachable
// path falling off the end, even when some other path returns.
fn checkTermination(a: std.mem.Allocator, body: []const ir.Inst) !void {
    switch (body[body.len - 1].op) {
        .ret, .jump => return,
        else => {},
    }
    var seen = try std.DynamicBitSetUnmanaged.initEmpty(a, body.len);
    defer seen.deinit(a);
    var work: std.ArrayList(usize) = .empty;
    defer work.deinit(a);
    try work.append(a, 0);
    while (work.pop()) |start| {
        var index = start;
        while (index < body.len and !seen.isSet(index)) {
            seen.set(index);
            const inst = body[index];
            switch (inst.op) {
                .ret => break,
                .jump => index = inst.target,
                .jump_zero => {
                    try work.append(a, inst.target);
                    index += 1;
                },
                else => index += 1,
            }
        }
        if (index == body.len) return error.MissingReturn;
    }
}

/// The caller owns bytes and relocs. Symbol names borrow the input strings.
pub fn encode(a: std.mem.Allocator, target: Target, f: ir.Function) !ir.Code {
    const abi = try Abi.select(target);
    const outgoing = try validate(f, abi);
    const size = std.mem.alignForward(u64, @as(u64, f.slots) * 8 + outgoing, 16);
    // Both targets use positive byte offsets within this bound. Incoming args
    // are above the saved FP/return address and any caller-provided home area.
    if (size > std.math.maxInt(i32) or
        (f.params > abi.registers.len and try abi.stackArg(f.params - 1) > std.math.maxInt(i32) - 16))
        return error.FrameTooLarge;
    try checkTermination(a, f.body);
    return switch (target.arch) {
        .x86_64 => generate(x86, a, f, abi, outgoing, @intCast(size), false),
        .aarch64 => generate(arm, a, f, abi, outgoing, @intCast(size), true) catch |err| switch (err) {
            error.ShortBranchOutOfRange => generate(arm, a, f, abi, outgoing, @intCast(size), false),
            else => err,
        },
        else => unreachable,
    };
}

// Forward a complete incoming word ABI, including stack arguments and the
// Win64 home area. No register shuffle, stack adjustment or cleanup is due.
fn sibling(f: ir.Function) ?[]const u8 {
    if (f.body.len < 2) return null;
    const call = f.body[0];
    const ret = f.body[1];
    if (call.op != .call or ret.op != .ret or call.args.len != f.params or
        call.has_value != ret.has_value or (ret.has_value and call.dst != ret.a)) return null;
    for (call.args, 0..) |arg, index| if (arg != index) return null;
    return call.symbol;
}

fn generate(comptime machine: type, a: std.mem.Allocator, f: ir.Function, abi: Abi, locals: u32, size: u32, short_jumps: bool) !ir.Code {
    var buf = Buffer{ .allocator = a };
    defer buf.data.deinit(a);
    if (sibling(f)) |symbol| {
        const reloc = try a.alloc(ir.Reloc, 1);
        errdefer a.free(reloc);
        reloc[0] = .{ .offset = try machine.jump(&buf, false), .symbol = symbol };
        return .{ .name = f.name, .public = f.public, .bytes = try buf.data.toOwnedSlice(a), .relocs = reloc };
    }
    {
        var scratch = std.heap.ArenaAllocator.init(a);
        defer scratch.deinit();
        const kind: @import("native_leaf.zig").Machine = if (machine == arm) .arm64 else if (abi.shadow != 0) .win64 else .sysv;
        if (try kind.plan(scratch.allocator(), f)) |plan| {
            if (machine == arm) {
                try arm.emitLeaf(&buf, scratch.allocator(), plan);
            } else {
                try @import("native_x64_leaf.zig").emit(&buf, scratch.allocator(), plan, abi.registers[0..f.params], kind == .win64);
            }
            return .{ .name = f.name, .public = f.public, .bytes = try buf.data.toOwnedSlice(a), .relocs = &.{} };
        }
    }
    var relocs: std.ArrayList(ir.Reloc) = .empty;
    defer relocs.deinit(a);
    var branches: std.ArrayList(Branch) = .empty;
    defer branches.deinit(a);
    const labels = try a.alloc(u32, f.body.len);
    defer a.free(labels);
    const loc = try frameLocations(machine, a, f, abi, labels);
    defer a.free(loc);

    try machine.enter(&buf, size);
    for (0..f.params) |index| {
        if (machine == arm and loc.len != 0 and index < abi.registers.len) {
            const s = loc[index];
            if (s.reg != null and s.reg.? >= 8 and !s.saved) {
                try machine.move(&buf, s.reg.?, abi.registers[index]);
                continue;
            }
        }
        const reg = if (index < abi.registers.len) abi.registers[index] else reg: {
            try machine.load(&buf, machine.scratch, .fp, 16 + try abi.stackArg(index));
            break :reg machine.scratch;
        };
        try machine.store(&buf, reg, locals + @as(u32, @intCast(index)) * 8);
    }
    // A dedicated register replaces its slot for the entire function.
    // Use that same space to preserve the caller's register, including
    // when the slot initially contained an incoming parameter.
    var restores: [10]struct { reg: u5, offset: u32 } = undefined;
    var restore_count: usize = 0;
    for (loc, 0..) |s, index| {
        const reg = s.reg orelse continue;
        const offset = locals + @as(u32, @intCast(index)) * 8;
        if (s.saved) {
            if (index < f.params) try machine.load(&buf, 0, .sp, offset);
            try machine.store(&buf, reg, offset);
            if (index < f.params) try machine.move(&buf, reg, 0);
            restores[restore_count] = .{ .reg = reg, .offset = offset };
            restore_count += 1;
        } else if (index < f.params) {
            if (machine == arm and index < abi.registers.len and reg >= 8) continue;
            try machine.load(&buf, reg, .sp, offset);
        }
    }

    var condition: ?u32 = null;
    var skip_to: usize = 0;
    for (f.body, labels, 0..) |i, *label, pc| {
        label.* = buf.pos();
        if (pc < skip_to) continue;
        switch (i.op) {
            .imm => {
                if (loc.len != 0 and (loc[i.dst].literal != null or loc[i.dst].reads == 0)) continue;
                try machine.imm(&buf, @bitCast(i.value));
            },
            .copy => {
                if (loc.len != 0) {
                    if (loc[i.dst].reads == 0) continue;
                    if (loc[i.dst].reg) |dst| {
                        try loadSlot(machine, &buf, loc, locals, dst, i.a);
                        continue;
                    }
                }
                try loadSlot(machine, &buf, loc, locals, 0, i.a);
            },
            .jump, .jump_zero => {
                const dest = destination(f.body, i.target);
                if (i.op == .jump and dest == pc + 1) continue;
                var conditional = i.op == .jump_zero;
                if (machine == arm and short_jumps and conditional) {
                    const test_reg = if (condition == null) try armOperand(&buf, loc, locals, 0, i.a) else 0;
                    try branches.append(a, .{ .offset = buf.pos(), .target = dest, .short = true });
                    try buf.word(if (condition) |cc| 0x54000000 | (cc ^ 1) else 0xb4000000 | @as(u32, test_reg));
                    condition = null;
                    continue;
                }
                if (machine == arm and condition != null) {
                    try buf.word(0x54000040 | condition.?); // b.cond +8
                    condition = null;
                    conditional = false;
                }
                if (conditional) try loadSlot(machine, &buf, loc, locals, 0, i.a);
                try branches.append(a, .{ .offset = try machine.jump(&buf, conditional), .target = dest });
                continue;
            },
            .addr => {
                try relocs.append(a, .{ .kind = .address, .offset = buf.pos(), .symbol = i.symbol });
                try buf.emit(@import("native_address.zig").template(if (machine == arm) .aarch64 else .x86_64));
            },
            .literal, .literal_table => {
                try relocs.append(a, .{
                    .kind = if (i.op == .literal) .literal else .literal_table,
                    .offset = buf.pos(),
                    .symbol = i.symbol,
                });
                try buf.emit(@import("native_address.zig").literal(if (machine == arm) .aarch64 else .x86_64));
            },
            .atomic => {
                if (machine == arm) {
                    const op = try i.atomicOperation();
                    const ptr = try armOperand(&buf, loc, locals, 1, i.args[0]);
                    const value = if (op == .load or (loc.len != 0 and loc[i.args[1]].literal == 0))
                        @as(u5, 31)
                    else
                        try armOperand(&buf, loc, locals, 0, i.args[1]);
                    const s = if (loc.len != 0 and i.has_value) loc[i.dst] else Location{ .reads = @intFromBool(i.has_value) };
                    const dst = s.reg orelse 0;
                    if (op == .cas) {
                        const replacement = try armOperand(&buf, loc, locals, 2, i.args[2]);
                        if (s.singleUse() and pc + 1 < f.body.len and
                            f.body[pc + 1].op == .jump_zero and f.body[pc + 1].a == i.dst and loc.len != 0 and labels[pc + 1] == 0)
                            condition = 0; // EQ
                        try arm.compareSwap(&buf, abi.lse, ptr, value, replacement, dst, condition != null or s.reads == 0);
                    } else try arm.atomic(&buf, op, abi.lse, ptr, value, dst, s.reads != 0);
                    if (condition == null and s.reg == null and s.reads != 0) try arm.store(&buf, dst, locals + i.dst * 8);
                    continue;
                }
                try loadSlot(machine, &buf, loc, locals, 1, i.args[0]);
                if (i.args.len > 1) try loadSlot(machine, &buf, loc, locals, 0, i.args[1]);
                if (i.args.len > 2) try loadSlot(machine, &buf, loc, locals, 2, i.args[2]);
                try x86.atomic(&buf, try i.atomicOperation(), abi.lse);
                if (!i.has_value) continue;
            },
            .call, .indirect => {
                for (i.args, 0..) |arg, index| {
                    const reg = if (index < abi.registers.len) abi.registers[index] else machine.scratch;
                    try loadSlot(machine, &buf, loc, locals, reg, arg);
                    if (index >= abi.registers.len) try machine.store(&buf, reg, try abi.stackArg(index));
                }
                if (i.op == .indirect) {
                    try loadSlot(machine, &buf, loc, locals, machine.scratch, i.a);
                    try machine.indirect(&buf);
                } else {
                    try relocs.append(a, .{ .offset = try machine.call(&buf), .symbol = i.symbol });
                }
                if (!i.has_value) continue;
            },
            .ret => {
                if (i.has_value) try loadSlot(machine, &buf, loc, locals, 0, i.a);
                for (restores[0..restore_count]) |s| try machine.load(&buf, s.reg, .sp, s.offset);
                try machine.leave(&buf);
                continue;
            },
            else => {
                if (machine == arm and loc.len != 0 and i.op.floating() == null) {
                    const consumed = try armLoad(&buf, loc, locals, f.body[pc..], labels[pc..]);
                    if (consumed != 0) {
                        skip_to = pc + consumed;
                        continue;
                    }
                    const s = loc[i.dst];
                    const dst = s.reg orelse 0;
                    const left = try armOperand(&buf, loc, locals, 0, i.a);
                    // labels for later instructions still contain the branch
                    // targets collected during allocation. Never fuse across
                    // a second predecessor or destroy a reusable boolean.
                    if (s.singleUse() and pc + 1 < f.body.len and labels[pc + 1] == 0 and
                        f.body[pc + 1].op == .jump_zero and f.body[pc + 1].a == i.dst)
                        condition = arm.condition(i.op);
                    const fused = condition != null;
                    if (i.op.unary() or loc[i.b].literal == null or
                        !try arm.immediate(&buf, i.op, dst, left, loc[i.b].literal.?, fused))
                    {
                        const right = if (i.op.unary()) 1 else try armOperand(&buf, loc, locals, 1, i.b);
                        try arm.registerOp(&buf, i.op, dst, left, right, 2, s.reads != 0, 0, fused);
                    }
                    if (!fused and s.reg == null and s.reads != 0) try arm.store(&buf, dst, locals + i.dst * 8);
                    continue;
                }
                try loadSlot(machine, &buf, loc, locals, 0, i.a);
                if (!i.op.unary()) try loadSlot(machine, &buf, loc, locals, 1, i.b);
                if (i.op.floating()) |fp| try machine.floating(&buf, fp) else try machine.binary(&buf, i.op);
            },
        }
        if (loc.len != 0) {
            if (loc[i.dst].last_use == 0) continue;
            if (loc[i.dst].reg) |reg| {
                try machine.move(&buf, reg, 0);
                continue;
            }
        }
        try machine.store(&buf, 0, locals + i.dst * 8);
    }
    for (branches.items) |b| {
        if (machine == arm and b.short) {
            try arm.patchShort(buf.data.items, b.offset, labels[b.target]);
        } else try machine.patch(buf.data.items, b.offset, labels[b.target]);
    }

    const bytes = try buf.data.toOwnedSlice(a);
    errdefer a.free(bytes);
    return .{ .name = f.name, .public = f.public, .bytes = bytes, .relocs = try relocs.toOwnedSlice(a) };
}

const testing = std.testing;

fn fixture(params: u32, slots: u32, body: []const ir.Inst) ir.Function {
    return .{ .name = "probe", .public = true, .params = params, .returns_value = true, .slots = slots, .body = body };
}

fn freeCode(code: ir.Code) void {
    testing.allocator.free(code.bytes);
    testing.allocator.free(code.relocs);
}

test "all supported targets preserve canonical relocation sites and argument areas" {
    const f = fixture(11, 12, &.{
        .{ .op = .call, .symbol = "external_symbol", .args = &.{ 10, 9, 8, 7, 6, 5, 4, 3, 2, 1, 0 }, .dst = 11 },
        .{ .op = .call, .symbol = "side_effect", .has_value = false, .dst = 999 },
        .{ .op = .ret, .a = 11 },
    });
    for ([_][]const u8{ "aarch64-macos", "x86_64-macos", "aarch64-ios", "aarch64-ios-simulator", "x86_64-ios-simulator", "aarch64-linux-gnu", "x86_64-linux-gnu", "aarch64-linux-android", "x86_64-linux-android", "aarch64-windows-gnu", "x86_64-windows-gnu", "x86_64-windows-msvc" }) |triple| {
        const target = try Target.parse(triple);
        const code = try encode(testing.allocator, target, f);
        defer freeCode(code);
        try testing.expect(code.public);
        try testing.expectEqualStrings("probe", code.name);
        try testing.expectEqual(@as(usize, 2), code.relocs.len);
        for (code.relocs, f.body[0..2]) |reloc, inst| {
            try testing.expectEqualStrings(inst.symbol, reloc.symbol);
            const field = std.mem.readInt(u32, code.bytes[reloc.offset..][0..4], .little);
            if (target.arch == .aarch64) {
                try testing.expectEqual(@as(u32, 0), reloc.offset % 4);
                try testing.expectEqual(@as(u32, 0x94000000), field);
            } else {
                try testing.expectEqual(@as(u8, 0xe8), code.bytes[reloc.offset - 1]);
                try testing.expectEqual(@as(u32, 0), field);
            }
        }
        if (target.arch == .x86_64) {
            const windows = target.os == .windows;
            // Fifth Win64 / seventh SysV incoming and outgoing stack argument.
            const incoming: u8 = if (windows) 48 else 16;
            const outgoing: u8 = if (windows) 32 else 0;
            try testing.expect(std.mem.indexOf(u8, code.bytes, &.{ 0x48, 0x8b, 0x45, incoming }) != null);
            try testing.expect(std.mem.indexOf(u8, code.bytes, &.{ 0x48, 0x89, 0x44, 0x24, outgoing }) != null);
        }
    }
}

test "reject malformed IR, reachable fallthrough, non-LP64 targets and unrepresentable frames" {
    const t = try Target.parse("x86_64-linux-gnu");
    const a = testing.allocator;
    try testing.expectError(error.InvalidSlot, encode(a, t, fixture(0, 1, &.{.{ .op = .ret, .a = 1 }})));
    try testing.expectError(error.InvalidBranchTarget, encode(a, t, fixture(0, 1, &.{.{ .op = .jump, .target = 1 }})));
    try testing.expectError(error.InvalidParameterCount, encode(a, t, fixture(1, 0, &.{})));
    try testing.expectError(error.ReturnTypeMismatch, encode(a, t, fixture(0, 1, &.{.{ .op = .ret, .has_value = false }})));
    try testing.expectError(error.InvalidSymbol, encode(a, t, fixture(0, 1, &.{.{ .op = .call, .symbol = "bad\x00suffix" }})));
    try testing.expectError(error.InvalidRecursiveCall, encode(a, t, fixture(1, 1, &.{.{ .op = .call, .symbol = "probe" }})));
    try testing.expectError(error.MissingReturn, encode(a, t, fixture(1, 1, &.{ .{ .op = .jump_zero, .target = 2 }, .{ .op = .ret }, .{ .op = .copy } })));
    const dead = try encode(a, t, fixture(1, 1, &.{ .{ .op = .ret }, .{ .op = .copy } }));
    defer freeCode(dead);
    const huge = fixture(1, std.math.maxInt(u32), &.{.{ .op = .ret }});
    try testing.expectError(error.FrameTooLarge, encode(a, t, huge));
    for ([_][]const u8{ "x86_64-linux-gnux32", "wasm32-wasi", "aarch64_be-linux-gnu" }) |triple| {
        try testing.expectError(error.UnsupportedTarget, encode(a, try Target.parse(triple), huge));
    }
}

test "page probes touch each 4096 byte decrement and the residual allocation" {
    const a = testing.allocator;
    var b = Buffer{ .allocator = a };
    defer b.data.deinit(a);
    try x86.enter(&b, 3 * 4096 + 32);
    try testing.expectEqualSlices(u8, &.{
        0x55, 0x48, 0x89, 0xe5, 0x41, 0xbb, 3,    0,    0,    0,
        0x48, 0x81, 0xec, 0,    0x10, 0,    0,    0xc6, 4,    0x24,
        0,    0x49, 0xff, 0xcb, 0x75, 0xf0, 0x48, 0x81, 0xec, 32,
        0,    0,    0,    0xc6, 4,    0x24, 0,
    }, b.data.items);
    b.data.clearRetainingCapacity();
    try arm.enter(&b, 3 * 4096 + 32);
    const words = [_]u32{ 0xa9bf7bfd, 0x910003fd, 0xd280006a, 0xd14007ff, 0xf90003ff, 0xf100054a, 0x54ffffa1, 0xd10083ff, 0xf90003ff };
    try testing.expectEqual(words.len * 4, b.data.items.len);
    for (words, 0..) |word, i| try testing.expectEqual(word, std.mem.readInt(u32, b.data.items[i * 4 ..][0..4], .little));
}

extern fn __clear_cache(begin: usize, end: usize) void;

const TestImage = struct {
    fn supported() bool {
        const builtin = @import("builtin");
        return (builtin.os.tag == .macos or builtin.os.tag == .linux or builtin.os.tag == .windows) and
            (builtin.cpu.arch == .aarch64 or builtin.cpu.arch == .x86_64);
    }

    extern "kernel32" fn VirtualAlloc(?*anyopaque, usize, u32, u32) callconv(.winapi) ?[*]align(std.heap.page_size_min) u8;
    extern "kernel32" fn VirtualProtect([*]u8, usize, u32, *u32) callconv(.winapi) i32;
    extern "kernel32" fn VirtualFree([*]u8, usize, u32) callconv(.winapi) i32;
    extern "kernel32" fn GetCurrentProcess() callconv(.winapi) *anyopaque;
    extern "kernel32" fn FlushInstructionCache(*anyopaque, [*]u8, usize) callconv(.winapi) i32;

    fn release(mem: []align(std.heap.page_size_min) u8) void {
        if (@import("builtin").os.tag == .windows) {
            std.debug.assert(VirtualFree(mem.ptr, 0, 0x8000) != 0);
        } else std.posix.munmap(mem);
    }

    fn executable(bytes: []const u8) ![]align(std.heap.page_size_min) u8 {
        if (@import("builtin").os.tag == .windows) {
            const ptr = VirtualAlloc(null, bytes.len, 0x3000, 0x04) orelse return error.AllocationFailed;
            const mem = ptr[0..bytes.len];
            errdefer release(mem);
            @memcpy(mem, bytes);
            var old: u32 = undefined;
            if (VirtualProtect(ptr, bytes.len, 0x20, &old) == 0) return error.MprotectFailed;
            if (FlushInstructionCache(GetCurrentProcess(), ptr, bytes.len) == 0) return error.CacheFlushFailed;
            return mem;
        }
        const mem = try std.posix.mmap(null, bytes.len, .{ .READ = true, .WRITE = true }, .{ .TYPE = .PRIVATE, .ANONYMOUS = true }, -1, 0);
        errdefer TestImage.release(mem);
        @memcpy(mem, bytes);
        const rx: std.posix.PROT = .{ .READ = true, .EXEC = true };
        if (@import("builtin").os.tag == .linux) {
            if (std.os.linux.mprotect(mem.ptr, mem.len, rx) != 0) return error.MprotectFailed;
        } else if (std.c.mprotect(@ptrCast(mem.ptr), mem.len, rx) != 0) return error.MprotectFailed;
        if (@import("builtin").cpu.arch == .aarch64) __clear_cache(@intFromPtr(mem.ptr), @intFromPtr(mem.ptr) + mem.len);
        return mem;
    }
};

test "execute sequentially consistent operations on an aligned word" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const host = try Target.parse("native");
    // Apple Silicon also executes the baseline ARMv8 exclusive loop.
    const targets = [_]Target{ host, try Target.parse("aarch64-linux-gnu") };
    const cases = [_]struct {
        op: []const u8,
        n: usize,
        operand: i64,
        result: i64,
        stored: i64,
    }{
        .{ .op = "load", .n = 1, .operand = 0, .result = 7, .stored = 7 },
        .{ .op = "store", .n = 2, .operand = -5, .result = -5, .stored = -5 },
        .{ .op = "swap", .n = 2, .operand = -6, .result = 7, .stored = -6 },
        .{ .op = "add", .n = 2, .operand = std.math.maxInt(i64), .result = std.math.minInt(i64) + 6, .stored = std.math.minInt(i64) + 6 },
        .{ .op = "cas", .n = 3, .operand = 7, .result = 1, .stored = -9 },
        .{ .op = "cas", .n = 3, .operand = -1, .result = 0, .stored = 7 },
    };
    for (targets) |t| {
        if (t.arch != host.arch) continue;
        for (cases) |c| {
            const writes = std.mem.eql(u8, c.op, "store");
            const args = [_]u32{ 0, 1, 2 };
            const f = fixture(3, 4, &.{
                .{ .op = .atomic, .symbol = c.op, .args = args[0..c.n], .dst = 3, .has_value = !writes },
                .{ .op = .ret, .a = if (writes) 1 else 3 },
            });
            const code = try encode(testing.allocator, t, f);
            defer freeCode(code);
            const mem = try TestImage.executable(code.bytes);
            defer TestImage.release(mem);
            const run: *const fn (*i64, i64, i64) callconv(.c) i64 = @ptrCast(mem.ptr);
            var word: i64 = 7;
            try testing.expectEqual(c.result, run(&word, c.operand, -9));
            try testing.expectEqual(c.stored, word);
        }
    }
}

test "atomic results may overwrite the base or operand, including a zero replacement" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const host = try Target.parse("native");
    for ([_]Target{ host, try Target.parse("aarch64-linux-gnu") }) |target| {
        if (target.arch != host.arch) continue;
        for ([_]u32{ 0, 1 }) |dst| {
            const f = fixture(2, 6, &.{
                .{ .op = .copy, .a = 0, .dst = 2 },
                .{ .op = .imm, .value = 0, .dst = 3 },
                .{ .op = .atomic, .symbol = "add", .args = &.{ 0, 1 }, .dst = dst },
                .{ .op = .atomic, .symbol = "swap", .args = &.{ 2, 3 }, .dst = 2 },
                .{ .op = .add, .a = 2, .b = dst, .dst = 5 },
                .{ .op = .ret, .a = 5 },
            });
            const code = try encode(testing.allocator, target, f);
            defer freeCode(code);
            const mem = try TestImage.executable(code.bytes);
            defer TestImage.release(mem);
            const run: *const fn (*i64, i64) callconv(.c) i64 = @ptrCast(mem.ptr);
            var word: i64 = 11;
            try testing.expectEqual(12, run(&word, -5));
            try testing.expectEqual(0, word);
        }
    }
}

test "a compare-and-swap branch preserves both outcomes and alternate entries" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const host = try Target.parse("native");
    for ([_]Target{ host, try Target.parse("aarch64-linux-gnu") }) |target| {
        if (target.arch != host.arch) continue;
        for ([_]bool{ false, true }) |join| {
            // Without the join the result can be consumed directly as
            // flags. With it the same instruction also reads argument 3.
            const result: u32 = if (join) 3 else 4;
            const body = [_]ir.Inst{
                .{ .op = .jump_zero, .a = 3, .target = 2 },
                .{ .op = .atomic, .symbol = "cas", .args = &.{ 0, 1, 2 }, .dst = result },
                .{ .op = .jump_zero, .a = result, .target = if (join) 4 else 3 },
                .{ .op = .ret, .a = 2 },
                .{ .op = .ret, .a = 1 },
            };
            const f = fixture(4, 5, body[@intFromBool(!join)..]);
            const code = try encode(testing.allocator, target, f);
            defer freeCode(code);
            const mem = try TestImage.executable(code.bytes);
            defer TestImage.release(mem);
            const run: *const fn (*i64, i64, i64, i64) callconv(.c) i64 = @ptrCast(mem.ptr);
            var word: i64 = -1;
            try testing.expectEqual(9, run(&word, -1, 9, 0x100000000));
            try testing.expectEqual(9, word);
            try testing.expectEqual(-1, run(&word, -1, 7, 1));
            try testing.expectEqual(9, word);
            try testing.expectEqual(if (join) @as(i64, 9) else 7, run(&word, 9, 7, 0));
            try testing.expectEqual(if (join) @as(i64, 9) else 7, word);
        }
    }
}

test "scaled table loads and unaligned offsets keep bounds and alternate entries" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const host = try Target.parse("native");
    for ([_]ir.Op{ .load_byte, .load16, .load32, .load_word }, 0..) |op, shift| {
        var data: [64]u8 = undefined;
        for (&data, 0..) |*b, n| b.* = @truncate(n * 37 + 61);
        // An atomic disables the register-only leaf matcher.
        const f = fixture(4, 13, &.{
            .{ .op = .atomic, .symbol = "load", .args = &.{2}, .dst = 4 },
            .{ .op = .imm, .dst = 5, .value = @intCast(shift) },
            .{ .op = .word_shl, .a = 1, .b = 5, .dst = 6 },
            .{ .op = .add, .a = 0, .b = 6, .dst = 7 },
            .{ .op = op, .a = 7, .dst = 8 },
            .{ .op = .imm, .dst = 9, .value = 5 },
            .{ .op = .copy, .a = 0, .dst = 10 },
            .{ .op = .jump_zero, .a = 3, .target = 9 },
            .{ .op = .add, .a = 0, .b = 9, .dst = 10 },
            .{ .op = op, .a = 10, .dst = 11 },
            .{ .op = .bit_xor, .a = 8, .b = 11, .dst = 12 },
            .{ .op = .ret, .a = 12 },
        });
        const code = try encode(testing.allocator, host, f);
        defer freeCode(code);
        const mem = try TestImage.executable(code.bytes);
        defer TestImage.release(mem);
        const run: *const fn ([*]u8, usize, *u64, usize) callconv(.c) u64 = @ptrCast(mem.ptr);
        var value: u64 = 0;
        const mask = @as(u64, std.math.maxInt(u64)) >> @as(u6, @intCast(64 - (@as(usize, 8) << @intCast(shift))));
        for (0..2) |other| {
            for (0..7) |index| {
                const x = std.mem.readInt(u64, data[index << @intCast(shift) ..][0..8], .little);
                const y = std.mem.readInt(u64, data[other * 5 ..][0..8], .little);
                try testing.expectEqual((x ^ y) & mask, run(&data, index, &value, other));
            }
        }
    }
}

test "execute arithmetic, signed and unsigned comparisons, copies and full-width constants" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const t = try Target.parse("native");
    const inputs: [6][2]i64 = .{ .{ -1, 0 }, .{ 1, -1 }, .{ std.math.minInt(i64), -1 }, .{ std.math.maxInt(i64), 1 }, .{ -7, -7 }, .{ -9, -11 } };
    for ([_]ir.Op{ .add, .sub, .mul, .mul_high, .bit_and, .bit_or, .bit_xor, .eq, .ne, .ult, .uge, .lt, .le, .gt, .ge }) |op| {
        const mask: i64 = @bitCast(@as(u64, 0xface_dcba_4567_89ab));
        const f = fixture(2, 6001, &.{
            .{ .op = .copy, .a = 1, .dst = 6000 },
            .{ .op = op, .a = 0, .b = 6000, .dst = 0 },
            .{ .op = .imm, .dst = 1, .value = mask },
            .{ .op = .bit_xor, .a = 0, .b = 1, .dst = 6000 },
            .{ .op = .ret, .a = 6000 },
        });
        const code = try encode(testing.allocator, t, f);
        defer freeCode(code);
        const mem = try TestImage.executable(code.bytes);
        defer TestImage.release(mem);
        const run: *const fn (i64, i64) callconv(.c) i64 = @ptrCast(mem.ptr);
        for (inputs) |pair| {
            const x, const y = pair;
            const result: i64 = switch (op) {
                .add => x +% y,
                .sub => x -% y,
                .mul => x *% y,
                .mul_high => @bitCast(@as(u64, @truncate((@as(u128, @as(u64, @bitCast(x))) * @as(u64, @bitCast(y))) >> 64))),
                .bit_and => x & y,
                .bit_or => x | y,
                .bit_xor => x ^ y,
                .eq => @intFromBool(x == y),
                .ne => @intFromBool(x != y),
                .ult => @intFromBool(@as(u64, @bitCast(x)) < @as(u64, @bitCast(y))),
                .uge => @intFromBool(@as(u64, @bitCast(x)) >= @as(u64, @bitCast(y))),
                .lt => @intFromBool(x < y),
                .le => @intFromBool(x <= y),
                .gt => @intFromBool(x > y),
                .ge => @intFromBool(x >= y),
                else => unreachable,
            };
            try testing.expectEqual(result ^ mask, run(x, y));
        }
    }
}

test "memory loop preserves inputs, loop-carried values and joined results" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    // Add a delta to every byte and return the original sum plus a seed.
    const f = fixture(4, 9, &.{
        .{ .op = .imm, .dst = 4, .value = 1 },
        .{ .op = .jump_zero, .a = 1, .target = 10 },
        .{ .op = .sub, .a = 1, .b = 4, .dst = 1 },
        .{ .op = .add, .a = 0, .b = 1, .dst = 5 },
        .{ .op = .load_byte, .a = 5, .dst = 6 },
        .{ .op = .add, .a = 6, .b = 2, .dst = 7 },
        .{ .op = .store_byte, .a = 5, .b = 7, .dst = 8 },
        .{ .op = .add, .a = 3, .b = 6, .dst = 3 },
        .{ .op = .add, .a = 3, .b = 8, .dst = 3 },
        .{ .op = .jump, .target = 1 },
        .{ .op = .ret, .a = 3 },
    });
    const code = try encode(testing.allocator, try Target.parse("native"), f);
    defer freeCode(code);
    const mem = try TestImage.executable(code.bytes);
    defer TestImage.release(mem);
    const run: *const fn ([*]u8, u64, i64, i64) callconv(.c) i64 = @ptrCast(mem.ptr);
    var bytes = [_]u8{ 9, 254, 5, 0, 8 };
    try testing.expectEqual(37, run(&bytes, 0, 2, 37));
    try testing.expectEqual(296, run(bytes[1..].ptr, 3, 2, 37));
    try testing.expectEqualSlices(u8, &.{ 9, 0, 7, 2, 8 }, &bytes);
}

test "memory kernel preserves copies of mutated arguments, quotient scratch and ignored slots" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const t = try Target.parse("native");
    const f = fixture(3, 12, &.{
        .{ .op = .copy, .a = 1, .dst = 3 },
        .{ .op = .load16, .a = 0, .dst = 4 },
        .{ .op = .add, .a = 1, .b = 4, .dst = 1 },
        .{ .op = .urem, .a = 1, .b = 2, .dst = 5 },
        .{ .op = .imm, .dst = 6, .value = 64 },
        .{ .op = .urem, .a = 3, .b = 6, .dst = 7 },
        .{ .op = .ctz, .a = 5, .dst = 8 },
        .{ .op = .ge, .a = 8, .b = 7, .dst = 9 },
        .{ .op = .jump_zero, .a = 9, .target = 11, .dst = 999 },
        .{ .op = .sub, .a = 8, .b = 7, .dst = 10 },
        .{ .op = .jump, .target = 12, .dst = 999 },
        .{ .op = .add, .a = 7, .b = 1, .dst = 10 },
        .{ .op = .store16, .a = 0, .b = 10, .dst = 11 },
        .{ .op = .ret, .a = 10, .dst = 999 },
    });
    const code = try encode(testing.allocator, t, f);
    defer freeCode(code);
    const mem = try TestImage.executable(code.bytes);
    defer TestImage.release(mem);
    const run: *const fn ([*]u8, u64, u64) callconv(.c) u64 = @ptrCast(mem.ptr);
    var bytes: [4]u8 align(4) = .{ 33, 0, 0, 77 };
    for ([_]u64{ 1, 2, 13, 1024, 0xffffffff }) |divisor| {
        for (0..1024) |n| {
            const value: u16 = @truncate(n * 107);
            std.mem.writeInt(u16, bytes[1..3], value, .little);
            const x = n + value;
            const zeros: u64 = @ctz(x % divisor);
            const expected = if (zeros >= n % 64) zeros - n % 64 else n % 64 + x;
            try testing.expectEqual(expected, run(bytes[1..].ptr, n, divisor));
            try testing.expectEqual(@as(u16, @truncate(expected)), std.mem.readInt(u16, bytes[1..3], .little));
            try testing.expect(bytes[0] == 33 and bytes[3] == 77);
        }
    }
}

test "register pressure falls back to a stack frame without losing live values" {
    var body: [32]ir.Inst = undefined;
    for (0..16) |idx| body[idx] = .{ .op = .load_byte, .a = 0, .dst = @intCast(idx + 1) };
    for (0..15) |idx| body[16 + idx] = .{ .op = .add, .a = 1, .b = @intCast(idx + 2), .dst = 1 };
    body[31] = .{ .op = .ret, .a = 1 };
    const f = fixture(1, 17, &body);
    var scratch = std.heap.ArenaAllocator.init(testing.allocator);
    defer scratch.deinit();
    try testing.expect(try @import("native_leaf.zig").planArm(scratch.allocator(), f) == null);
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const code = try encode(testing.allocator, try Target.parse("native"), f);
    defer freeCode(code);
    const mem = try TestImage.executable(code.bytes);
    defer TestImage.release(mem);
    const run: *const fn (*const u8) callconv(.c) u64 = @ptrCast(mem.ptr);
    const byte: u8 = 203;
    try testing.expectEqual(16 * 203, run(&byte));
}

// Independently compiled callee distinguishes every register and stack argument.
fn weighted(a: i64, b: i64, c: i64, d: i64, e: i64, f: i64, g: i64, h: i64, i: i64, j: i64, k: i64) callconv(.c) i64 {
    return a + 2 * b + 3 * c + 4 * d + 5 * e + 6 * f + 7 * g + 8 * h + 9 * i + 10 * j + 11 * k;
}

test "loop values survive repeated indirect calls with register and stack arguments" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const t = try Target.parse("native");
    const f = fixture(3, 9, &.{
        .{ .op = .imm, .dst = 3, .value = 1 },
        .{ .op = .imm, .dst = 4, .value = 0 },
        .{ .op = .jump_zero, .a = 1, .target = 10 },
        .{ .op = .add, .a = 1, .b = 2, .dst = 5 },
        .{ .op = .sub, .a = 1, .b = 2, .dst = 6 },
        .{ .op = .indirect, .a = 0, .args = &.{ 5, 6, 2, 5, 3, 6, 1, 5, 1, 6, 5 }, .dst = 7 },
        .{ .op = .add, .a = 7, .b = 6, .dst = 8 },
        .{ .op = .add, .a = 8, .b = 4, .dst = 4 },
        .{ .op = .sub, .a = 1, .b = 3, .dst = 1 },
        .{ .op = .jump, .target = 2 },
        .{ .op = .ret, .a = 4 },
    });
    const code = try encode(testing.allocator, t, f);
    defer freeCode(code);
    const mem = try TestImage.executable(code.bytes);
    defer TestImage.release(mem);
    const run: *const fn (*const @TypeOf(weighted), i64, i64) callconv(.c) i64 = @ptrCast(mem.ptr);
    for ([_]i64{ 0, -31, 57 }) |base| {
        var expected: i64 = 0;
        for (1..151) |n| {
            const i: i64 = @intCast(n);
            const x = i + base;
            const y = i - base;
            expected += weighted(x, y, base, x, 1, y, i, x, i, y, x) + y;
        }
        try testing.expectEqual(expected, run(&weighted, 150, base));
    }
}

test "execute recursive and external calls, stack arguments and backward branches" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const t = try Target.parse("native");
    const a = testing.allocator;
    const caller = fixture(11, 16, &.{
        .{ .op = .call, .symbol = "weighted", .args = &.{ 10, 9, 8, 7, 6, 5, 4, 3, 2, 1, 0 }, .dst = 11 },
        .{ .op = .call, .symbol = "factorial", .args = &.{5}, .dst = 12 },
        .{ .op = .add, .a = 11, .b = 12, .dst = 13 },
        .{ .op = .imm, .dst = 14, .value = 3 },
        .{ .op = .imm, .dst = 15, .value = 1 },
        .{ .op = .jump_zero, .a = 14, .target = 9 },
        .{ .op = .add, .a = 13, .b = 14, .dst = 13 },
        .{ .op = .sub, .a = 14, .b = 15, .dst = 14 },
        .{ .op = .jump, .target = 5 },
        .{ .op = .ret, .a = 13 },
    });
    var factorial = fixture(1, 3, &.{
        .{ .op = .imm, .value = 1, .dst = 1 },
        .{ .op = .le, .a = 0, .b = 1, .dst = 2 },
        .{ .op = .jump_zero, .a = 2, .target = 4 },
        .{ .op = .ret, .a = 1 },
        .{ .op = .sub, .a = 0, .b = 1, .dst = 2 },
        .{ .op = .call, .symbol = "factorial", .args = &.{2}, .dst = 2 },
        .{ .op = .mul, .a = 0, .b = 2, .dst = 2 },
        .{ .op = .ret, .a = 2 },
    });
    factorial.name = "factorial";
    const code = try encode(a, t, caller);
    defer freeCode(code);
    const recursive = try encode(a, t, factorial);
    defer freeCode(recursive);
    var b = Buffer{ .allocator = a };
    defer b.data.deinit(a);
    try b.emit(code.bytes);
    const fact = b.pos();
    try b.emit(recursive.bytes);
    const external = b.pos();
    if (t.arch == .aarch64) {
        try b.word(0x58000050); // ldr x16,.+8
        try b.word(0xd61f0200); // br x16
    } else try b.emit(&.{ 0x48, 0xb8 }); // movabs rax,addr
    try b.emit(&std.mem.toBytes(@as(u64, @intFromPtr(&weighted))));
    if (t.arch == .x86_64) try b.emit(&.{ 0xff, 0xe0 }); // jmp rax
    for ([_]ir.Code{ code, recursive }, [_]u32{ 0, fact }) |unit, base| {
        for (unit.relocs) |reloc| {
            const site = base + reloc.offset;
            const dst = if (std.mem.eql(u8, reloc.symbol, "factorial")) fact else external;
            const distance: i32 = @as(i32, @intCast(dst)) - @as(i32, @intCast(site));
            if (t.arch == .aarch64) {
                const disp: u32 = @bitCast(@divExact(distance, 4));
                std.mem.writeInt(u32, b.data.items[site..][0..4], 0x94000000 | (disp & 0x03ffffff), .little);
            } else std.mem.writeInt(i32, b.data.items[site..][0..4], distance - 4, .little);
        }
    }
    const mem = try TestImage.executable(b.data.items);
    defer TestImage.release(mem);
    const run: *const @TypeOf(weighted) = @ptrCast(mem.ptr);
    try testing.expectEqual(weighted(11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1) + 720 + 6, run(1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11));
}

test "conditional and unconditional branch range checks happen before narrowing" {
    var field = [_]u8{0} ** 4;
    std.mem.writeInt(u32, &field, 0x54000001, .little);
    try arm.patchShort(&field, 0, (1 << 20) - 4);
    try testing.expectEqual(@as(u32, 0x547fffe1), std.mem.readInt(u32, &field, .little));
    try testing.expectError(error.ShortBranchOutOfRange, arm.patchShort(&field, 0, 1 << 20));
    try arm.patch(&field, 0, (1 << 27) - 4);
    try testing.expectEqual(@as(u32, 0x15ffffff), std.mem.readInt(u32, &field, .little));
    try testing.expectError(error.BranchOutOfRange, arm.patch(&field, 0, 1 << 27));
    try x86.patch(&field, 0, (1 << 31) + 3);
    try testing.expectEqual(std.math.maxInt(i32), std.mem.readInt(i32, &field, .little));
    try testing.expectError(error.BranchOutOfRange, x86.patch(&field, 0, (1 << 31) + 4));
}

test "arm64 retries a conditional transfer beyond one MiB with a long branch" {
    const body = try testing.allocator.alloc(ir.Inst, 70002);
    defer testing.allocator.free(body);
    body[0] = .{ .op = .jump_zero, .a = 0, .target = @intCast(body.len - 1) };
    @memset(body[1 .. body.len - 1], .{ .op = .imm, .dst = 1, .value = 0x1234_5678_9abc_def0 });
    body[body.len - 1] = .{ .op = .ret, .a = 0 };
    const code = try encode(testing.allocator, try Target.parse("aarch64-linux-gnu"), fixture(1, 2, body));
    defer freeCode(code);
    var pos: usize = 0;
    while (pos + 8 <= 64) : (pos += 4) {
        if (std.mem.readInt(u32, code.bytes[pos..][0..4], .little) != 0xb5000040) continue;
        const branch = std.mem.readInt(u32, code.bytes[pos + 4 ..][0..4], .little);
        try testing.expectEqual(0x14000000, branch & 0xfc000000);
        const distance = (branch & 0x03ffffff) * 4;
        try testing.expect(distance >= 1 << 20);
        try testing.expectEqual(code.bytes.len - 16, pos + 4 + distance);
        return;
    }
    return error.ExpectedLongBranch;
}

fn allocationProbe(a: std.mem.Allocator) !void {
    var f = fixture(0, 0, &.{
        .{ .op = .call, .symbol = "external", .has_value = false },
        .{ .op = .jump, .target = 2 },
        .{ .op = .ret, .has_value = false, .a = 999 },
        .{ .op = .call, .symbol = "unreachable", .has_value = false },
    });
    f.returns_value = false;
    const code = try encode(a, try Target.parse("x86_64-windows-msvc"), f);
    defer a.free(code.bytes);
    defer a.free(code.relocs);
    // A caller with no arguments still provides the four Win64 home slots.
    try testing.expect(std.mem.indexOf(u8, code.bytes, &.{ 0x48, 0x81, 0xec, 32, 0, 0, 0 }) != null);
}

test "void calls, Win64 shadow space and allocator failures" {
    try testing.checkAllAllocationFailures(testing.allocator, allocationProbe, .{});
}

test "sibling branch requires identical incoming and outgoing words" {
    const alias = fixture(3, 4, &.{
        .{ .op = .call, .symbol = "target", .dst = 3, .args = &.{ 0, 1, 2 } },
        .{ .op = .ret, .a = 3 },
    });
    const swap = fixture(3, 4, &.{
        .{ .op = .call, .symbol = "target", .dst = 3, .args = &.{ 0, 2, 1 } },
        .{ .op = .ret, .a = 3 },
    });
    for ([_][]const u8{ "aarch64-macos", "aarch64-linux-gnu", "x86_64-windows-msvc", "x86_64-linux-gnu" }) |triple| {
        const target = try Target.parse(triple);
        const plain = try encode(testing.allocator, target, alias);
        defer freeCode(plain);
        try testing.expectEqual(1, plain.relocs.len);
        if (target.arch == .aarch64) {
            try testing.expectEqualSlices(u8, &.{ 0, 0, 0, 0x14 }, plain.bytes);
        } else {
            try testing.expectEqualSlices(u8, &.{ 0xe9, 0, 0, 0, 0 }, plain.bytes);
        }
        const shuffled = try encode(testing.allocator, target, swap);
        defer freeCode(shuffled);
        try testing.expect(shuffled.bytes.len > plain.bytes.len);
    }
}

test "execute power-of-two, shifted and logical constants without a frame on arm64" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const target = try Target.parse("native");
    const constants = [_]u64{ 1, 64, 1 << 20, 1 << 63, 0xc0, 0x8080808080808080, 0xffffffffffff0001, 0xffffffffffffffff };
    for ([_]ir.Op{ .add, .sub, .mul, .udiv, .urem, .word_shl, .word_shr, .bit_and, .bit_or, .bit_xor, .lt, .ult, .uge }) |op| {
        for (constants) |c| {
            const f = fixture(1, 3, &.{
                .{ .op = .imm, .dst = 1, .value = @bitCast(c) },
                .{ .op = op, .dst = 2, .a = 0, .b = 1 },
                .{ .op = .ret, .a = 2 },
            });
            const code = try encode(testing.allocator, target, f);
            defer freeCode(code);
            if (target.arch == .aarch64 and (op == .word_shl or op == .word_shr or
                (op == .mul or op == .udiv) and std.math.isPowerOfTwo(c)))
                try testing.expectEqual(8, code.bytes.len);
            const mem = try TestImage.executable(code.bytes);
            defer TestImage.release(mem);
            const run: *const fn (u64) callconv(.c) u64 = @ptrCast(mem.ptr);
            for (constants) |x| {
                const expected: u64 = switch (op) {
                    .add => x +% c,
                    .sub => x -% c,
                    .mul => x *% c,
                    .udiv => x / c,
                    .urem => x % c,
                    .word_shl => x << @truncate(c),
                    .word_shr => x >> @truncate(c),
                    .bit_and => x & c,
                    .bit_or => x | c,
                    .bit_xor => x ^ c,
                    .ult => @intFromBool(x < c),
                    .uge => @intFromBool(x >= c),
                    .lt => @intFromBool(@as(i64, @bitCast(x)) < @as(i64, @bitCast(c))),
                    else => unreachable,
                };
                try testing.expectEqual(expected, run(x));
            }
        }
    }
}

test "both x86-64 calling conventions preserve live values across implicit RDX operations" {
    if (comptime @import("builtin").cpu.arch != .x86_64 or !TestImage.supported()) return error.SkipZigTest;
    // Keep enough values live to require nonvolatile registers. The input
    // comes in RDX on Win64 and the factor in RDX on System V.
    var body: [35]ir.Inst = undefined;
    for (0..8) |idx| {
        const n: u32 = @intCast(4 + 3 * idx);
        body[3 * idx] = .{ .op = .imm, .dst = n, .value = @as(i64, @intCast(idx * 64)) - 256 };
        body[3 * idx + 1] = .{ .op = .add, .dst = n + 1, .a = 0, .b = n };
        body[3 * idx + 2] = .{ .op = .load_byte, .dst = n + 2, .a = n + 1 };
    }
    body[24] = .{ .op = .mul_high, .dst = 28, .a = 1, .b = 2 };
    body[25] = .{ .op = .urem, .dst = 29, .a = 28, .b = 3 };
    for (0..8) |i| body[26 + i] = .{ .op = .add, .dst = 29, .a = 29, .b = @intCast(27 - i * 3) };
    body[34] = .{ .op = .ret, .a = 29 };
    const f = fixture(4, 30, &body);
    inline for (.{ "x86_64-windows-gnu", "x86_64-linux-gnu" }) |triple| {
        const win = comptime std.mem.indexOf(u8, triple, "windows") != null;
        const t = try Target.parse(triple);
        var arena = std.heap.ArenaAllocator.init(testing.allocator);
        defer arena.deinit();
        try testing.expect(try @import("native_leaf.zig").Machine.select(t).plan(arena.allocator(), f) != null);
        const code = try encode(testing.allocator, t, f);
        defer freeCode(code);
        const mem = try TestImage.executable(code.bytes);
        defer TestImage.release(mem);
        const cc: std.builtin.CallingConvention = if (win) .{ .x86_64_win = .{} } else .{ .x86_64_sysv = .{} };
        const run: *const fn ([*]u8, u64, u64, u64) callconv(cc) u64 = @ptrCast(mem.ptr);
        var bytes: [512]u8 = undefined;
        for (&bytes, 0..) |*b, i| b.* = @truncate(i / 64 + 11);
        for ([_]u64{ 1, 9, 0x12345678, 0xffffffffffffffff }) |factor| {
            const value: u64 = 0xdeadbeef33445566;
            const high: u64 = @intCast((@as(u128, value) * factor) >> 64);
            try testing.expectEqual(high % 37 + 116, run(bytes[256..].ptr, value, factor, 37));
        }
    }
}

test "block fills repeat the low byte at any alignment" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const t = try Target.parse("native");
    for ([_]ir.Op{ .fill_block16, .fill_block32, .fill_block, .stream_fill_block }) |op| {
        const f = fixture(2, 3, &.{
            .{ .op = op, .a = 0, .b = 1, .dst = 2 },
            .{ .op = .ret, .a = 0 },
        });
        const code = try encode(testing.allocator, t, f);
        defer freeCode(code);
        const mem = try TestImage.executable(code.bytes);
        defer TestImage.release(mem);
        const run: *const fn ([*]u8, i64) callconv(.c) [*]u8 = @ptrCast(mem.ptr);
        for (1..65) |offset| {
            var actual = [_]u8{0x5a} ** 129;
            var expected = actual;
            @memset(expected[offset..][0..op.blockBytes()], 0x81);
            try testing.expectEqual(actual[offset..].ptr, run(actual[offset..].ptr, -127));
            try testing.expectEqualSlices(u8, &expected, &actual);
        }
    }
}

test "block moves snapshot the complete source for every overlap" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const t = try Target.parse("native");
    for ([_]ir.Op{ .move_block32, .move_block, .stream_block }) |op| {
        const f = fixture(2, 3, &.{
            .{ .op = op, .a = 0, .b = 1, .dst = 2 },
            .{ .op = .ret, .a = 0 },
        });
        const code = try encode(testing.allocator, t, f);
        defer freeCode(code);
        const mem = try TestImage.executable(code.bytes);
        defer TestImage.release(mem);
        const run: *const fn ([*]u8, [*]u8) callconv(.c) [*]u8 = @ptrCast(mem.ptr);
        const n: usize = if (op == .move_block32) 32 else 64;
        var initial: [200]u8 = undefined;
        for (&initial, 0..) |*b, i| b.* = @truncate(47 * i);
        for (0..2 * n + 1) |i| {
            const dst = i + 1;
            const src = n + 1;
            var actual = initial;
            var expected = initial;
            @memcpy(expected[dst..][0..n], initial[src..][0..n]);
            try testing.expectEqual(actual[dst..].ptr, run(actual[dst..].ptr, actual[src..].ptr));
            try testing.expectEqualSlices(u8, &expected, &actual);
        }
    }
}

test "first differing word preserves address order across vector lanes" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const t = try Target.parse("native");
    const f = fixture(2, 3, &.{
        .{ .op = .first_different_word, .a = 0, .b = 1, .dst = 2 },
        .{ .op = .ret, .a = 2 },
    });
    const code = try encode(testing.allocator, t, f);
    defer freeCode(code);
    const mem = try TestImage.executable(code.bytes);
    defer TestImage.release(mem);
    const run: *const fn ([*]const u8, [*]const u8) callconv(.c) i64 = @ptrCast(mem.ptr);
    const x: [96]u8 = @splat(0x81);
    for (0..16) |skew| {
        for (0..65) |first| {
            var y = x;
            y[skew + first] ^= @as(u8, 1) << @truncate(first);
            y[skew + first + 1] = 255;
            try testing.expectEqual(@as(i64, @intCast(first & 120)), run(x[1..].ptr, y[skew..].ptr));
        }
    }
}

test "a negated SIMD comparison branches on the first differing byte" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const t = try Target.parse("native");
    for ([_]ir.Op{ .equal16, .equal_block }) |op| {
        const f = fixture(2, 6, &.{
            .{ .op = op, .a = 0, .b = 1, .dst = 2 },
            .{ .op = .imm, .dst = 3, .value = 0 },
            .{ .op = .eq, .dst = 4, .a = 2, .b = 3 },
            .{ .op = .jump_zero, .a = 4, .target = 6 },
            .{ .op = .imm, .dst = 5, .value = -1 },
            .{ .op = .ret, .a = 5 },
            .{ .op = .ret, .a = 3 },
        });
        const code = try encode(testing.allocator, t, f);
        defer freeCode(code);
        const mem = try TestImage.executable(code.bytes);
        defer TestImage.release(mem);
        const run: *const fn ([*]u8, [*]u8) callconv(.c) i64 = @ptrCast(mem.ptr);
        var x: [67]u8 = @splat(81);
        var y = x;
        for (0..65) |pos| {
            y[2 + pos] ^= 1;
            const limit: usize = if (op == .equal16) 16 else 64;
            try testing.expectEqual(@as(i64, if (pos < limit) -1 else 0), run(x[1..].ptr, y[2..].ptr));
            y[2 + pos] ^= 1;
        }
    }
}

test "AArch64 pairs ordinary words at negative offsets and preserves overlapping unaligned copies" {
    const f = fixture(2, 13, &.{
        .{ .op = .imm, .dst = 2, .value = 16 },
        .{ .op = .imm, .dst = 3, .value = 8 },
        .{ .op = .sub, .a = 1, .b = 2, .dst = 4 },
        .{ .op = .load_word, .a = 4, .dst = 5 },
        .{ .op = .sub, .a = 1, .b = 3, .dst = 6 },
        .{ .op = .load_word, .a = 6, .dst = 7 },
        .{ .op = .bit_xor, .a = 5, .b = 7, .dst = 8 },
        .{ .op = .sub, .a = 0, .b = 2, .dst = 9 },
        .{ .op = .store_word, .a = 9, .b = 8, .dst = 10 },
        .{ .op = .sub, .a = 0, .b = 3, .dst = 11 },
        .{ .op = .store_word, .a = 11, .b = 7, .dst = 12 },
        .{ .op = .ret, .a = 8 },
    });
    const arm_code = try encode(testing.allocator, try Target.parse("aarch64-linux-gnu"), f);
    defer freeCode(arm_code);
    // LDP and STP with a signed word displacement of -2.
    try testing.expectEqual(0xa97f0000, std.mem.readInt(u32, arm_code.bytes[0..4], .little) & 0xffff8000);
    try testing.expectEqual(0xa93f0000, std.mem.readInt(u32, arm_code.bytes[8..12], .little) & 0xffff8000);
    if (comptime !TestImage.supported()) return;
    const code = try encode(testing.allocator, try Target.parse("native"), f);
    defer freeCode(code);
    const mem = try TestImage.executable(code.bytes);
    defer TestImage.release(mem);
    const run: *const fn ([*]u8, [*]u8) callconv(.c) u64 = @ptrCast(mem.ptr);
    for (0..33) |offset| {
        var bytes: [49]u8 = undefined;
        for (&bytes, 0..) |*b, n| b.* = @truncate(n * 137);
        var expected = bytes;
        const result = std.mem.readInt(u64, bytes[15..23], .little) ^ std.mem.readInt(u64, bytes[23..31], .little);
        std.mem.writeInt(u64, expected[offset..][0..8], result, .little);
        @memcpy(expected[offset + 8 ..][0..8], bytes[23..31]);
        try testing.expectEqual(result, run(bytes[offset + 16 ..].ptr, bytes[31..].ptr));
        try testing.expectEqualSlices(u8, &expected, &bytes);
    }
}

test "word pairing respects a branch into the second store and a live store result" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    for ([_]bool{ true, false }) |conditional| {
        const f = fixture(4, 8, &.{
            .{ .op = .imm, .dst = 4, .value = 8 },
            .{ .op = .jump_zero, .a = 3, .target = if (conditional) 3 else 2 },
            .{ .op = .store_word, .a = 0, .b = 1, .dst = 5 },
            .{ .op = .add, .a = 0, .b = 4, .dst = 6 },
            .{ .op = .store_word, .a = 6, .b = 2, .dst = 7 },
            .{ .op = .ret, .a = if (conditional) 2 else 7 },
        });
        const code = try encode(testing.allocator, try Target.parse("native"), f);
        defer freeCode(code);
        const mem = try TestImage.executable(code.bytes);
        defer TestImage.release(mem);
        const run: *const fn ([*]u64, u64, u64, u64) callconv(.c) u64 = @ptrCast(mem.ptr);
        var data = [_]u64{ 11, 22 };
        try testing.expectEqual(@as(u64, if (conditional) 44 else 0), run(&data, 33, 44, 0));
        try testing.expectEqualSlices(u64, &.{ if (conditional) 11 else 33, 44 }, &data);
        try testing.expectEqual(@as(u64, if (conditional) 66 else 0), run(&data, 55, 66, 1));
        try testing.expectEqualSlices(u64, &.{ 55, 66 }, &data);
    }
}

test "AArch64 leaf returns directly when a jump only leads to ret" {
    const code = try encode(testing.allocator, try Target.parse("aarch64-linux-gnu"), fixture(3, 3, &.{
        .{ .op = .jump_zero, .a = 2, .target = 2 },
        .{ .op = .jump, .target = 3 },
        .{ .op = .ret, .a = 1 },
        .{ .op = .ret, .a = 0 },
    }));
    defer freeCode(code);
    try testing.expectEqual(0xd65f03c0, std.mem.readInt(u32, code.bytes[4..8], .little));
    try testing.expectEqual(0xaa0103e0, std.mem.readInt(u32, code.bytes[8..12], .little));
}

test "adjacent loads remain ahead of overlapping stores after vectorization" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const t = try Target.parse("native");
    const f = fixture(2, 13, &.{
        .{ .op = .imm, .dst = 2, .value = 8 },
        .{ .op = .load_word, .a = 1, .dst = 3 },
        .{ .op = .add, .a = 1, .b = 2, .dst = 4 },
        .{ .op = .load_word, .a = 4, .dst = 5 },
        .{ .op = .imm, .dst = 6, .value = 16 },
        .{ .op = .add, .a = 1, .b = 6, .dst = 7 },
        .{ .op = .load_word, .a = 7, .dst = 8 },
        .{ .op = .store_word, .a = 0, .b = 3, .dst = 9 },
        .{ .op = .add, .a = 0, .b = 2, .dst = 10 },
        .{ .op = .store_word, .a = 10, .b = 5, .dst = 11 },
        .{ .op = .add, .a = 0, .b = 6, .dst = 12 },
        .{ .op = .store_word, .a = 12, .b = 8, .dst = 9 },
        .{ .op = .ret, .a = 0 },
    });
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const p = (try @import("native_leaf.zig").Machine.select(t).plan(arena.allocator(), f)).?;
    try testing.expect(p.vector(p.body[1]) != null);
    const code = try encode(testing.allocator, t, f);
    defer freeCode(code);
    const mem = try TestImage.executable(code.bytes);
    defer TestImage.release(mem);
    const run: *const fn ([*]u8, [*]u8) callconv(.c) [*]u8 = @ptrCast(mem.ptr);
    for (0..25) |offset| {
        var bytes: [64]u8 = undefined;
        for (&bytes, 0..) |*b, n| b.* = @truncate(n * 43);
        var expected = bytes;
        @memmove(expected[offset..][0..24], expected[12..36]);
        try testing.expectEqual(bytes[offset..].ptr, run(bytes[offset..].ptr, bytes[12..].ptr));
        try testing.expectEqualSlices(u8, &expected, &bytes);
    }
}

test "a dead assignment to an argument cannot overwrite a different live value" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const f = fixture(2, 4, &.{
        .{ .op = .imm, .dst = 2, .value = 41 },
        .{ .op = .add, .a = 1, .b = 2, .dst = 3 },
        .{ .op = .sub, .a = 1, .b = 2, .dst = 0 },
        .{ .op = .ret, .a = 3 },
    });
    const code = try encode(testing.allocator, try Target.parse("native"), f);
    defer freeCode(code);
    const mem = try TestImage.executable(code.bytes);
    defer TestImage.release(mem);
    const run: *const fn (i64, i64) callconv(.c) i64 = @ptrCast(mem.ptr);
    try testing.expectEqual(42, run(-19, 1));
}
