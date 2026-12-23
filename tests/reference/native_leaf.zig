//! Register allocation for bounded, call-free integer functions. Each value
//! stays in one register throughout the function, including loop
//! back edges. Fall back to the stack encoder if a spill would be needed.
const std = @import("std");
const ir = @import("native_ir.zig");
const A = std.mem.Allocator;

pub const Slot = struct {
    writes: u32 = 0,
    reads: u32 = 0,
    source: u32,
    defined: bool = false,
    literal: ?u64 = null,
    reg: ?u5 = null,
    vector: ?u5 = null,
};

pub const Plan = struct {
    body: []ir.Inst,
    values: []Slot,
    targets: []bool,

    fn read(self: Plan, slot: *u32) void {
        slot.* = self.values[slot.*].source;
        self.values[slot.*].reads += 1;
    }

    pub const FlagUse = struct { branch: usize, invert: bool = false };

    // Keep a comparison in flags through the common "if not predicate"
    // sequence. No other edge may enter between the producer and the test.
    pub fn flagUse(self: Plan, pc: usize) ?FlagUse {
        const result = self.body[pc].dst;
        const slot = self.values[result];
        if (slot.reads != 1 or slot.writes != 1 or pc + 1 >= self.body.len or self.targets[pc + 1]) return null;
        const next = self.body[pc + 1];
        if (next.op == .jump_zero and next.a == result) return .{ .branch = pc + 1 };
        if (next.op != .imm or next.value != 0 or self.values[next.dst].literal == null or pc + 3 >= self.body.len) return null;
        if (self.targets[pc + 2] or self.targets[pc + 3]) return null;
        const test_op = self.body[pc + 2];
        if (test_op.op != .eq or test_op.a != result or test_op.b != next.dst) return null;
        const flag = self.values[test_op.dst];
        const branch = self.body[pc + 3];
        if (flag.writes != 1 or flag.reads != 1 or branch.op != .jump_zero or branch.a != test_op.dst) return null;
        return .{ .branch = pc + 3, .invert = true };
    }

    fn constant(self: Plan, i: ir.Inst) ?u64 {
        const x = self.values[i.a].literal orelse return null;
        const y = if (i.op.unary()) 0 else self.values[i.b].literal orelse return null;
        return switch (i.op) {
            .add => x +% y,
            .sub => x -% y,
            .mul => x *% y,
            .mul_high => @intCast((@as(u128, x) * y) >> 64),
            .bit_and => x & y,
            .bit_or => x | y,
            .bit_xor => x ^ y,
            .word_shl => x << @truncate(y),
            .word_shr => x >> @truncate(y),
            .clz => @clz(x),
            .ctz => @ctz(x),
            .eq => @intFromBool(x == y),
            .ne => @intFromBool(x != y),
            else => null,
        };
    }

    // A single-use address just before a load or store can use the
    // instruction's displacement instead of a separate register. Both
    // x86-64 and AArch64 support unscaled offsets in this interval.
    fn foldAddresses(self: Plan) void {
        for (self.body, 0..) |*i, pc| {
            switch (i.op) {
                .load_byte, .load16, .load32, .load_word, .store_byte, .store16, .store32, .store_word => i.value = 0,
                else => continue,
            }
            if (pc == 0 or self.targets[pc]) continue;
            const addr = &self.body[pc - 1];
            if ((addr.op != .add and addr.op != .sub) or addr.dst != i.a) continue;
            const slot = &self.values[i.a];
            if (slot.reads != 1 or slot.writes != 1) continue;
            const amount: i64 = @bitCast(self.values[addr.b].literal orelse continue);
            const delta = if (addr.op == .sub) -%amount else amount;
            if (delta < -256 or delta > 255) continue;
            i.a = addr.a;
            i.value = delta;
            slot.reads = 0;
            self.values[addr.b].reads -= 1;
            addr.* = .{ .op = .jump, .target = @intCast(pc) };
        }
    }

    // Copies and static offsets erased by simplify/foldAddresses leave
    // empty instructions. Never step over a branch destination.
    pub fn adjacent(self: Plan, pc: usize) ?usize {
        var next = pc + 1;
        while (next < self.body.len and next - pc <= 6 and !self.targets[next]) : (next += 1) {
            const i = self.body[next];
            if (i.op == .jump and i.target == next + 1) continue;
            if (i.op == .imm and self.values[i.dst].literal != null) continue;
            const prev = self.body[pc];
            if (i.op != prev.op or i.a != prev.a or i.value != prev.value + 8) return null;
            return next;
        }
        return null;
    }

    // Replace two adjacent ordinary word loads and their two adjacent
    // single-use stores by one vector load and store. Keep both at their
    // original positions: moving a store up to a load would break memmove.
    fn vectorCopies(self: Plan) void {
        var available = [_]usize{0} ** 4;
        for (self.body, 0..) |load, pc| {
            if (load.op != .load_word) continue;
            const second = self.adjacent(pc) orelse continue;
            const lo = &self.values[load.dst];
            const hi = &self.values[self.body[second].dst];
            if (lo.reads != 1 or hi.reads != 1 or lo.writes != 1 or hi.writes != 1) continue;
            // Reserve a volatile vector only within a straight-line span
            // containing no other SIMD operation, branch, or call.
            var pos = second + 1;
            while (pos < self.body.len and pos - pc <= 96 and !self.targets[pos]) : (pos += 1) {
                const store = self.body[pos];
                switch (store.op) {
                    .load_word, .imm, .add, .sub, .copy => continue,
                    .jump => if (store.target == pos + 1) continue else break,
                    .store_word => if (store.b != load.dst) continue,
                    else => break,
                }
                const last = self.adjacent(pos) orelse break;
                const upper = self.body[last];
                if (upper.b != self.body[second].dst or self.values[store.dst].reads != 0 or self.values[upper.dst].reads != 0) break;
                for (&available, 0..) |*free, index| {
                    if (free.* > pc) continue;
                    free.* = last + 1;
                    lo.vector = @intCast(index);
                    hi.reads = 0;
                    self.values[load.a].reads -= 1;
                    self.values[store.a].reads -= 1;
                    self.body[second] = .{ .op = .jump, .target = @intCast(second + 1) };
                    self.body[last] = .{ .op = .jump, .target = @intCast(last + 1) };
                    break;
                }
                break;
            }
        }
    }

    pub fn vector(self: Plan, i: ir.Inst) ?u5 {
        return switch (i.op) {
            .load_word => self.values[i.dst].vector,
            .store_word => self.values[i.b].vector,
            else => null,
        };
    }

    // Expanded returns can leave a chain of jumps. Bound the search to
    // preserve cycles and keep compilation linear in the size of the body.
    fn threadBranches(self: Plan) void {
        @memset(self.targets, false);
        for (self.body, 0..) |*i, pc| {
            if (i.op != .jump and i.op != .jump_zero) continue;
            if (i.target == pc + 1) continue;
            for (0..32) |_| {
                const next = self.body[i.target];
                if (next.op != .jump or next.target == i.target) break;
                i.target = next.target;
            }
            self.targets[i.target] = true;
        }
    }

    // An expanded call in tail position often assigns its result only to
    // jump to the caller's return. No other predecessor may use this jump.
    fn tailReturns(self: Plan) void {
        @memset(self.targets, false);
        for (self.body) |i| {
            if (i.op == .jump or i.op == .jump_zero) self.targets[i.target] = true;
        }
        for (self.body, 0..) |*i, pc| {
            if (i.op != .jump or pc == 0 or self.targets[pc]) continue;
            const ret = self.body[i.target];
            const copy = &self.body[pc - 1];
            if (ret.op != .ret or !ret.has_value or copy.op != .copy or copy.dst != ret.a) continue;
            i.* = .{ .op = .ret, .a = copy.a };
            copy.* = .{ .op = .jump, .target = @intCast(pc) };
        }
    }

    // Propagate only immutable copies. Reassigning an argument or mutable
    // local must not affect the value of an earlier copy.
    fn simplify(self: Plan, params: u32) void {
        for (self.values, 0..) |*v, n| v.* = .{ .source = @intCast(n), .writes = @intFromBool(n < params) };
        for (self.values[0..params]) |*v| v.defined = true;
        @memset(self.targets, false);
        for (self.body) |i| switch (i.op) {
            .jump, .jump_zero => self.targets[i.target] = true,
            .ret => {},
            else => self.values[i.dst].writes += 1,
        };
        for (self.body, 0..) |*i, pc| {
            const dst = switch (i.op) {
                .ret, .jump, .jump_zero => undefined,
                else => &self.values[i.dst],
            };
            switch (i.op) {
                .jump => continue,
                .ret => {
                    if (i.has_value) self.read(&i.a);
                    continue;
                },
                .jump_zero => {
                    self.read(&i.a);
                    continue;
                },
                .imm => {
                    if (dst.writes == 1) dst.literal = @bitCast(i.value);
                },
                .copy => {
                    if (dst.writes == 1 and dst.reads == 0 and self.values[i.a].defined and self.values[i.a].writes == 1) {
                        dst.source = self.values[i.a].source;
                        i.* = .{ .op = .jump, .target = @intCast(pc + 1) };
                    } else self.read(&i.a);
                },
                else => {
                    self.read(&i.a);
                    if (!i.op.unary()) self.read(&i.b);
                    if (dst.writes == 1) {
                        if (self.constant(i.*)) |literal| {
                            self.values[i.a].reads -= 1;
                            if (!i.op.unary()) self.values[i.b].reads -= 1;
                            dst.literal = literal;
                            i.* = .{ .op = .imm, .value = @bitCast(literal), .dst = i.dst };
                        }
                    }
                },
            }
            dst.defined = true;
        }
    }

    fn set(self: Plan, bits: []u64, index: u32) void {
        if (self.values[index].literal == null and self.values[index].vector == null) bits[index / 64] |= @as(u64, 1) << @truncate(index);
    }

    // A definition can share a register with an operand at its final use.
    // Compute live-in sets to a fixed point first, then add interference
    // edges between each definition and all values live after it.
    fn color(self: Plan, a: A, registers: []const u5) !bool {
        const words = (self.values.len + 63) / 64;
        const live = try a.alloc(u64, (self.body.len + 1) * words);
        defer a.free(live);
        @memset(live, 0);
        var changed = true;
        var passes: usize = 0;
        while (changed) {
            if (passes == 16) return false;
            passes += 1;
            changed = false;
            var pc = self.body.len;
            while (pc > 0) {
                pc -= 1;
                const i = self.body[pc];
                const before = live[pc * words ..][0..words];
                var scratch: [max_slots / 64]u64 = undefined;
                const bits = scratch[0..words];
                if (i.op == .ret or i.op == .jump) @memset(bits, 0) else @memcpy(bits, live[(pc + 1) * words ..][0..words]);
                switch (i.op) {
                    .jump, .jump_zero => {
                        for (bits, live[i.target * words ..][0..words]) |*w, t| w.* |= t;
                        if (i.op == .jump_zero) self.set(bits, i.a);
                    },
                    .ret => if (i.has_value) self.set(bits, i.a),
                    else => {
                        bits[i.dst / 64] &= ~(@as(u64, 1) << @truncate(i.dst));
                        if (i.op != .imm) {
                            self.set(bits, i.a);
                            if (!i.op.unary()) self.set(bits, i.b);
                        }
                    },
                }
                if (!std.mem.eql(u64, before, bits)) {
                    @memcpy(before, bits);
                    changed = true;
                }
            }
        }
        const edges = try a.alloc(u64, self.values.len * words);
        defer a.free(edges);
        @memset(edges, 0);
        for (self.body, 0..) |i, pc| {
            if (i.op == .jump or i.op == .jump_zero or i.op == .ret) continue;
            if (self.values[i.dst].reads == 0 or self.values[i.dst].literal != null or self.values[i.dst].vector != null) continue;
            for (live[(pc + 1) * words ..][0..words], 0..) |mask, n| {
                edges[i.dst * words + n] |= mask;
                var rest = mask;
                while (rest != 0) : (rest &= rest - 1) {
                    const other = n * 64 + @ctz(rest);
                    edges[other * words + i.dst / 64] |= @as(u64, 1) << @truncate(i.dst);
                }
            }
        }
        for (self.values, 0..) |*v, index| {
            if (v.reg != null or v.reads == 0 or v.literal != null or v.vector != null) continue;
            var used: u32 = 0;
            for (edges[index * words ..][0..words], 0..) |mask, n| {
                var rest = mask;
                while (rest != 0) : (rest &= rest - 1) {
                    if (self.values[n * 64 + @ctz(rest)].reg) |r| used |= @as(u32, 1) << r;
                }
            }
            for (registers) |r| {
                if (used & (@as(u32, 1) << r) != 0) continue;
                v.reg = r;
                break;
            } else return false;
        }
        return true;
    }
};

