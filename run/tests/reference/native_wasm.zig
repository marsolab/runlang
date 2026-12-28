//! wasm32 linking-v2 object emission for the scalar slot IR. Parameters occupy
//! the first Wasm locals. Function imports use the same i64/void ABI as definitions.
const std = @import("std");
const ir = @import("native_ir.zig");
const object = @import("wasm_link_object.zig");
const A = std.mem.Allocator;
const Writer = std.Io.Writer;
const Buffer = Writer.Allocating;

fn u32Size(n: usize) !u32 {
    return std.math.cast(u32, n) orelse error.ObjectTooLarge;
}

fn count(w: *Writer, n: usize) !void {
    try w.writeLeb128(try u32Size(n));
}

fn blob(w: *Writer, bytes: []const u8) !void {
    try count(w, bytes.len);
    try w.writeAll(bytes);
}

fn section(w: *Writer, id: u8, payload: *Buffer) !void {
    try w.writeByte(id);
    try blob(w, payload.written());
    payload.clearRetainingCapacity();
}

const Signature = struct { params: u32, result: bool };

const Module = struct {
    a: A,
    defs: u32,
    // Definitions in source order followed by imports in order of first call.
    // Positions in this map are linking symbol indices; values are type indices.
    symbols: std.StringArrayHashMapUnmanaged(u32) = .empty,
    types: std.AutoArrayHashMapUnmanaged(Signature, void) = .empty,
    // One-based table slots in first-use order. Slot zero is the null pointer.
    elements: std.AutoArrayHashMapUnmanaged(u32, void) = .empty,
    needs_memory: bool = false,
    needs_table: bool = false,

    fn declare(m: *Module, name: []const u8, sig: Signature, definition: bool) !void {
        if (name.len == 0 or std.mem.indexOfScalar(u8, name, 0) != null or !std.unicode.utf8ValidateSlice(name))
            return error.InvalidSymbolName;
        _ = try u32Size(name.len);
        const sym = try m.symbols.getOrPut(m.a, name);
        if (sym.found_existing) {
            if (definition) return error.DuplicateDefinition;
            if (!std.meta.eql(sig, m.types.keys()[sym.value_ptr.*])) return error.FunctionSignatureMismatch;
        } else {
            const ty = try m.types.getOrPut(m.a, sig);
            sym.value_ptr.* = try u32Size(ty.index);
        }
    }

    fn functionIndex(m: *const Module, symbol: u32) u32 {
        // Wasm numbers all imported functions before the first definition.
        const total: u32 = @intCast(m.symbols.count());
        return if (symbol < m.defs) total - m.defs + symbol else symbol - m.defs;
    }
};

fn slot(f: ir.Function, s: u32) !void {
    if (s >= f.slots) return error.InvalidSlot;
}

fn validate(m: *Module, f: ir.Function) !void {
    if (f.params > f.slots) return error.InvalidParameterCount;
    _ = try u32Size(f.body.len);
    for (f.body) |i| switch (i.op) {
        .imm => try slot(f, i.dst),
        .literal, .literal_table => return error.UnsupportedLiteralTarget,
        .atomic => return error.UnsupportedAtomicTarget,
        .load_byte, .store_byte, .load_word, .store_word, .load16, .store16, .load32, .store32, .move_block32, .move_block, .stream_block, .fill_block16, .fill_block32, .fill_block, .stream_fill_block, .equal_block, .equal16, .first_different_word => {
            m.needs_memory = true;
            try slot(f, i.dst);
            try slot(f, i.a);
            if (!i.op.unary()) try slot(f, i.b);
        },
        .copy, .ftos, .stof, .clz, .ctz, .can_zero_block, .zero_block => {
            try slot(f, i.dst);
            try slot(f, i.a);
        },
        else => {
            try slot(f, i.dst);
            try slot(f, i.a);
            try slot(f, i.b);
        },
        .jump, .jump_zero => {
            if (i.target >= f.body.len) return error.InvalidBranchTarget;
            if (i.op == .jump_zero) try slot(f, i.a);
        },
        .addr => {
            try slot(f, i.dst);
            const symbol = m.symbols.getIndex(i.symbol) orelse return error.UndefinedFunctionAddress;
            if (symbol >= m.defs) return error.UndefinedFunctionAddress;
            m.needs_table = true;
            try m.elements.put(m.a, @intCast(symbol), {});
        },
        .call, .indirect => {
            for (i.args) |arg| try slot(f, arg);
            if (i.has_value) try slot(f, i.dst);
            const sig: Signature = .{ .params = try u32Size(i.args.len), .result = i.has_value };
            if (i.op == .indirect) {
                try slot(f, i.a);
                m.needs_table = true;
                try m.types.put(m.a, sig, {});
            } else try m.declare(i.symbol, sig, false);
        },
        .ret => {
            if (i.has_value != f.returns_value) return error.ReturnTypeMismatch;
            if (i.has_value) try slot(f, i.a);
        },
    };
}

