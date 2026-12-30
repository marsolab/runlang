//! Read the slot-based scalar module produced by the Run frontend. The reader
//! verifies indices and signatures before the target encoder sees the module.
const std = @import("std");
const ir = @import("native_ir.zig");
const Words = std.mem.TokenIterator(u8, .scalar);

fn word(words: *Words) ![]const u8 {
    return words.next() orelse error.MissingOperand;
}
fn number(comptime T: type, words: *Words) !T {
    return std.fmt.parseInt(T, try word(words), 10);
}
fn flag(words: *Words) !bool {
    return (try number(u1, words)) != 0;
}
fn symbol(words: *Words) ![]const u8 {
    const name = try word(words);
    for (name, 0..) |c, i| {
        if (c != '_' and !std.ascii.isAlphabetic(c) and !(i != 0 and std.ascii.isDigit(c))) return error.InvalidSymbol;
    }
    return name;
}

fn slot(words: *Words, slots: u32) !u32 {
    const s = try number(u32, words);
    if (s >= slots) return error.InvalidSlot;
    return s;
}

fn instruction(a: std.mem.Allocator, words: *Words, slots: u32) !ir.Inst {
    const name = try word(words);
    // Parse at the requested precision so a decimal f32 never rounds via f64.
    if (std.mem.eql(u8, name, "f64const") or std.mem.eql(u8, name, "f32const")) {
        const dst = try slot(words, slots);
        const literal = try word(words);
        const bits: i64 = if (std.mem.eql(u8, name, "f32const"))
            @as(u32, @bitCast(try std.fmt.parseFloat(f32, literal)))
        else
            @bitCast(try std.fmt.parseFloat(f64, literal));
        return .{ .op = .imm, .dst = dst, .value = bits };
    }
    // Keep the comparison encoder scalar. The frontend already checked the
    // slice window and supplies its address, byte and bounded length.
    const count_bytes = std.mem.eql(u8, name, "count_bytes");
    const op = if (count_bytes) ir.Op.call else std.meta.stringToEnum(ir.Op, name) orelse return error.InvalidOpcode;
    var ins: ir.Inst = .{ .op = op };
    switch (op) {
        .ret => {
            ins.has_value = try flag(words);
            if (ins.has_value) ins.a = try slot(words, slots);
        },
        .jump, .jump_zero => {
            if (op == .jump_zero) ins.a = try slot(words, slots);
            ins.target = try number(u32, words);
        },
        .addr => {
            ins.dst = try slot(words, slots);
            ins.symbol = try symbol(words);
        },
        .literal => {
            ins.dst = try slot(words, slots);
            const hex = try word(words);
            if (hex.len % 2 != 0) return error.InvalidStringLiteral;
            ins.symbol = std.fmt.hexToBytes(try a.alloc(u8, hex.len / 2), hex) catch return error.InvalidStringLiteral;
        },
        .literal_table => {
            ins.dst = try slot(words, slots);
            var data: std.ArrayList(u8) = .empty;
            while (words.next()) |hex| {
                if (hex.len % 2 != 0) return error.InvalidStringLiteral;
                const len = std.math.cast(u32, hex.len / 2) orelse return error.InvalidStringLiteral;
                const entry = try data.addManyAsSlice(a, 4 + @as(usize, len));
                std.mem.writeInt(u32, entry[0..4], len, .little);
                _ = std.fmt.hexToBytes(entry[4..], hex) catch return error.InvalidStringLiteral;
            }
            if (data.items.len == 0) return error.MissingOperand;
            ins.symbol = try data.toOwnedSlice(a);
        },
        .call, .indirect, .atomic => {
            if (op == .indirect) {
                ins.a = try slot(words, slots);
            } else {
                ins.symbol = if (count_bytes) "run_rtcore__countByte" else try symbol(words);
            }
            ins.has_value = try flag(words);
            if (ins.has_value) ins.dst = try slot(words, slots);
            var args: std.ArrayList(u32) = .empty;
            while (words.peek() != null) try args.append(a, try slot(words, slots));
            ins.args = try args.toOwnedSlice(a);
            if (count_bytes and (!ins.has_value or ins.args.len != 3)) return error.InvalidCallSignature;
            if (op == .atomic) _ = try ins.atomicOperation();
        },
        else => {
            ins.dst = try slot(words, slots);
            if (op == .imm) ins.value = try number(i64, words) else {
                ins.a = try slot(words, slots);
                if (!op.unary()) ins.b = try slot(words, slots);
            }
        },
    }
    return ins;
}

