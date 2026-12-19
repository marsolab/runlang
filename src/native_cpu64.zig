//! Instruction selection for the fixed-signature scalar IR. All values live in
//! eight-byte slots across calls. SP stays aligned and fixed throughout the
//! body, with outgoing stack arguments below the local slots.
const std = @import("std");
const ir = @import("native_ir.zig");
const Target = @import("link_target.zig").Target;
const arm = @import("native_aarch64.zig");
const x86 = @import("native_x64.zig");

const Abi = struct {
    registers: []const u5,
    shadow: u32 = 0,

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
            .aarch64 => .{ .registers = &.{ 0, 1, 2, 3, 4, 5, 6, 7 } },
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

const Branch = struct { offset: u32, target: u32 };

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
        .addr => {
            if (!validName(i.symbol)) return error.InvalidSymbol;
            try slot(f, i.dst);
        },
        .copy, .ftos, .stof => {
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
        .x86_64 => generate(x86, a, f, abi, outgoing, @intCast(size)),
        .aarch64 => generate(arm, a, f, abi, outgoing, @intCast(size)),
        else => unreachable,
    };
}

fn generate(comptime machine: type, a: std.mem.Allocator, f: ir.Function, abi: Abi, locals: u32, size: u32) !ir.Code {
    var buf = Buffer{ .allocator = a };
    defer buf.data.deinit(a);
    var relocs: std.ArrayList(ir.Reloc) = .empty;
    defer relocs.deinit(a);
    var branches: std.ArrayList(Branch) = .empty;
    defer branches.deinit(a);
    const labels = try a.alloc(u32, f.body.len);
    defer a.free(labels);

    try machine.enter(&buf, size);
    for (0..f.params) |index| {
        const reg = if (index < abi.registers.len) abi.registers[index] else reg: {
            try machine.load(&buf, machine.scratch, .fp, 16 + try abi.stackArg(index));
            break :reg machine.scratch;
        };
        try machine.store(&buf, reg, locals + @as(u32, @intCast(index)) * 8);
    }

    for (f.body, labels) |i, *label| {
        label.* = buf.pos();
        switch (i.op) {
            .imm => try machine.imm(&buf, @bitCast(i.value)),
            .copy => try machine.load(&buf, 0, .sp, locals + i.a * 8),
            .jump, .jump_zero => {
                if (i.op == .jump_zero) try machine.load(&buf, 0, .sp, locals + i.a * 8);
                try branches.append(a, .{ .offset = try machine.jump(&buf, i.op == .jump_zero), .target = i.target });
                continue;
            },
            .addr => {
                try relocs.append(a, .{ .kind = .address, .offset = buf.pos(), .symbol = i.symbol });
                try buf.emit(@import("native_address.zig").template(if (machine == arm) .aarch64 else .x86_64));
            },
            .call, .indirect => {
                for (i.args, 0..) |arg, index| {
                    const reg = if (index < abi.registers.len) abi.registers[index] else machine.scratch;
                    try machine.load(&buf, reg, .sp, locals + arg * 8);
                    if (index >= abi.registers.len) try machine.store(&buf, reg, try abi.stackArg(index));
                }
                if (i.op == .indirect) {
                    try machine.load(&buf, machine.scratch, .sp, locals + i.a * 8);
                    try machine.indirect(&buf);
                } else {
                    try relocs.append(a, .{ .offset = try machine.call(&buf), .symbol = i.symbol });
                }
                if (!i.has_value) continue;
            },
            .ret => {
                if (i.has_value) try machine.load(&buf, 0, .sp, locals + i.a * 8);
                try machine.leave(&buf);
                continue;
            },
            else => {
                try machine.load(&buf, 0, .sp, locals + i.a * 8);
                if (!i.op.unary()) try machine.load(&buf, 1, .sp, locals + i.b * 8);
                if (i.op.floating()) |fp| try machine.floating(&buf, fp) else try machine.binary(&buf, i.op);
            },
        }
        try machine.store(&buf, 0, locals + i.dst * 8);
    }
    for (branches.items) |b| try machine.patch(buf.data.items, b.offset, labels[b.target]);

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

test "execute arithmetic, signed comparisons, copies and full-width constants" {
    if (comptime !TestImage.supported()) return error.SkipZigTest;
    const t = try Target.parse("native");
    const inputs: [4][2]i64 = .{ .{ std.math.minInt(i64), -1 }, .{ std.math.maxInt(i64), 1 }, .{ -7, -7 }, .{ -9, -11 } };
    for ([_]ir.Op{ .add, .sub, .mul, .bit_and, .bit_or, .bit_xor, .eq, .ne, .lt, .le, .gt, .ge }) |op| {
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
                .bit_and => x & y,
                .bit_or => x | y,
                .bit_xor => x ^ y,
                .eq => @intFromBool(x == y),
                .ne => @intFromBool(x != y),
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

// Independently compiled callee distinguishes every register and stack argument.
fn weighted(a: i64, b: i64, c: i64, d: i64, e: i64, f: i64, g: i64, h: i64, i: i64, j: i64, k: i64) callconv(.c) i64 {
    return a + 2 * b + 3 * c + 4 * d + 5 * e + 6 * f + 7 * g + 8 * h + 9 * i + 10 * j + 11 * k;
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
    try arm.patch(&field, 0, (1 << 27) - 4);
    try testing.expectEqual(@as(u32, 0x15ffffff), std.mem.readInt(u32, &field, .little));
    try testing.expectError(error.BranchOutOfRange, arm.patch(&field, 0, 1 << 27));
    try x86.patch(&field, 0, (1 << 31) + 3);
    try testing.expectEqual(std.math.maxInt(i32), std.mem.readInt(i32, &field, .little));
    try testing.expectError(error.BranchOutOfRange, x86.patch(&field, 0, (1 << 31) + 4));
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