// Check reachability separately from Wasm validation. An unreachable trailing
// block after a return is legal; a reachable fallthrough cannot produce an i64.
fn checkReturns(a: A, f: ir.Function) !void {
    if (!f.returns_value) return;
    const visited = try a.alloc(bool, f.body.len);
    @memset(visited, false);
    var work: std.ArrayList(u32) = .empty;
    try work.append(a, 0);
    while (work.pop()) |start| {
        var pc = start;
        while (true) : (pc += 1) {
            if (pc == f.body.len) return error.MissingReturn;
            if (visited[pc]) break;
            visited[pc] = true;
            const i = f.body[pc];
            if (i.op == .ret) break;
            if (i.op == .jump or i.op == .jump_zero) {
                try work.append(a, i.target);
                if (i.op == .jump) break;
            }
        }
    }
}

fn indexed(w: *Writer, opcode: u8, index: u32) !void {
    try w.writeByte(opcode);
    try w.writeLeb128(index);
}

fn integer(w: *Writer, i: ir.Inst) !void {
    if (i.op == .imm) {
        try w.writeByte(0x42);
        try w.writeLeb128(i.value);
        return indexed(w, 0x21, i.dst);
    }
    try indexed(w, 0x20, i.a);
    try indexed(w, 0x20, i.b);
    const op: u8 = switch (i.op) {
        .eq => 0x51,
        .ne => 0x52,
        .ult => 0x54,
        .uge => 0x5a,
        .lt => 0x53, // i64.lt_s
        .gt => 0x55,
        .le => 0x57,
        .ge => 0x59,
        .add => 0x7c,
        .sub => 0x7d,
        .udiv => 0x80,
        .irem => 0x81,
        .urem => 0x82,
        .mul => 0x7e,
        .bit_and => 0x83,
        .bit_or => 0x84,
        .bit_xor => 0x85,
        .word_shl => 0x86,
        .word_shr => 0x88,
        else => unreachable,
    };
    try w.writeByte(op);
    if (op < 0x60) try w.writeByte(0xad); // i64.extend_i32_u
    try indexed(w, 0x21, i.dst);
}

fn floatOperand(w: *Writer, index: u32, single: bool) !void {
    try indexed(w, 0x20, index);
    if (single) {
        try w.writeAll("\xa7\xbe"); // i32.wrap_i64; f32.reinterpret_i32
    } else try w.writeByte(0xbf); // f64.reinterpret_i64
}

fn floating(w: *Writer, i: ir.Inst, fp: ir.FloatOp) !void {
    try floatOperand(w, i.a, fp.single);
    if (fp.kind != .convert) try floatOperand(w, i.b, fp.single);
    const op: u8 = switch (fp.kind) {
        .add => if (fp.single) 0x92 else 0xa0,
        .sub => if (fp.single) 0x93 else 0xa1,
        .mul => if (fp.single) 0x94 else 0xa2,
        .div => if (fp.single) 0x95 else 0xa3,
        .convert => if (fp.single) 0xbb else 0xb6, // f64.promote_f32 or f32.demote_f64
        .eq => if (fp.single) 0x5b else 0x61,
        .ne => if (fp.single) 0x5c else 0x62,
        .lt => if (fp.single) 0x5d else 0x63,
        .gt => if (fp.single) 0x5e else 0x64,
        .le => if (fp.single) 0x5f else 0x65,
        .ge => if (fp.single) 0x60 else 0x66,
    };
    try w.writeByte(op);
    if (op <= 0x66) {
        try w.writeByte(0xad); // i64.extend_i32_u for comparisons
    } else if (fp.singleResult()) {
        try w.writeAll("\xbc\xad"); // i32.reinterpret_f32; i64.extend_i32_u
    } else try w.writeByte(0xbd); // i64.reinterpret_f64
    try indexed(w, 0x21, i.dst);
}

const CodeReloc = struct {
    offset: u32,
    kind: object.RelocKind,
    index: u32, // type index for call_indirect, otherwise a linking symbol
};

// Emit a five-byte u32 immediate so a linker can patch the index in place.
fn relocated(a: A, body: *Buffer, relocs: *std.ArrayList(CodeReloc), kind: object.RelocKind, index: u32, value: u32) !void {
    try relocs.append(a, .{ .offset = try u32Size(body.written().len), .kind = kind, .index = index });
    const w = &body.writer;
    var n = value;
    for (0..4) |_| {
        try w.writeByte(@as(u8, @truncate(n)) | 0x80);
        n >>= 7;
    }
    if (kind == .table_index_sleb and n & 8 != 0) n |= 0x70;
    try w.writeByte(@intCast(n));
}