const Signature = struct {
    count: u32,
    returns: bool,

    fn call(ins: ir.Inst) !Signature {
        return .{ .count = std.math.cast(u32, ins.args.len) orelse return error.InvalidCallSignature, .returns = ins.has_value };
    }
};
const Signatures = std.StringArrayHashMapUnmanaged(Signature);

// Parameters and call results are untyped words here. The frontend checks
// their contracts. Locally materialized functions have an exact ABI that
// survives copies and control-flow joins, including loop back edges.
const CallTarget = union(enum) {
    dynamic,
    scalar,
    incompatible,
    known: Signature,

    fn merge(old: CallTarget, next: CallTarget) CallTarget {
        if (old == .dynamic) return next;
        if (next == .dynamic or std.meta.eql(old, next)) return old;
        return .incompatible;
    }
};

const Tracked = std.AutoArrayHashMapUnmanaged(u32, void);

const State = struct {
    initialized: []u64,
    tracked: *const Tracked,
    targets: []CallTarget,

    fn define(self: State, s: u32, target: CallTarget) void {
        self.initialized[s / 64] |= @as(u64, 1) << @truncate(s);
        if (self.tracked.getIndex(s)) |index| self.targets[index] = target;
    }

    fn targetOf(self: State, s: u32) CallTarget {
        return self.targets[self.tracked.getIndex(s) orelse return .dynamic];
    }

    fn require(self: State, s: u32) !void {
        if (self.initialized[s / 64] & (@as(u64, 1) << @truncate(s)) == 0) return error.UninitializedSlot;
    }
};

// A value can be read at a control-flow join only if every incoming path
// initializes its slot. Revisit a block on weaker initialization or new targets.
const FlowBlock = struct {
    start: usize,
    incoming: ?State = null,
    queued: bool = false,
};

fn propagate(a: std.mem.Allocator, blocks: []FlowBlock, work: *std.ArrayList(usize), dest: usize, state: State) !void {
    const block = &blocks[dest];
    var changed = false;
    if (block.incoming) |previous| {
        for (previous.initialized, state.initialized) |*old, next| {
            const common = old.* & next;
            changed = changed or common != old.*;
            old.* = common;
        }
        for (previous.targets, state.targets) |*old, next| {
            const merged = old.merge(next);
            changed = changed or !std.meta.eql(old.*, merged);
            old.* = merged;
        }
    } else {
        block.incoming = .{
            .initialized = try a.dupe(u64, state.initialized),
            .tracked = state.tracked,
            .targets = try a.dupe(CallTarget, state.targets),
        };
        changed = true;
    }
    if (changed and !block.queued) {
        try work.append(a, dest);
        block.queued = true;
    }
}