pub const max_slots = 2048;
pub const max_code = 4096;
pub const arm_args = [_]u5{ 0, 1, 2, 3, 4, 5, 6, 7 };

pub const Machine = enum {
    none,
    arm64,
    sysv,
    win64,

    pub fn select(target: @import("link_target.zig").Target) Machine {
        return switch (target.arch) {
            .aarch64 => .arm64,
            .x86_64 => if (target.os == .windows) .win64 else .sysv,
            else => .none,
        };
    }

    pub fn plan(machine: Machine, a: A, f: ir.Function) !?Plan {
        if (machine == .none) return null;
        if (machine == .arm64) return planArm(a, f);
        // Keep RAX and RCX for arithmetic, variable shifts and SSE2. When
        // RDX is implicit in an operation it cannot hold a live argument.
        const win = machine == .win64;
        const args: []const u5 = if (win) &.{ 10, 2, 8, 9 } else &.{ 7, 6, 2, 11, 8, 9 };
        const regs: []const u5 = if (win)
            &.{ 10, 2, 8, 9, 11, 6, 7, 3, 12, 13, 14, 15, 5 }
        else
            &.{ 7, 6, 2, 11, 8, 9, 10, 3, 12, 13, 14, 15, 5 };
        return allocate(a, f, machine, args, regs);
    }
};