fn encodeBody(a: A, m: *const Module, f: ir.Function, body: *Buffer, relocs: *std.ArrayList(CodeReloc)) !void {
    try checkReturns(a, f);
    const w = &body.writer;
    const no_label = std.math.maxInt(u32);
    const labels = try a.alloc(u32, f.body.len);
    @memset(labels, no_label);
    var loop = false;
    var extra: u32 = 0;
    for (f.body, 0..) |i, pc| {
        if (i.op == .mul_high) extra = ir.product_slots;
        if (i.op != .jump and i.op != .jump_zero) continue;
        labels[i.target] = 0;
        loop = loop or i.target <= pc;
    }
    if (labels.len > 0) labels[0] = 0;
    var blocks: u32 = 0;
    for (labels) |*label| {
        if (label.* == no_label) continue;
        label.* = blocks;
        blocks += 1;
    }

    const dispatch = std.math.add(u32, f.slots, extra) catch return error.TooManyLocals;
    const slots = dispatch - f.params;
    if (loop and dispatch == std.math.maxInt(u32)) return error.TooManyLocals;
    try count(w, @as(usize, @intFromBool(slots > 0)) + @intFromBool(loop));
    if (slots > 0) {
        try w.writeLeb128(slots);
        try w.writeByte(0x7e); // i64
    }
    if (loop) {
        try w.writeAll("\x01\x7f"); // i32 dispatch local after all i64 slots, initially zero
        try w.writeAll("\x03\x40"); // loop []
    }

    // Each label marks the end of one nested block. Forward jumps exit
    // directly to their label. Back edges re-enter the loop at a br_table.
    // A straight-line body needs neither a dispatcher nor a block.
    for (0..if (loop) blocks else blocks -| 1) |_| try w.writeAll("\x02\x40");
    if (loop) {
        try indexed(w, 0x20, dispatch);
        try indexed(w, 0x0e, blocks - 1);
        for (0..blocks) |depth| try count(w, depth); // last entry is the default
    }
    var current: u32 = 0;
    for (f.body, 0..) |i, pc| {
        if (labels[pc] != no_label) {
            current = labels[pc];
            if (loop or current > 0) try w.writeByte(0x0b);
        }
        switch (i.op) {
            .mul_high => {
                for (ir.highProduct(i, f.slots)) |part| try integer(w, part);
            },
            .idiv => {
                // Wasm traps on INT64_MIN / -1. Use wrapping 0 - a for -1.
                try indexed(w, 0x20, i.b);
                try w.writeAll("\x42\x7f\x51\x04\x7e\x42\x00"); // -1; eq; if i64; 0
                try indexed(w, 0x20, i.a);
                try w.writeAll("\x7d\x05"); // sub; else
                try indexed(w, 0x20, i.a);
                try indexed(w, 0x20, i.b);
                try w.writeAll("\x7f\x0b"); // div_s; end
                try indexed(w, 0x21, i.dst);
            },
            .can_zero_block => {
                try w.writeAll("\x42\x00"); // i64.const 0
                try indexed(w, 0x21, i.dst);
            },
            .zero_block => try w.writeByte(0x00), // unreachable
            .clz, .ctz => {
                try indexed(w, 0x20, i.a);
                try w.writeByte(if (i.op == .clz) 0x79 else 0x7a);
                try indexed(w, 0x21, i.dst);
            },
            .move_block32, .move_block, .stream_block, .fill_block16, .fill_block32, .fill_block, .stream_fill_block => {
                try indexed(w, 0x20, i.a);
                try w.writeByte(0xa7);
                try indexed(w, 0x20, i.b);
                try w.writeAll("\xa7\x41"); // wrap; i32.const (signed LEB128)
                try w.writeAll(switch (i.op.blockBytes()) {
                    16 => "\x10",
                    32 => "\x20",
                    64 => "\xc0\x00",
                    else => unreachable,
                });
                if (i.op.isFill()) try w.writeAll("\xfc\x0b\x00") else try w.writeAll("\xfc\x0a\x00\x00");
                try w.writeAll("\x42\x00");
                try indexed(w, 0x21, i.dst);
            },
            .first_different_word => {
                try w.writeAll("\x42\xc0\x00"); // i64.const 64
                for (0..8) |n| {
                    const off: u8 = @intCast(56 - 8 * n);
                    try w.writeAll(&.{ 0x42, off }); // i64.const off
                    for ([_]u32{ i.a, i.b }) |index| {
                        try indexed(w, 0x20, index);
                        try w.writeAll(&.{ 0xa7, 0x29, 0, off }); // wrap; unaligned i64.load
                    }
                    try w.writeAll("\x51\x1b"); // i64.eq; select prior offset or current
                }
                try indexed(w, 0x21, i.dst);
            },
            .equal_block, .equal16 => {
                const words = i.op.blockBytes() / 8;
                for (0..words) |n| {
                    for ([_]u32{ i.a, i.b }) |index| {
                        try indexed(w, 0x20, index);
                        try w.writeAll("\xa7\x29\x00"); // wrap; unaligned i64.load
                        try w.writeByte(@intCast(8 * n));
                    }
                    try w.writeByte(0x85); // i64.xor
                    if (n != 0) try w.writeByte(0x84); // i64.or
                }
                try w.writeAll("\x50\xad"); // eqz; i64.extend_i32_u
                try indexed(w, 0x21, i.dst);
            },
            .load_byte, .store_byte, .load_word, .store_word, .load16, .store16, .load32, .store32 => {
                try indexed(w, 0x20, i.a);
                try w.writeByte(0xa7); // i32.wrap_i64
                if (i.op.unary()) {
                    // i64.load8_u/load16_u/load32_u/load, alignment 1 and offset 0.
                    try w.writeByte(if (i.op == .load_byte) 0x31 else if (i.op == .load16) 0x33 else if (i.op == .load32) 0x35 else 0x29);
                    try w.writeAll("\x00\x00");
                } else {
                    try indexed(w, 0x20, i.b);
                    try w.writeByte(if (i.op == .store_byte) 0x3c else if (i.op == .store16) 0x3d else if (i.op == .store32) 0x3e else 0x37);
                    try w.writeAll("\x00\x00\x42\x00"); // i64.store8/store16/store32/store; i64.const 0
                }
                try indexed(w, 0x21, i.dst);
            },
            .copy => {
                try indexed(w, 0x20, i.a);
                try indexed(w, 0x21, i.dst);
            },
            .jump, .jump_zero => {
                const dest = labels[i.target];
                const depth = if (dest > current) dest - current - 1 else blk: {
                    try w.writeByte(0x41);
                    try w.writeLeb128(@as(i32, @bitCast(dest)));
                    try indexed(w, 0x21, dispatch);
                    break :blk blocks - current - 1;
                };
                if (i.op == .jump_zero) {
                    try indexed(w, 0x20, i.a);
                    try w.writeByte(0x50); // i64.eqz
                }
                try indexed(w, if (i.op == .jump) 0x0c else 0x0d, depth);
            },
            .addr => {
                const symbol: u32 = @intCast(m.symbols.getIndex(i.symbol).?);
                const table_slot = try u32Size(m.elements.getIndex(symbol).? + 1);
                try w.writeByte(0x41); // i32.const
                try relocated(m.a, body, relocs, .table_index_sleb, symbol, table_slot);
                try w.writeByte(0xad); // i64.extend_i32_u
                try indexed(w, 0x21, i.dst);
            },
            .call, .indirect => {
                for (i.args) |arg| try indexed(w, 0x20, arg);
                if (i.op == .indirect) {
                    const ty = try u32Size(m.types.getIndex(.{ .params = @intCast(i.args.len), .result = i.has_value }).?);
                    try indexed(w, 0x20, i.a);
                    try w.writeAll("\xa7\x11"); // i32.wrap_i64; call_indirect
                    try relocated(m.a, body, relocs, .type_index_leb, ty, ty);
                    try relocated(m.a, body, relocs, .table_number_leb, try u32Size(m.symbols.count()), 0);
                } else {
                    const symbol: u32 = @intCast(m.symbols.getIndex(i.symbol).?);
                    try w.writeByte(0x10);
                    try relocated(m.a, body, relocs, .function_index_leb, symbol, m.functionIndex(symbol));
                }
                if (i.has_value) try indexed(w, 0x21, i.dst);
            },
            .ret => {
                if (i.has_value) try indexed(w, 0x20, i.a);
                try w.writeByte(0x0f);
            },
            else => if (i.op.floating()) |fp| try floating(w, i, fp) else try integer(w, i),
        }
    }
    if (loop) try w.writeByte(0x0b);
    // Wasm's structural validator doesn't infer that branches into or out
    // of blocks are unreachable. checkReturns proved this exit impossible.
    if (f.returns_value) try w.writeByte(0x00);
    try w.writeByte(0x0b);
}