fn verifySlots(a: std.mem.Allocator, f: ir.Function, signatures: *const Signatures) !void {
    const map = try a.alloc(usize, f.body.len);
    @memset(map, 0);
    map[0] = 1;
    var tracked: Tracked = .empty;
    for (f.body, 0..) |ins, pc| {
        if (ins.op == .indirect) try tracked.put(a, ins.a, {});
        if (ins.op == .jump or ins.op == .jump_zero) map[ins.target] = 1;
        if ((ins.op == .jump or ins.op == .jump_zero or ins.op == .ret) and pc + 1 < map.len) map[pc + 1] = 1;
    }
    // Only call operands and the sources of copies can propagate a known
    // signature. Avoid allocating one target per local slot per block.
    if (tracked.count() != 0) {
        for (f.body) |ins| if (ins.op == .copy) try tracked.put(a, ins.a, {});
    }
    var blocks: std.ArrayList(FlowBlock) = .empty;
    for (map, 0..) |*block, pc| {
        if (block.* != 0) try blocks.append(a, .{ .start = pc });
        block.* = blocks.items.len - 1;
    }
    const state: State = .{
        .initialized = try a.alloc(u64, std.math.divCeil(usize, f.slots, 64) catch unreachable),
        .tracked = &tracked,
        .targets = try a.alloc(CallTarget, tracked.count()),
    };
    @memset(state.initialized, 0);
    @memset(state.targets, .dynamic);
    for (0..f.params) |s| state.define(@intCast(s), .dynamic);
    var work: std.ArrayList(usize) = .empty;
    try propagate(a, blocks.items, &work, 0, state);
    while (work.pop()) |index| {
        const block = &blocks.items[index];
        block.queued = false;
        @memcpy(state.initialized, block.incoming.?.initialized);
        @memcpy(state.targets, block.incoming.?.targets);
        const stop = if (index + 1 < blocks.items.len) blocks.items[index + 1].start else f.body.len;
        for (f.body[block.start..stop]) |ins| switch (ins.op) {
            .ret => if (ins.has_value) try state.require(ins.a),
            .jump, .jump_zero => {
                if (ins.op == .jump_zero) try state.require(ins.a);
                try propagate(a, blocks.items, &work, map[ins.target], state);
            },
            .addr => state.define(ins.dst, .{ .known = signatures.get(ins.symbol).? }),
            .literal, .literal_table => state.define(ins.dst, .scalar),
            .call, .indirect, .atomic => {
                if (ins.op == .indirect) {
                    try state.require(ins.a);
                    switch (state.targetOf(ins.a)) {
                        .dynamic => {},
                        .scalar => return error.InvalidIndirectTarget,
                        .incompatible => return error.InvalidCallSignature,
                        .known => |sig| if (!std.meta.eql(sig, try Signature.call(ins))) return error.InvalidCallSignature,
                    }
                }
                for (ins.args) |arg| try state.require(arg);
                if (ins.has_value) state.define(ins.dst, if (ins.op == .atomic) .scalar else .dynamic);
            },
            .copy => {
                try state.require(ins.a);
                state.define(ins.dst, state.targetOf(ins.a));
            },
            else => {
                if (ins.op != .imm) {
                    try state.require(ins.a);
                    if (!ins.op.unary()) try state.require(ins.b);
                }
                state.define(ins.dst, .scalar);
            },
        };
        const last = f.body[stop - 1].op;
        if (last != .jump and last != .ret) try propagate(a, blocks.items, &work, index + 1, state);
    }
}

fn validate(a: std.mem.Allocator, funcs: []const ir.Function, freestanding: bool) !void {
    var signatures: Signatures = .empty;
    for (funcs) |f| {
        const entry = try signatures.getOrPut(a, f.name);
        if (entry.found_existing) return error.DuplicateFunction;
        entry.value_ptr.* = .{ .returns = f.returns_value, .count = f.params };
    }
    for (funcs) |f| {
        if (f.body.len == 0 or f.body[f.body.len - 1].op != .ret) return error.MissingReturn;
        for (f.body) |ins| switch (ins.op) {
            .jump, .jump_zero => if (ins.target >= f.body.len) return error.InvalidBranch,
            .ret => if (ins.has_value != f.returns_value) return error.InvalidReturn,
            .addr => if ((signatures.getIndex(ins.symbol) orelse return error.UndefinedFunctionAddress) >= funcs.len)
                return error.UndefinedFunctionAddress,
            .literal, .literal_table => if (freestanding) return error.FreestandingString,
            .call => {
                const entry = try signatures.getOrPut(a, ins.symbol);
                if (freestanding and !entry.found_existing) return error.FreestandingExternalCall;
                const sig = try Signature.call(ins);
                if (entry.found_existing and !std.meta.eql(sig, entry.value_ptr.*)) return error.InvalidCallSignature;
                entry.value_ptr.* = sig;
            },
            else => {},
        };
        var scratch = std.heap.ArenaAllocator.init(a);
        defer scratch.deinit();
        try verifySlots(scratch.allocator(), f, &signatures);
    }
}

// All returned slices are allocated in the compilation arena or borrow source.
pub fn parse(a: std.mem.Allocator, source: []const u8) ![]const ir.Function {
    return parseForTarget(a, source, .none);
}

