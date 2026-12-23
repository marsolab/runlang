//! Android 32-bit instruction selection. Each slot stores a low/high word pair.
//! Symbols in the result borrow their IR strings. The caller owns bytes and relocs.
const std = @import("std");
const ir = @import("native_ir.zig");
const Target = @import("link_target.zig").Target;
const Arm = @import("native_arm32.zig");
const X86 = @import("native_i386.zig");

pub const probe_interval: u32 = 4096;
const Fixup = struct { offset: u32, target: u32 };

pub const Emitter = struct {
    a: std.mem.Allocator,
    code: std.ArrayList(u8) = .empty,
    relocs: std.ArrayList(ir.Reloc) = .empty,
    branches: std.ArrayList(Fixup) = .empty,
    arm_vfp: bool = false,

    pub fn offset(e: *Emitter) u32 {
        return @intCast(e.code.items.len);
    }

    pub fn emit(e: *Emitter, bytes: []const u8) !void {
        if (bytes.len > std.math.maxInt(u32) - e.code.items.len) return error.CodeTooLarge;
        try e.code.appendSlice(e.a, bytes);
    }

    pub fn word(e: *Emitter, value: u32) !void {
        var bytes: [4]u8 = undefined;
        std.mem.writeInt(u32, &bytes, value, .little);
        try e.emit(&bytes);
    }

    pub fn branch(e: *Emitter, target: u32) !void {
        try e.branches.append(e.a, .{ .offset = e.offset(), .target = target });
    }

    pub fn address(e: *Emitter, arch: std.Target.Cpu.Arch, symbol: []const u8) !void {
        try e.relocs.append(e.a, .{ .kind = .address, .offset = e.offset(), .symbol = symbol });
        try e.emit(@import("native_address.zig").template(arch));
    }

    pub fn call(e: *Emitter, symbol: []const u8) !void {
        try e.relocs.append(e.a, .{ .offset = e.offset(), .symbol = symbol });
    }
};

pub fn encode(a: std.mem.Allocator, target: Target, f: ir.Function) !ir.Code {
    if (target.os != .linux or !target.abi.isAndroid()) return error.UnsupportedTarget;
    return switch (target.arch) {
        .arm => encodeFor(Arm, a, f),
        .x86 => if (target.abi == .android) encodeFor(X86, a, f) else error.UnsupportedTarget,
        else => error.UnsupportedTarget,
    };
}

fn checkSlot(f: ir.Function, slot: u32) !void {
    if (slot >= f.slots) return error.InvalidSlot;
}

fn validSymbol(name: []const u8) bool {
    return name.len != 0 and std.mem.indexOfScalar(u8, name, 0) == null;
}