/// Returns an owned LLVM linking-v2 object for wasm32-wasi or freestanding.
/// The caller frees the returned slice with a.
pub fn write(a: A, functions: []const ir.Function) ![]const u8 {
    var arena = std.heap.ArenaAllocator.init(a);
    defer arena.deinit();
    const scratch = arena.allocator();
    var m = Module{ .a = scratch, .defs = try u32Size(functions.len) };
    var exports: u32 = 0;
    for (functions) |f| {
        try m.declare(f.name, .{ .params = f.params, .result = f.returns_value }, true);
        if (f.public) {
            // The Run linker always exports the module memory under this name.
            if (std.mem.eql(u8, f.name, "memory")) return error.ReservedExport;
            exports += 1;
        }
    }
    for (functions) |f| try validate(&m, f);
    _ = try u32Size(m.symbols.count());

    var out = Buffer.init(a);
    defer out.deinit();
    var payload = Buffer.init(scratch);
    const w = &payload.writer;
    try out.writer.writeAll(object.header);
    try count(w, m.types.count());
    for (m.types.keys()) |sig| {
        try w.writeByte(0x60);
        try w.writeLeb128(sig.params);
        // Refuse an oversized type section before allocating its parameter vector.
        if (@as(u64, payload.written().len) + sig.params + 1 + @intFromBool(sig.result) > std.math.maxInt(u32))
            return error.ObjectTooLarge;
        try w.splatByteAll(0x7e, sig.params);
        try w.writeByte(@intFromBool(sig.result));
        if (sig.result) try w.writeByte(0x7e);
    }
    try section(&out.writer, 1, &payload);

    const imports = m.symbols.count() - m.defs;
    // Emitting the three vectors even when empty keeps the code section's
    // zero-based section index stable for reloc.CODE.
    const table_import: usize = @intFromBool(m.needs_table);
    try count(w, imports + table_import + @as(usize, @intFromBool(m.needs_memory)));
    for (m.symbols.keys()[m.defs..], m.symbols.values()[m.defs..]) |name, ty| {
        try blob(w, "env");
        try blob(w, name);
        try indexed(w, 0, ty);
    }
    if (m.needs_table) {
        try blob(w, "env");
        try blob(w, "__indirect_function_table");
        try w.writeAll("\x01\x70\x00"); // table, funcref, no maximum
        try count(w, m.elements.count() + 1);
    }
    if (m.needs_memory) {
        try blob(w, "env");
        try blob(w, "__linear_memory");
        try w.writeAll("\x02\x00\x00"); // memory, no maximum, zero pages
    }
    try section(&out.writer, 2, &payload);
    try count(w, m.defs);
    for (m.symbols.values()[0..m.defs]) |ty| try w.writeLeb128(ty);
    try section(&out.writer, 3, &payload);
    try count(w, exports);
    for (functions, 0..) |f, symbol| {
        if (!f.public) continue;
        try blob(w, f.name);
        try indexed(w, 0, m.functionIndex(@intCast(symbol)));
    }
    try section(&out.writer, 7, &payload);

    const has_elements = m.elements.count() != 0;
    if (has_elements) {
        try w.writeAll("\x01\x00\x41\x01\x0b"); // one active segment starting at index one
        try count(w, m.elements.count());
        for (m.elements.keys()) |symbol| try w.writeLeb128(m.functionIndex(symbol));
        try section(&out.writer, 9, &payload);
    }

    var relocs: std.ArrayList(CodeReloc) = .empty;
    var body = Buffer.init(scratch);
    try count(w, m.defs);
    for (functions) |f| {
        var temporary = std.heap.ArenaAllocator.init(a);
        defer temporary.deinit();
        const first = relocs.items.len;
        try encodeBody(temporary.allocator(), &m, f, &body, &relocs);
        try count(w, body.written().len);
        const base = try u32Size(payload.written().len);
        for (relocs.items[first..]) |*r| r.offset = try std.math.add(u32, r.offset, base);
        try w.writeAll(body.written());
        body.clearRetainingCapacity();
    }
    try section(&out.writer, 10, &payload);

    var symbols = Buffer.init(scratch);
    try count(&symbols.writer, m.symbols.count() + table_import);
    for (m.symbols.keys(), 0..) |name, symbol| {
        const defined = symbol < functions.len;
        const flags: u32 = if (!defined) 0x10 else if (functions[symbol].public) 0x20 else 0x02;
        try indexed(&symbols.writer, 0, flags); // WASM_SYMBOL_TYPE_FUNCTION
        try symbols.writer.writeLeb128(m.functionIndex(@intCast(symbol)));
        if (defined) try blob(&symbols.writer, name);
    }
    if (m.needs_table) {
        try indexed(&symbols.writer, 5, 0x90); // WASM_SYMBOL_TYPE_TABLE, undefined, no-strip
        try symbols.writer.writeByte(0);
    }
    try blob(w, "linking");
    try w.writeByte(2); // linking metadata version
    try section(w, 8, &symbols);
    try section(&out.writer, 0, &payload);

    if (relocs.items.len != 0) {
        try blob(w, "reloc.CODE");
        try w.writeByte(if (has_elements) 5 else 4); // zero-based code section index
        try count(w, relocs.items.len);
        for (relocs.items) |r| {
            try indexed(w, @intFromEnum(r.kind), r.offset);
            try w.writeLeb128(r.index);
        }
        try section(&out.writer, 0, &payload);
    }
    return try out.toOwnedSlice();
}