pub fn parseForTarget(a: std.mem.Allocator, source: []const u8, machine: @import("native_leaf.zig").Machine) ![]const ir.Function {
    var lines = std.mem.tokenizeScalar(u8, source, '\n');
    const version = lines.next() orelse return error.InvalidModuleHeader;
    const freestanding = std.mem.eql(u8, version, "run-native 1 freestanding");
    if (!freestanding and !std.mem.eql(u8, version, "run-native 1")) return error.InvalidModuleHeader;
    var functions: std.ArrayList(ir.Function) = .empty;
    while (lines.next()) |header| {
        var words = std.mem.tokenizeScalar(u8, header, ' ');
        if (!std.mem.eql(u8, try word(&words), "fn")) return error.ExpectedFunction;
        const name = try symbol(&words);
        const public = try flag(&words);
        const params = try number(u32, &words);
        const returns = try flag(&words);
        const slots = try number(u32, &words);
        const hint = if (words.next()) |extra| blk: {
            if (!std.mem.eql(u8, extra, "inline")) return error.InvalidFunction;
            break :blk true;
        } else false;
        if (words.next() != null or slots < params) return error.InvalidFunction;
        var body: std.ArrayList(ir.Inst) = .empty;
        while (true) {
            const line = lines.next() orelse return error.UnterminatedFunction;
            if (std.mem.eql(u8, line, "end")) break;
            words = std.mem.tokenizeScalar(u8, line, ' ');
            try body.append(a, try instruction(a, &words, slots));
            if (words.next() != null) return error.ExtraOperand;
        }
        try functions.append(a, .{ .name = name, .public = public, .params = params, .slots = slots, .returns_value = returns, .inline_hint = hint, .body = try body.toOwnedSlice(a) });
    }
    try validate(a, functions.items, freestanding);
    if (try @import("native_inline.zig").expand(a, functions.items, if (freestanding) machine else .none))
        try validate(a, functions.items, freestanding);
    return functions.items;
}

test "reject invalid branch, slot and call signature before encoding" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const header = "run-native 1\nfn f 1 1 1 2\n";
    try std.testing.expectError(error.InvalidBranch, parse(a, header ++ "jump 2\nret 1 0\nend\n"));
    try std.testing.expectError(error.InvalidSlot, parse(a, header ++ "copy 2 0\nret 1 0\nend\n"));
    try std.testing.expectError(error.InvalidCallSignature, parse(a, header ++ "call f 1 1\nret 1 1\nend\n"));
}

test "hosted string bytes are data rather than callable slots" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const head = "run-native 1\nfn f 1 0 1 1\nliteral 0 ";
    const tail = "\nret 1 0\nend\n";
    const parsed = try parse(a, head ++ "0061ff20" ++ tail);
    try std.testing.expectEqualStrings("\x00a\xff ", parsed[0].body[0].symbol);
    try std.testing.expectError(error.InvalidStringLiteral, parse(a, head ++ "0ff" ++ tail));
    try std.testing.expectError(error.InvalidStringLiteral, parse(a, head ++ "gg" ++ tail));
    try std.testing.expectError(error.FreestandingString, parse(a, "run-native 1 freestanding\nfn f 1 0 1 1\nliteral 0 01" ++ tail));
    try std.testing.expectError(error.InvalidIndirectTarget, parse(a, head ++ "61\nindirect 0 0" ++ tail));
}

test "literal table entries preserve their boundaries and require a hosted module" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const body = "\nfn f 1 0 1 1\nliteral_table 0 ";
    const tail = "\nret 1 0\nend\n";
    const head = "run-native 1" ++ body;
    const parsed = try parse(a, head ++ "0061 01 0061" ++ tail);
    try std.testing.expectEqualStrings("\x02\x00\x00\x00\x00a\x01\x00\x00\x00\x01\x02\x00\x00\x00\x00a", parsed[0].body[0].symbol);
    try std.testing.expectError(error.MissingOperand, parse(a, head ++ tail));
    try std.testing.expectError(error.InvalidStringLiteral, parse(a, head ++ "61 3" ++ tail));
    try std.testing.expectError(error.InvalidStringLiteral, parse(a, head ++ "gg 63" ++ tail));
    try std.testing.expectError(error.FreestandingString, parse(a, "run-native 1 freestanding" ++ body ++ "61 62" ++ tail));
    try std.testing.expectError(error.InvalidIndirectTarget, parse(a, head ++ "61 62\nindirect 0 0" ++ tail));
}