pub fn pow2Shift(value: u64) ?u6 {
    if (value == 0 or !std.math.isPowerOfTwo(value)) return null;
    return @intCast(@ctz(value));
}

fn usesHigh(p: Plan) bool {
    for (p.body) |i| switch (i.op) {
        .mul_high, .idiv, .irem => return true,
        .udiv, .urem => {
            const divisor = p.values[i.b].literal orelse return true;
            if ((pow2Shift(divisor) orelse return true) > 31) return true;
        },
        else => {},
    };
    return false;
}

pub fn planArm(a: A, f: ir.Function) !?Plan {
    const regs = [_]u5{ 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14 };
    return allocate(a, f, .arm64, &arm_args, &regs);
}

/// All allocations belong to the per-function scratch arena. The caller
/// has already validated slot numbers, branch destinations and signatures.
fn allocate(a: A, f: ir.Function, machine: Machine, args: []const u5, registers: []const u5) !?Plan {
    if (f.params > args.len or f.slots == 0 or f.slots > max_slots or f.body.len > max_code) return null;
    for (f.body) |i| {
        if (i.op == .call or i.op == .indirect or i.op == .atomic or i.op == .addr or i.op == .literal or i.op == .literal_table or i.op.floating() != null) return null;
    }
    const p: Plan = .{
        .body = try a.dupe(ir.Inst, f.body),
        .values = try a.alloc(Slot, f.slots),
        .targets = try a.alloc(bool, f.body.len + 1),
    };
    p.tailReturns();
    p.simplify(f.params);
    p.foldAddresses();
    p.vectorCopies();
    p.threadBranches();
    const reserve_high = machine != .arm64 and usesHigh(p);
    for (args[0..f.params], p.values[0..f.params]) |reg, *v| {
        if (v.reads == 0) continue;
        v.reg = if (reserve_high and reg == 2) (if (machine == .sysv) 10 else 11) else reg;
    }
    var pool: [16]u5 = undefined;
    var count: usize = 0;
    for (registers) |reg| {
        if (reserve_high and reg == 2) continue;
        pool[count] = reg;
        count += 1;
    }
    if (!try p.color(a, pool[0..count])) return null;
    return p;
}