const TestProgram = struct {
    const funcs = [_]ir.Function{
        // main(n, bias) adds 1..n to bias, via an external add and a private
        // forward-declared wrapper. Slot 4 is overwritten on each iteration.
        .{ .name = "main", .public = true, .params = 2, .returns_value = true, .slots = 5, .body = &.{
            .{ .op = .imm, .dst = 2, .value = 1 },
            .{ .op = .imm, .dst = 3, .value = 0 },
            .{ .op = .gt, .dst = 4, .a = 0, .b = 3 },
            .{ .op = .jump_zero, .a = 4, .target = 7 },
            .{ .op = .call, .symbol = "step", .args = &.{ 1, 0 }, .dst = 1 },
            .{ .op = .sub, .dst = 0, .a = 0, .b = 2 },
            .{ .op = .jump, .target = 2 },
            .{ .op = .call, .symbol = "run_fmt_print_int", .args = &.{1}, .has_value = false },
            .{ .op = .call, .symbol = "run_fmt_newline", .has_value = false },
            .{ .op = .call, .symbol = "run_safepoint", .has_value = false },
            .{ .op = .ret, .a = 1 },
        } },
        .{ .name = "step", .public = false, .params = 2, .returns_value = true, .slots = 2, .body = &.{
            .{ .op = .call, .symbol = "add64", .args = &.{ 0, 1 }, .dst = 0 },
            .{ .op = .ret, .a = 0 },
        } },
        .{ .name = "limit", .public = true, .params = 0, .returns_value = true, .slots = 1, .body = &.{
            .{ .op = .imm, .value = std.math.minInt(i64) },
            .{ .op = .ret },
        } },
        // Two entries into a cycle; the backward conditional is taken once.
        .{ .name = "cycle", .public = true, .params = 1, .returns_value = true, .slots = 3, .body = &.{
            .{ .op = .imm, .dst = 1, .value = 1 },
            .{ .op = .imm, .dst = 2, .value = 0 },
            .{ .op = .jump_zero, .target = 5 },
            .{ .op = .add, .dst = 2, .a = 2, .b = 1 },
            .{ .op = .jump_zero, .target = 7 },
            .{ .op = .imm, .value = 0 },
            .{ .op = .jump_zero, .target = 3 },
            .{ .op = .ret, .a = 2 },
        } },
    };

    const provider = [_]ir.Function{
        .{ .name = "step", .public = false, .params = 0, .returns_value = false, .slots = 0, .body = &.{} },
        .{ .name = "run_fmt_newline", .public = true, .params = 0, .returns_value = false, .slots = 0, .body = &.{} },
        .{ .name = "add64", .public = true, .params = 2, .returns_value = true, .slots = 2, .body = &.{
            .{ .op = .add, .dst = 1, .a = 0, .b = 1 },
            .{ .op = .ret, .a = 1 },
        } },
        .{ .name = "run_fmt_print_int", .public = true, .params = 1, .returns_value = false, .slots = 1, .body = &.{} },
        .{ .name = "run_safepoint", .public = true, .params = 0, .returns_value = false, .slots = 0, .body = &.{} },
    };
};