test "byte counts use the checked three-argument scalar runtime call" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const head = "run-native 1\nfn f 1 3 1 4\ncount_bytes ";
    const tail = "\nret 1 3\nend\n";
    const functions = try parse(a, head ++ "1 3 0 1 2" ++ tail);
    const call = functions[0].body[0];
    try std.testing.expectEqual(ir.Op.call, call.op);
    try std.testing.expectEqualStrings("run_rtcore__countByte", call.symbol);
    try std.testing.expectEqualSlices(u32, &.{ 0, 1, 2 }, call.args);
    try std.testing.expect(call.has_value and call.dst == 3);
    try std.testing.expectError(error.InvalidCallSignature, parse(a, head ++ "0 0 1 2" ++ tail));
    try std.testing.expectError(error.InvalidCallSignature, parse(a, head ++ "1 3 0 1" ++ tail));
    try std.testing.expectError(error.InvalidSlot, parse(a, head ++ "1 3 0 1 4" ++ tail));
    try std.testing.expectError(error.UninitializedSlot, parse(a, head ++ "1 3 0 1 3" ++ tail));
}

test "atomic arity, initialization and scalar results are checked before inlining" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const head = "run-native 1\nfn f 1 2 1 3\n";
    const tail = "\nret 1 0\nend\n";
    try std.testing.expectError(error.InvalidAtomic, parse(a, head ++ "atomic fetch 1 2 0" ++ tail));
    try std.testing.expectError(error.InvalidAtomic, parse(a, head ++ "atomic load 0 0" ++ tail));
    try std.testing.expectError(error.InvalidAtomic, parse(a, head ++ "atomic store 1 2 0 1" ++ tail));
    try std.testing.expectError(error.InvalidAtomic, parse(a, head ++ "atomic cas 1 2 0 1" ++ tail));
    try std.testing.expectError(error.UninitializedSlot, parse(a, head ++ "atomic add 1 2 2 1" ++ tail));
    try std.testing.expectError(error.InvalidIndirectTarget, parse(a, head ++ "atomic swap 1 2 0 1\nindirect 2 0" ++ tail));
    const funcs = try parse(a, head ++ "call replace 1 2 0 1\nret 1 2\nend\n" ++
        "fn replace 0 2 1 3 inline\natomic swap 1 2 0 1\nret 1 2\nend\n");
    const swap = funcs[0].body[2];
    try std.testing.expectEqual(ir.Op.atomic, swap.op);
    try std.testing.expectEqualSlices(u32, &.{ 3, 4 }, swap.args);
    // Direct the result into the caller after eliminating the copy.
    try std.testing.expectEqual(2, swap.dst);
    try std.testing.expectEqual(ir.Op.ret, funcs[0].body[3].op);
    try std.testing.expectEqual(swap.dst, funcs[0].body[3].a);
}

test "slot initialization must dominate reads across loops and joins" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const header = "run-native 1\nfn f 1 1 1 2\n";
    try std.testing.expectError(error.UninitializedSlot, parse(a, header ++ "jump_zero 0 2\nimm 1 10\nret 1 1\nend\n"));
    _ = try parse(a, header ++ "imm 1 10\njump_zero 0 4\ncopy 1 0\njump 1\nret 1 1\nend\n");
}