fn encodeFor(comptime Cpu: type, a: std.mem.Allocator, f: ir.Function) !ir.Code {
    if (!validSymbol(f.name)) return error.InvalidSymbol;
    if (f.params > f.slots) return error.InvalidParameterCount;
    if (f.body.len == 0) return error.MissingReturn;
    if (f.body.len > std.math.maxInt(u32)) return error.CodeTooLarge;
    var arguments: usize = 0;
    var extra: u32 = 0;
    for (f.body) |i| {
        if (isDivision(i.op)) extra = @max(extra, division_slots);
        if (i.op == .mul_high) extra = @max(extra, ir.product_slots);
        switch (i.op) {
            .imm => try checkSlot(f, i.dst),
            .literal, .literal_table => return error.UnsupportedLiteralTarget,
            .atomic => return error.UnsupportedAtomicTarget,
            .addr => {
                if (!validSymbol(i.symbol)) return error.InvalidSymbol;
                try checkSlot(f, i.dst);
            },
            .copy, .ftos, .stof, .clz, .ctz, .load_byte, .load16, .load32, .load_word => {
                try checkSlot(f, i.a);
                try checkSlot(f, i.dst);
            },
            .jump, .jump_zero => {
                if (i.target >= f.body.len) return error.InvalidBranchTarget;
                if (i.op == .jump_zero) try checkSlot(f, i.a);
            },
            .call, .indirect => {
                if (i.op == .indirect) {
                    try checkSlot(f, i.a);
                } else {
                    if (!validSymbol(i.symbol)) return error.InvalidSymbol;
                    if (std.mem.eql(u8, i.symbol, f.name) and
                        (i.args.len != f.params or (i.has_value and !f.returns_value))) return error.InvalidRecursiveCall;
                }
                if (i.has_value) try checkSlot(f, i.dst);
                arguments = @max(arguments, i.args.len);
                for (i.args) |slot| try checkSlot(f, slot);
            },
            .ret => {
                if (i.has_value != f.returns_value) return error.ReturnTypeMismatch;
                if (i.has_value) try checkSlot(f, i.a);
            },
            else => {
                try checkSlot(f, i.dst);
                try checkSlot(f, i.a);
                try checkSlot(f, i.b);
            },
        }
    }
    try checkTermination(a, f.body);

    const argc = std.math.cast(u32, arguments) orelse return error.FrameTooLarge;
    const slots = std.math.add(u32, f.slots, extra) catch return error.FrameTooLarge;
    const frame = try Cpu.frameSize(slots, argc);
    var e: Emitter = .{ .a = a };
    defer e.code.deinit(a);
    defer e.relocs.deinit(a);
    defer e.branches.deinit(a);
    const starts = try a.alloc(u32, f.body.len);
    defer a.free(starts);
    try Cpu.prologue(&e, frame, f.params);
    for (f.body, starts) |i, *start| {
        start.* = e.offset();
        if (isDivision(i.op)) {
            try divide(Cpu, &e, i, f.slots);
        } else if (i.op == .mul_high) {
            for (ir.highProduct(i, f.slots)) |part| try Cpu.instruction(&e, part);
        } else try Cpu.instruction(&e, i);
    }
    for (e.branches.items) |fix| {
        try Cpu.patch(e.code.items, fix.offset, starts[fix.target]);
    }
    const bytes = try e.code.toOwnedSlice(a);
    errdefer a.free(bytes);
    return .{
        .name = f.name,
        .public = f.public,
        .bytes = bytes,
        .relocs = try e.relocs.toOwnedSlice(a),
        .arm_vfp = e.arm_vfp,
    };
}

fn isDivision(op: ir.Op) bool {
    return switch (op) {
        .idiv, .irem, .udiv, .urem => true,
        else => false,
    };
}