test "linking-v2 types, visibility and relocation offsets" {
    const a = std.testing.allocator;
    const bytes = try write(a, &TestProgram.funcs);
    defer a.free(bytes);
    var arena = std.heap.ArenaAllocator.init(a);
    defer arena.deinit();
    const obj = try object.parse(arena.allocator(), bytes);
    try std.testing.expectEqual(@as(usize, 4), obj.imports.items.len);
    try std.testing.expectEqualStrings("run_fmt_print_int", obj.imports.items[0].field);
    try std.testing.expectEqualSlices(u8, "\x60\x01\x7e\x00", obj.types.items[obj.imports.items[0].ty]);
    try std.testing.expectEqualSlices(u8, "\x60\x00\x00", obj.types.items[obj.imports.items[2].ty]);
    try std.testing.expectEqualSlices(u8, "\x60\x02\x7e\x7e\x01\x7e", obj.types.items[obj.imports.items[3].ty]);
    try std.testing.expect(obj.symbols.items[1].local);
    try std.testing.expectEqualStrings("step", obj.symbols.items[1].name);
    try std.testing.expectEqual(@as(usize, 3), obj.exports.items.len);
    try std.testing.expectEqual(@as(usize, 5), obj.relocs.items.len);
    for (obj.relocs.items, [_]u32{ 1, 4, 5, 6, 7 }) |r, symbol| {
        try std.testing.expectEqual(symbol, r.index);
        try std.testing.expectEqual(.function_index_leb, r.kind);
        const chunk = obj.code.items[@intFromBool(symbol == 7)];
        const pos = r.offset - chunk.offset;
        try std.testing.expectEqual(@as(u8, 0x10), chunk.bytes[pos - 1]);
        var reader = std.Io.Reader.fixed(chunk.bytes[pos..][0..5]);
        try std.testing.expectEqual(obj.symbols.items[symbol].index, try reader.takeLeb128(u32));
        try std.testing.expectEqual(@as(usize, 0), reader.bufferedLen());
    }
}

test "reject malformed IR and inconsistent defined and external signatures" {
    const a = std.testing.allocator;
    var f = TestProgram.funcs[2];
    try std.testing.expectError(error.DuplicateDefinition, write(a, &.{ f, f }));
    f.body = &.{.{ .op = .jump, .target = 1 }};
    try std.testing.expectError(error.InvalidBranchTarget, write(a, &.{f}));
    f.body = &.{.{ .op = .jump_zero, .target = 0 }};
    try std.testing.expectError(error.MissingReturn, write(a, &.{f}));
    f.body = &.{.{ .op = .ret, .a = 1 }};
    try std.testing.expectError(error.InvalidSlot, write(a, &.{f}));
    f.body = &.{.{ .op = .ret, .has_value = false }};
    try std.testing.expectError(error.ReturnTypeMismatch, write(a, &.{f}));
    f.body = &.{.{ .op = .call, .symbol = f.name, .args = &.{0} }};
    try std.testing.expectError(error.FunctionSignatureMismatch, write(a, &.{f}));
    f.body = &.{ .{ .op = .call, .symbol = "foreign" }, .{ .op = .call, .symbol = "foreign", .has_value = false } };
    try std.testing.expectError(error.FunctionSignatureMismatch, write(a, &.{f}));
    f.body = &.{};
    f.params = 2;
    try std.testing.expectError(error.InvalidParameterCount, write(a, &.{f}));
    f.slots = std.math.maxInt(u32);
    f.params = f.slots;
    try std.testing.expectError(error.ObjectTooLarge, write(a, &.{f}));
    f.name = "\xff";
    try std.testing.expectError(error.InvalidSymbolName, write(a, &.{f}));
    f.name = "memory";
    try std.testing.expectError(error.ReservedExport, write(a, &.{f}));
}