test "function addresses must name module definitions and indirect calls require initialized slots" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const head = "run-native 1\nfn f 1 1 1 3\n";
    const tail = "\nret 1 0\nend\n";
    const reject = struct {
        reason: anyerror,
        body: []const u8,
    };
    for ([_]reject{
        .{ .reason = error.InvalidSlot, .body = "addr 3 f" },
        .{ .reason = error.InvalidSymbol, .body = "addr 1 fn!" },
        .{ .reason = error.MissingOperand, .body = "addr 1" },
        .{ .reason = error.ExtraOperand, .body = "addr 1 f 0" },
        .{ .reason = error.UndefinedFunctionAddress, .body = "addr 1 missing" },
        .{ .reason = error.UndefinedFunctionAddress, .body = "call imported 0\naddr 1 imported" },
        .{ .reason = error.InvalidSlot, .body = "indirect 3 0" },
        .{ .reason = error.InvalidSlot, .body = "indirect 0 1 3" },
        .{ .reason = error.InvalidSlot, .body = "indirect 0 0 3" },
        .{ .reason = error.MissingOperand, .body = "indirect 1 1" },
        .{ .reason = error.Overflow, .body = "indirect 0 2 1" },
        .{ .reason = error.UninitializedSlot, .body = "indirect 1 1 1" },
        .{ .reason = error.UninitializedSlot, .body = "indirect 0 1 1 1" },
        .{ .reason = error.UninitializedSlot, .body = "indirect 0 0\ncopy 0 1" },
        .{ .reason = error.UninitializedSlot, .body = "jump_zero 0 2\naddr 1 f\nindirect 1 1 1 0" },
        .{ .reason = error.InvalidIndirectTarget, .body = "imm 1 9\nindirect 1 0" },
        .{ .reason = error.InvalidCallSignature, .body = "addr 1 f\nindirect 1 0 0" },
        .{ .reason = error.InvalidCallSignature, .body = "addr 1 f\ncopy 2 1\nindirect 2 1 1" },
    }) |bad| {
        try std.testing.expectError(bad.reason, parse(a, try std.mem.concat(a, u8, &.{ head, bad.body, tail })));
    }
}

test "indirect call signatures follow forward declarations, copies, joins and loop edges" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const head = "run-native 1\nfn f 1 1 1 3\n";
    const tail = "ret 1 0\nend\nfn g 0 1 1 1\nret 1 0\nend\nfn task 0 1 0 1\nret 0\nend\n";
    _ = try parse(a, head ++ "jump_zero 0 3\naddr 1 f\njump 4\naddr 1 g\ncopy 2 1\nindirect 2 1 2 0\naddr 1 task\nindirect 1 0 2\n" ++ tail);
    try std.testing.expectError(error.InvalidCallSignature, parse(a, head ++ "jump_zero 0 3\naddr 1 f\njump 4\naddr 1 task\nindirect 1 1 0 0\n" ++ tail));
    try std.testing.expectError(error.InvalidCallSignature, parse(a, head ++ "addr 1 g\nindirect 1 1 2 0\naddr 1 task\njump_zero 0 1\n" ++ tail));
    _ = try parse(a, head ++ "addr 1 f\ncall factory 1 1\nindirect 1 0\nindirect 0 1 0 1\n" ++ tail);
}

test "floating constants are IEEE words rounded once at the requested width" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const functions = try parse(arena.allocator(),
        \\run-native 1
        \\fn f 1 0 1 4
        \\f64const 1 -0.0
        \\f32const 2 -0.0
        \\f32const 3 1.000000059604644775390625000001
        \\ftos 1 1
        \\stof 0 3
        \\ret 1 0
        \\end
    );
    const body = functions[0].body;
    try std.testing.expectEqual(ir.Op.imm, body[0].op);
    try std.testing.expectEqual(std.math.minInt(i64), body[0].value);
    try std.testing.expectEqual(0x80000000, body[1].value);
    // Just above the midpoint. A detour through f64 would round down to 1.
    try std.testing.expectEqual(0x3f800001, body[2].value);
}

test "floating operations check operands and always define scalar slots" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const head = "run-native 1\nfn f 1 1 1 2\n";
    const tail = "\nret 1 0\nend\n";
    try std.testing.expectError(error.InvalidCharacter, parse(a, head ++ "f64const 1 nope" ++ tail));
    try std.testing.expectError(error.MissingOperand, parse(a, head ++ "sadd 1 0" ++ tail));
    try std.testing.expectError(error.ExtraOperand, parse(a, head ++ "ftos 1 0 0" ++ tail));
    try std.testing.expectError(error.UninitializedSlot, parse(a, head ++ "stof 1 1" ++ tail));
    try std.testing.expectError(error.UninitializedSlot, parse(a, head ++ "fge 1 0 1" ++ tail));
    try std.testing.expectError(error.InvalidSlot, parse(a, head ++ "ftos 2 0" ++ tail));
    try std.testing.expectError(error.InvalidIndirectTarget, parse(a, head ++ "addr 1 f\nftos 1 1\nindirect 1 1 0 0" ++ tail));
    try std.testing.expectError(error.InvalidIndirectTarget, parse(a, head ++ "sdiv 1 0 0\nindirect 1 0" ++ tail));
}