// ARMv7 and i386 have no 64-by-64 division instruction. Reuse their paired
// word operations for restoring division. Scratch slots are shared across
// all divisions in a function, including when dst aliases either operand.
const division_slots = 10;
fn divide(comptime Cpu: type, e: *Emitter, i: ir.Inst, base: u32) !void {
    const emit = Cpu.instruction;
    const zero = base;
    const one = base + 1;
    const bias = base + 2;
    const q = base + 3;
    const d = base + 4;
    const r = base + 5;
    const count = base + 6;
    const sign = base + 7;
    const tmp = base + 8;
    const biased_d = base + 9;
    const signed = i.op == .idiv or i.op == .irem;
    const result = if (i.op == .irem or i.op == .urem) r else q;

    try emit(e, .{ .op = .imm, .dst = zero });
    try emit(e, .{ .op = .imm, .dst = one, .value = 1 });
    try emit(e, .{ .op = .imm, .dst = bias, .value = std.math.minInt(i64) });
    try emit(e, .{ .op = .imm, .dst = count, .value = 64 });
    try emit(e, .{ .op = .imm, .dst = r });

    // Patch local branches here, outside the enclosing function's IR labels.
    try emit(e, .{ .op = .eq, .dst = tmp, .a = i.b, .b = zero });
    try emit(e, .{ .op = .jump_zero, .a = tmp });
    const nonzero = e.branches.pop().?.offset;
    if (Cpu == Arm) try e.word(0xe7f000f0) else try e.emit(&.{ 0x0f, 0x0b }); // udf / ud2
    try Cpu.patch(e.code.items, nonzero, e.offset());

    if (signed) {
        // Convert to unsigned magnitudes. The remainder takes the dividend's sign.
        for ([_]u32{ i.a, i.b }, [_]u32{ q, d }, [_]u32{ sign, tmp }) |src, dst, mask| {
            try emit(e, .{ .op = .lt, .dst = mask, .a = src, .b = zero });
            try emit(e, .{ .op = .sub, .dst = mask, .a = zero, .b = mask });
            try emit(e, .{ .op = .bit_xor, .dst = dst, .a = src, .b = mask });
            try emit(e, .{ .op = .sub, .dst = dst, .a = dst, .b = mask });
        }
        if (result == q) try emit(e, .{ .op = .bit_xor, .dst = sign, .a = sign, .b = tmp });
    } else {
        try emit(e, .{ .op = .copy, .dst = q, .a = i.a });
        try emit(e, .{ .op = .copy, .dst = d, .a = i.b });
    }
    try emit(e, .{ .op = .bit_xor, .dst = biased_d, .a = d, .b = bias });
    const loop = e.offset();
    // Shift one dividend bit into r. The vacated bits in q hold the quotient.
    try emit(e, .{ .op = .lt, .dst = tmp, .a = q, .b = zero });
    try emit(e, .{ .op = .add, .dst = q, .a = q, .b = q });
    try emit(e, .{ .op = .add, .dst = r, .a = r, .b = r });
    try emit(e, .{ .op = .add, .dst = r, .a = r, .b = tmp });
    try emit(e, .{ .op = .bit_xor, .dst = tmp, .a = r, .b = bias });
    try emit(e, .{ .op = .ge, .dst = tmp, .a = tmp, .b = biased_d });
    try emit(e, .{ .op = .jump_zero, .a = tmp });
    const skip = e.branches.pop().?.offset;
    try emit(e, .{ .op = .sub, .dst = r, .a = r, .b = d });
    try emit(e, .{ .op = .add, .dst = q, .a = q, .b = one });
    try Cpu.patch(e.code.items, skip, e.offset());
    try emit(e, .{ .op = .sub, .dst = count, .a = count, .b = one });
    try emit(e, .{ .op = .eq, .dst = tmp, .a = count, .b = zero });
    try emit(e, .{ .op = .jump_zero, .a = tmp });
    try Cpu.patch(e.code.items, e.branches.pop().?.offset, loop);

    if (signed) {
        try emit(e, .{ .op = .bit_xor, .dst = result, .a = result, .b = sign });
        try emit(e, .{ .op = .sub, .dst = i.dst, .a = result, .b = sign });
    } else try emit(e, .{ .op = .copy, .dst = i.dst, .a = result });
}

// Unreachable cleanup after a return is legal. Reachable control paths must
// either return or branch within the body, including nonterminating loops.
fn checkTermination(a: std.mem.Allocator, body: []const ir.Inst) !void {
    const last = body[body.len - 1].op;
    if (last == .ret or last == .jump) return;
    const seen = try a.alloc(bool, body.len);
    defer a.free(seen);
    @memset(seen, false);
    var work: std.ArrayList(u32) = .empty;
    defer work.deinit(a);
    try work.append(a, 0);
    while (work.pop()) |index| {
        if (seen[index]) continue;
        seen[index] = true;
        const i = body[index];
        if (i.op == .ret) continue;
        if (i.op == .jump or i.op == .jump_zero) try work.append(a, i.target);
        if (i.op != .jump) {
            if (index + 1 == body.len) return error.MissingReturn;
            try work.append(a, index + 1);
        }
    }
}

const targets = [_]Target{
    .{ .arch = .arm, .os = .linux, .abi = .androideabi },
    .{ .arch = .x86, .os = .linux, .abi = .android },
};

fn fixture(body: []const ir.Inst) ir.Function {
    return .{ .name = "probe", .public = true, .params = 1, .slots = 2, .returns_value = true, .body = body };
}

test "call relocations cover an untouched immediate and preserve symbol order" {
    const a = std.testing.allocator;
    const f = fixture(&.{
        .{ .op = .call, .symbol = "probe", .args = &.{0}, .dst = 1 },
        .{ .op = .call, .symbol = "ext", .args = &.{ 1, 0, 1 }, .has_value = false },
        .{ .op = .ret, .a = 1 },
    });
    for (targets) |t| {
        const out = try encode(a, t, f);
        defer a.free(out.bytes);
        defer a.free(out.relocs);
        try std.testing.expectEqual(2, out.relocs.len);
        for (out.relocs, [2][]const u8{ "probe", "ext" }) |r, symbol| {
            try std.testing.expectEqualStrings(symbol, r.symbol);
            const value = std.mem.readInt(u32, out.bytes[r.offset..][0..4], .little);
            if (t.arch == .arm) {
                try std.testing.expectEqual(0xeb000000, value);
            } else {
                try std.testing.expectEqual(0xe8, out.bytes[r.offset - 1]);
                try std.testing.expectEqual(0, value);
            }
        }
    }
}