test "indirect-only objects declare a table and relocate an otherwise absent function type" {
    const a = std.testing.allocator;
    var arena = std.heap.ArenaAllocator.init(a);
    defer arena.deinit();
    const parse = @import("native_module.zig").parse;
    const funcs = try parse(arena.allocator(), "run-native 1\nfn invoke 1 2 0 2\nindirect 0 0 1\nret 0\nend\n");
    const bytes = try write(a, funcs);
    defer a.free(bytes);
    const obj = try object.parse(arena.allocator(), bytes);
    try std.testing.expect(obj.has_table);
    try std.testing.expectEqual(1, obj.table_min);
    try std.testing.expectEqual(0, obj.elements.items.len);
    try std.testing.expectEqual(2, obj.relocs.items.len);
    const ty = obj.relocs.items[0];
    const table = obj.relocs.items[1];
    try std.testing.expectEqual(.type_index_leb, ty.kind);
    try std.testing.expectEqualSlices(u8, "\x60\x01\x7e\x00", obj.types.items[ty.index]);
    try std.testing.expectEqual(.table_number_leb, table.kind);
    try std.testing.expectEqualStrings("__indirect_function_table", obj.symbols.items[table.index].name);
}

test "duplicate addresses share one nonzero table element despite preceding function imports" {
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const source =
        \\run-native 1
        \\fn read 1 0 1 2
        \\call external 0
        \\addr 0 f
        \\addr 1 f
        \\eq 0 0 1
        \\ret 1 0
        \\end
        \\fn f 0 0 0 0
        \\ret 0
        \\end
    ;
    const obj = try object.parse(a, try write(a, try @import("native_module.zig").parse(a, source)));
    try std.testing.expectEqualSlices(u32, &.{2}, obj.elements.items);
    try std.testing.expectEqual(2, obj.table_min);
    try std.testing.expectEqual(3, obj.relocs.items.len);
    for (obj.relocs.items[1..]) |rel| {
        try std.testing.expectEqual(.table_index_sleb, rel.kind);
        try std.testing.expectEqualStrings("f", obj.symbols.items[rel.index].name);
        const chunk = obj.code.items[0];
        const pos = rel.offset - chunk.offset;
        try std.testing.expectEqualSlices(u8, "\x41\x81\x80\x80\x80\x00\xad", chunk.bytes[pos - 1 ..][0..7]);
    }
}