test "inline expansion remaps forward returns, argument aliases and loop back edges" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const source =
        \\run-native 1 freestanding
        \\fn api 1 1 1 2
        \\jump_zero 0 3
        \\call select 1 1 0 0
        \\ret 1 1
        \\ret 1 0
        \\end
        \\fn select 0 2 1 3 inline
        \\jump_zero 1 3
        \\imm 0 12
        \\ret 1 0
        \\call sum 1 2 0
        \\ret 1 2
        \\end
        \\fn sum 1 1 1 2 inline
        \\imm 1 1
        \\jump_zero 0 4
        \\sub 0 0 1
        \\jump 1
        \\ret 1 0
        \\end
    ;
    const functions = try parse(arena.allocator(), source);
    try std.testing.expectEqual(@as(usize, 3), functions.len);
    try std.testing.expect(functions[2].public);
    const body = functions[0].body;
    try std.testing.expectEqual(body.len - 1, body[0].target);
    try std.testing.expectEqual(ir.Op.copy, body[1].op);
    try std.testing.expectEqual(ir.Op.copy, body[2].op);
    try std.testing.expect(body[1].dst != body[2].dst);
    for (body) |i| try std.testing.expect(i.op != .call);
}

test "inline recursion stays a call and invalid uncalled declarations are still rejected" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const function = "run-native 1\nfn f 1 1 1 2 inline\n";
    const recursive = try parse(a, function ++ "call f 1 1 0\nret 1 1\nend\n");
    try std.testing.expectEqual(ir.Op.call, recursive[0].body[0].op);
    try std.testing.expectError(error.UninitializedSlot, parse(a, function ++ "ret 1 1\nend\n"));
    try std.testing.expectError(error.InvalidFunction, parse(a, function ++ "end\nfn b 1 1 1 2 invalid\n"));
}

test "only stackless freestanding kernels can exceed the normal inline limit" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const body =
        \\fn wrapper 1 1 1 4
        \\call read 1 1 0
        \\ret 1 1
        \\end
        \\fn read 0 1 1 450 inline
        \\load16 449 0
        \\ret 1 449
        \\end
    ;
    const raw = "run-native 1 freestanding\n" ++ body;
    const ordinary = try parse(a, raw);
    const hosted = try parseForTarget(a, "run-native 1\n" ++ body, .arm64);
    for ([_][]const ir.Function{ ordinary, hosted }) |funcs|
        try std.testing.expectEqual(ir.Op.call, funcs[0].body[0].op);
    const expanded = try parseForTarget(a, raw, .arm64);
    try std.testing.expectEqual(454, expanded[0].slots);
    for (expanded[0].body) |i| try std.testing.expect(i.op != .call);
}

test "implicit expansion keeps the public entry and requires a stackless freestanding caller" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const body =
        \\fn caller 1 2 1 4
        \\call get 1 2 0 1
        \\add 3 2 1
        \\ret 1 3
        \\end
        \\fn get 1 2 1 4
        \\add 2 0 1
        \\load_byte 3 2
        \\ret 1 3
        \\end
    ;
    const raw = "run-native 1 freestanding\n" ++ body;
    const ordinary = try parse(a, raw);
    const hosted = try parseForTarget(a, "run-native 1\n" ++ body, .arm64);
    for ([_][]const ir.Function{ ordinary, hosted }) |functions|
        try std.testing.expectEqual(ir.Op.call, functions[0].body[0].op);
    const expanded = try parseForTarget(a, raw, .arm64);
    try std.testing.expect(expanded[1].public and !expanded[1].inline_hint);
    for (expanded[0].body) |i| try std.testing.expect(i.op != .call);
    try std.testing.expect(try @import("native_leaf.zig").planArm(a, expanded[0]) != null);
}