test "invalid branches, operands, calls, return and fallthrough are rejected" {
    const a = std.testing.allocator;
    for (targets) |t| {
        try std.testing.expectError(error.InvalidBranchTarget, encode(a, t, fixture(&.{.{ .op = .jump, .target = 1 }})));
        try std.testing.expectError(error.InvalidSlot, encode(a, t, fixture(&.{.{ .op = .mul, .b = 2 }})));
        try std.testing.expectError(error.InvalidSlot, encode(a, t, fixture(&.{.{ .op = .call, .symbol = "f", .args = &.{2} }})));
        try std.testing.expectError(error.InvalidRecursiveCall, encode(a, t, fixture(&.{.{ .op = .call, .symbol = "probe" }})));
        try std.testing.expectError(error.InvalidSymbol, encode(a, t, fixture(&.{.{ .op = .call, .symbol = "f\x00x" }})));
        try std.testing.expectError(error.ReturnTypeMismatch, encode(a, t, fixture(&.{.{ .op = .ret, .has_value = false }})));
        try std.testing.expectError(error.MissingReturn, encode(a, t, fixture(&.{.{ .op = .jump_zero, .target = 0 }})));
    }
}

test "checked frame layout includes register args, caller stack area, and alignment" {
    try std.testing.expectEqual(0, try Arm.frameSize(0, 2));
    try std.testing.expectEqual(8, try Arm.frameSize(0, 3));
    try std.testing.expectEqual(8, try X86.frameSize(0, 0));
    try std.testing.expectEqual(24, try X86.frameSize(0, 2));
    try std.testing.expectEqual(4096, try Arm.frameSize(1, 513));
    try std.testing.expectEqual(4104, try X86.frameSize(1, 512));
    inline for (.{ Arm, X86 }) |Cpu| {
        // This final slot and the final incoming argument (including the
        // saved FP/PC) both have representable signed word displacements.
        const max_slots = std.math.maxInt(i32) / 8;
        try std.testing.expectEqual(8 * max_slots, try Cpu.frameSize(max_slots, 0));
        try std.testing.expectError(error.FrameTooLarge, Cpu.frameSize(max_slots + 1, 0));
        try std.testing.expectError(error.FrameTooLarge, Cpu.frameSize(max_slots, 3));
        try std.testing.expectError(error.FrameTooLarge, Cpu.frameSize(0, std.math.maxInt(u32)));
        try std.testing.expectError(error.FrameTooLarge, Cpu.frameSize(std.math.maxInt(u32), std.math.maxInt(u32)));
    }
}

test "multi-page prologues probe each full page and the tail before using slots" {
    const a = std.testing.allocator;
    var e: Emitter = .{ .a = a };
    defer e.code.deinit(a);

    try Arm.prologue(&e, 4 * probe_interval + 24, 0);
    const arm_words = [_]u32{
        0xe92d4800, 0xe1a0b00d, // save FP/LR
        0xe300c004, // ip = 4 pages
        0xe24dda01, 0xe58dc000, // decrement by 4096, write at SP
        0xe25cc001, 0x1afffffb, // loop back until all four are touched
        0xe300c018, 0xe04dd00c, 0xe58dc000, // final 24 bytes
    };
    try std.testing.expectEqual(4 * arm_words.len, e.code.items.len);
    for (arm_words, 0..) |word, n| {
        try std.testing.expectEqual(word, std.mem.readInt(u32, e.code.items[n * 4 ..][0..4], .little));
    }
    e.code.clearRetainingCapacity();
    try X86.prologue(&e, 4 * probe_interval + 24, 0);
    try std.testing.expectEqualSlices(u8, &.{
        0x55, 0x89, 0xe5, // save EBP
        0xb9, 4, 0, 0, 0, // ecx = 4 pages
        0x81, 0xec, 0, 0x10, 0, 0, // sub esp,4096
        0x89, 0x0c, 0x24, // write at SP
        0x49, 0x75, 0xf4, // loop back
        0x81, 0xec, 24,   0, 0, 0, // final 24 bytes
        0x89, 0x0c, 0x24,
    }, e.code.items);
}