test "Node executes the object and the Run-linked module for both wasm32 targets" {
    const io = std.testing.io;
    var arena = std.heap.ArenaAllocator.init(std.testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var tmp = std.testing.tmpDir(.{});
    defer tmp.cleanup();
    const dir = try tmp.dir.realPathFileAlloc(io, ".", a);
    const app = try std.fs.path.join(a, &.{ dir, "app.o" });
    const lib = try std.fs.path.join(a, &.{ dir, "provider.o" });
    const wasm = try std.fs.path.join(a, &.{ dir, "linked.wasm" });
    var funcs: std.ArrayList(ir.Function) = .empty;
    try funcs.appendSlice(a, &TestProgram.funcs);
    const binary_ops = [_]ir.Op{ .eq, .ne, .ult, .uge, .lt, .le, .gt, .ge, .add, .sub, .mul, .mul_high, .bit_and, .bit_or, .bit_xor };
    for (binary_ops) |op| {
        const body = try a.dupe(ir.Inst, &.{ .{ .op = op, .a = 0, .b = 1 }, .{ .op = .ret } });
        try funcs.append(a, .{ .name = @tagName(op), .public = true, .params = 2, .slots = 2, .returns_value = true, .body = body });
    }
    // Exercise multi-byte symbol, local and type-vector indices, and a call
    // relocation following a multi-byte body size and function-vector count.
    while (funcs.items.len < 128) {
        var filler = TestProgram.provider[0];
        filler.name = try std.fmt.allocPrint(a, "local_{d}", .{funcs.items.len});
        try funcs.append(a, filler);
    }
    const args = try a.alloc(u32, 130);
    for (args, 0..) |*arg, i| arg.* = @intCast(i);
    try funcs.append(a, .{ .name = "wide", .public = true, .params = 1, .slots = 130, .returns_value = true, .body = &.{
        .{ .op = .jump_zero, .target = 3 },
        .{ .op = .imm, .dst = 129, .value = 10 },
        .{ .op = .jump, .target = 4 },
        .{ .op = .imm, .dst = 129, .value = 20 },
        .{ .op = .call, .symbol = "last", .args = args },
        .{ .op = .ret },
    } });
    try funcs.append(a, .{ .name = "last", .public = false, .params = 130, .slots = 130, .returns_value = true, .body = &.{.{ .op = .ret, .a = 129 }} });
    // Each object has a different local "step". Reversing the input order
    // must rebase both the address and the indirect call's signature.
    try funcs.append(a, .{ .name = "stepPtr", .public = true, .params = 0, .slots = 1, .returns_value = true, .body = &.{
        .{ .op = .addr, .symbol = "step" }, .{ .op = .ret },
    } });
    try funcs.append(a, .{ .name = "invoke", .public = true, .params = 3, .slots = 3, .returns_value = true, .body = &.{
        .{ .op = .indirect, .a = 0, .args = &.{ 1, 2 } }, .{ .op = .ret },
    } });
    const provider = TestProgram.provider ++ [_]ir.Function{
        .{ .name = "voidPtr", .public = true, .params = 0, .slots = 1, .returns_value = true, .body = &.{
            .{ .op = .addr, .symbol = "step" }, .{ .op = .ret },
        } },
        .{ .name = "invokeVoid", .public = true, .params = 1, .slots = 1, .returns_value = false, .body = &.{
            .{ .op = .indirect, .has_value = false }, .{ .op = .ret, .has_value = false },
        } },
    };
    try tmp.dir.writeFile(io, .{ .sub_path = "app.o", .data = try write(a, funcs.items) });
    try tmp.dir.writeFile(io, .{ .sub_path = "provider.o", .data = try write(a, &provider) });
    const link_target = @import("link_target.zig");
    for ([_][]const u8{ "wasm32-wasi", "wasm32-freestanding" }, 0..) |triple, index| {
        const inputs: []const []const u8 = if (index == 0) &.{ app, lib } else &.{ lib, app };
        try link_target.link(io, a, try link_target.Target.parse(triple), false, wasm, "", inputs);
        const script =
            \\const assert = require('node:assert/strict');
            \\const load = p => new WebAssembly.Module(require('node:fs').readFileSync(p));
            \\const log = [];
            \\const env = {__indirect_function_table:new WebAssembly.Table({element:"anyfunc", initial:2}),
            \\  add64:(a,b)=>a+b, run_fmt_print_int:v=>log.push(v),
            \\  run_fmt_newline:()=>log.push('newline'), run_safepoint:()=>log.push('poll')};
            \\const direct = new WebAssembly.Instance(load(process.argv[1]), {env}).exports;
            \\const mod = load(process.argv[2]);
            \\assert.deepEqual(WebAssembly.Module.imports(mod), []);
            \\const linked = new WebAssembly.Instance(mod).exports;
            \\assert.notEqual(linked.stepPtr(), linked.voidPtr());
            \\assert.equal(linked.invokeVoid(linked.voidPtr()), undefined);
            \\assert.throws(()=>linked.invokeVoid(linked.stepPtr()), WebAssembly.RuntimeError);
            \\for (const x of [direct, linked]) {
            \\  assert.equal(x.invoke(x.stepPtr(), 40n, 2n), 42n);
            \\  assert.throws(()=>x.invoke(0n, 40n, 2n), WebAssembly.RuntimeError);
            \\  assert.equal(x.step, undefined);
            \\  assert.equal(x.limit(), -(1n<<63n));
            \\  assert.equal(x.cycle(0n), 1n); assert.equal(x.cycle(5n), 2n);
            \\  assert.equal(x.wide(0n), 20n); assert.equal(x.wide(1n), 10n);
            \\  assert.equal(x.main(10n, 1n<<55n), (1n<<55n)+55n);
            \\  const a = -(1n<<45n)-1n, b = 5n;
            \\  const values = {eq:a===b, ne:a!==b, lt:a<b, le:a<=b, gt:a>b, ge:a>=b, ult:BigInt.asUintN(64,a)<b, uge:BigInt.asUintN(64,a)>=b,
            \\    add:a+b, sub:a-b, mul:a*b, bit_and:a&b, bit_or:a|b, bit_xor:a^b};
            \\  for (const [op, expected] of Object.entries(values)) assert.equal(x[op](a,b), BigInt(expected));
            \\  assert.equal(x.mul(1n<<62n, 2n), -(1n<<63n));
            \\  assert.equal(x.mul_high(-1n, -1n), -2n);
            \\  assert.equal(x.mul_high(a, b), (BigInt.asUintN(64, a)*b)>>64n);
            \\}
            \\assert.deepEqual(log, [(1n<<55n)+55n, 'newline', 'poll']);
        ;
        const result = std.process.run(a, io, .{
            .argv = &.{ "node", "-e", script, app, wasm },
            .expand_arg0 = .expand,
        }) catch |err| switch (err) {
            error.FileNotFound => return error.SkipZigTest,
            else => return err,
        };
        if (result.term != .exited or result.term.exited != 0) {
            std.debug.print("{s}\n", .{result.stderr});
            return error.NodeValidationFailed;
        }
    }
}