test "large local and outgoing areas support the first and last word pairs" {
    const a = std.testing.allocator;
    var args = [_]u32{0} ** 520;
    args[args.len - 1] = 9000;
    var f = fixture(&.{
        .{ .op = .copy, .dst = 9000, .a = 0 },
        .{ .op = .call, .symbol = "many", .args = &args, .dst = 9000 },
        .{ .op = .add, .dst = 9000, .a = 0, .b = 9000 },
        .{ .op = .ret, .a = 9000 },
    });
    f.slots = 9001; // Requires MOVT as well as MOVW for far ARM addresses.
    f.params = 520;
    for (targets) |t| {
        const code = try encode(a, t, f);
        defer a.free(code.bytes);
        defer a.free(code.relocs);
        try std.testing.expectEqual(1, code.relocs.len);
        try std.testing.expectEqualStrings("many", code.relocs[0].symbol);
    }
    f.slots = std.math.maxInt(u32);
    for (targets) |t| try std.testing.expectError(error.FrameTooLarge, encode(a, t, f));
}

test "largest encodable frame uses a counted loop and a representable last slot" {
    const a = std.testing.allocator;
    const slots = std.math.maxInt(i32) / 8;
    var f = fixture(&.{
        .{ .op = .copy, .dst = slots - 1, .a = 0 },
        .{ .op = .ret, .a = slots - 1 },
    });
    f.slots = slots;
    for (targets) |t| {
        const code = try encode(a, t, f);
        defer a.free(code.bytes);
        defer a.free(code.relocs);
        try std.testing.expect(code.bytes.len < 160);
    }
}

test "local branches target instruction starts with architecture-specific PC bias" {
    const a = std.testing.allocator;
    for (targets) |t| {
        const out = try encode(a, t, fixture(&.{
            .{ .op = .jump, .target = 2 }, .{ .op = .ret }, .{ .op = .jump, .target = 0 },
        }));
        defer a.free(out.bytes);
        defer a.free(out.relocs);
        if (t.arch == .arm) {
            const last: i32 = @intCast(out.bytes.len - 4);
            const back: i24 = @bitCast(std.mem.readInt(u24, out.bytes[@intCast(last)..][0..3], .little));
            const first: usize = @intCast(last + 8 + @as(i32, back) * 4);
            const forth: i24 = @bitCast(std.mem.readInt(u24, out.bytes[first..][0..3], .little));
            try std.testing.expectEqual(last, @as(i32, @intCast(first)) + 8 + @as(i32, forth) * 4);
            try std.testing.expectEqual(0xea, out.bytes[first + 3]);
        } else {
            const last: i32 = @intCast(out.bytes.len - 5);
            const back = std.mem.readInt(i32, out.bytes[out.bytes.len - 4 ..][0..4], .little);
            const first: usize = @intCast(last + 5 + back);
            try std.testing.expectEqual(0xe9, out.bytes[first]);
            const forth = std.mem.readInt(i32, out.bytes[first + 1 ..][0..4], .little);
            try std.testing.expectEqual(last, @as(i32, @intCast(first)) + 5 + forth);
        }
    }
}

test "an oversize relative branch returns an error before changing the field" {
    var bytes = [4]u8{ 0, 0, 0, 0xea };
    try std.testing.expectError(error.BranchOutOfRange, Arm.patch(&bytes, 0, 0x02000008));
    try std.testing.expectError(error.BranchOutOfRange, X86.patch(&bytes, 0, 0x80000004));
    try std.testing.expectEqualSlices(u8, &.{ 0, 0, 0, 0xea }, &bytes);
}

fn allocationProbe(a: std.mem.Allocator) !void {
    const f = fixture(&.{
        .{ .op = .jump_zero, .target = 2 }, .{ .op = .call, .symbol = "external", .dst = 1 },
        .{ .op = .ret },                    .{ .op = .copy },
    });
    for (targets) |t| {
        const out = try encode(a, t, f);
        a.free(out.bytes);
        a.free(out.relocs);
    }
}

test "encode releases partial buffers on allocation failure" {
    try std.testing.checkAllAllocationFailures(std.testing.allocator, allocationProbe, .{});
}
