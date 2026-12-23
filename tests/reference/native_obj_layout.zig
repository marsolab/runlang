//! Common text layout and symbol indexing. All on-disk offsets in the
//! supported object formats fit in 32 bits (including 64-bit Mach-O).
const std = @import("std");
const address = @import("native_address.zig");
const Code = @import("native_ir.zig").Code;
const Arch = std.Target.Cpu.Arch;
const A = std.mem.Allocator;

pub fn narrow(n: usize) !u32 {
    return std.math.cast(u32, n) orelse error.ObjectTooLarge;
}

pub const Buffer = struct {
    a: A,
    data: std.ArrayList(u8) = .empty,

    pub fn pos(b: Buffer) u32 {
        return @intCast(b.data.items.len);
    }

    pub fn reserve(b: *Buffer, size: usize) !u32 {
        const start = b.pos();
        if (size > std.math.maxInt(u32) - start) return error.ObjectTooLarge;
        try b.data.appendNTimes(b.a, 0, size);
        return start;
    }

    pub fn pad(b: *Buffer, alignment: u32) !void {
        _ = try b.reserve((0 -% b.pos()) % alignment);
    }

    pub fn append(b: *Buffer, bytes: []const u8) !u32 {
        const start = try b.reserve(bytes.len);
        @memcpy(b.data.items[start..], bytes);
        return start;
    }

    pub fn put(b: *Buffer, comptime T: type, pos_: usize, value: T) void {
        std.mem.writeInt(T, b.data.items[pos_..][0..@sizeOf(T)], value, .little);
    }

    // Write the fields at their ABI offsets, keeping all padding zeroed.
    pub fn record(b: *Buffer, offset: usize, value: anytype) void {
        const T = @TypeOf(value);
        inline for (std.meta.fields(T)) |field| {
            const where = offset + @offsetOf(T, field.name);
            const v = @field(value, field.name);
            switch (@typeInfo(field.type)) {
                .int => b.put(field.type, where, v),
                .@"enum" => |e| b.put(e.tag_type, where, @intFromEnum(v)),
                .array => @memcpy(b.data.items[where..][0..v.len], &v),
                .@"struct" => |s| b.put(s.backing_integer.?, where, @bitCast(v)),
                else => @compileError("unsupported object field"),
            }
        }
    }

    pub fn addRecord(b: *Buffer, value: anytype) !void {
        const start = try b.reserve(@sizeOf(@TypeOf(value)));
        b.record(start, value);
    }

    pub fn string(b: *Buffer, name: []const u8) !u32 {
        const start = try b.append(name);
        _ = try b.reserve(1);
        return start;
    }
};

pub const Binding = enum { local, public, undef };
pub const Symbol = struct {
    name: []const u8,
    binding: Binding,
    offset: u32,
    size: u32,
    literal: bool = false,
};
pub const Fixup = struct {
    offset: u32,
    symbol: u32,
    call: bool,
    kind: enum { branch, address, relative, page, page_offset } = .branch,

    fn ascending(_: void, a: Fixup, b: Fixup) bool {
        return a.offset < b.offset;
    }
};

fn validateName(name: []const u8) !void {
    if (name.len == 0 or std.mem.indexOfScalar(u8, name, 0) != null) return error.InvalidSymbolName;
}

fn isCall(arch: Arch, bytes: []const u8, offset: usize) !bool {
    if (offset > bytes.len or bytes.len - offset < 4) return error.InvalidRelocationOffset;
    const word = std.mem.readInt(u32, bytes[offset..][0..4], .little);
    if (arch == .x86 or arch == .x86_64) {
        if (word != 0 or offset == 0) return error.InvalidBranchEncoding;
        return switch (bytes[offset - 1]) {
            0xe8 => true,
            0xe9 => false,
            0x80...0x8f => if (offset >= 2 and bytes[offset - 2] == 0x0f) false else error.InvalidBranchEncoding,
            else => error.InvalidBranchEncoding,
        };
    }
    if (offset % 4 != 0) return error.InvalidRelocationOffset;
    return switch (arch) {
        .aarch64 => switch (word) {
            0x94000000 => true,
            0x14000000 => false,
            else => error.InvalidBranchEncoding,
        },
        // A32 B/BL, not Thumb or BLX. Conditional BL uses JUMP24 per AAELF32.
        .arm => if ((word & 0x0effffff) == 0x0a000000 and word >> 28 != 15)
            word == 0xeb000000
        else
            error.InvalidBranchEncoding,
        else => error.UnsupportedArchitecture,
    };
}

const LiteralEntries = struct {
    bytes: []const u8,
    table: bool,

    fn next(it: *LiteralEntries) !?[]const u8 {
        if (it.bytes.len == 0) return null;
        if (!it.table) {
            const text = it.bytes;
            it.bytes = "";
            return text;
        }
        if (it.bytes.len < 4) return error.InvalidStringLiteral;
        const n = std.mem.readInt(u32, it.bytes[0..4], .little);
        it.bytes = it.bytes[4..];
        if (n == 0 or n > it.bytes.len) return error.InvalidStringLiteral;
        const text = it.bytes[0..n];
        it.bytes = it.bytes[n..];
        return text;
    }
};

pub const Layout = struct {
    arch: Arch,
    addresses: []const Fixup,
    functions: []const Code,
    text_size: u32,
    literals: []const u8,
    symbols: []const Symbol,
    relocs: []const Fixup,
    locals: u32,
    defined: u32,

    pub fn appendText(plan: Layout, out: *Buffer) !u32 {
        const start = try out.reserve(plan.text_size);
        var pos = start;
        for (plan.functions) |f| {
            @memcpy(out.data.items[pos..][0..f.bytes.len], f.bytes);
            pos += @intCast(f.bytes.len);
        }
        for (plan.addresses) |r| {
            try address.patch(plan.arch, out.data.items[start..], r.offset, plan.symbols[r.symbol].offset);
        }
        return start;
    }

    pub fn init(a: A, arch: Arch, functions: []const Code) !Layout {
        var text_size: u32 = 0;
        var symbols: std.ArrayList(Symbol) = .empty;
        var indices: std.StringHashMapUnmanaged(u32) = .empty;
        var relocs: std.ArrayList(Fixup) = .empty;
        const arm = arch == .arm or arch == .aarch64;
        const offsets = try a.alloc(u32, functions.len);
        for (functions, offsets) |f, *off| {
            if (f.bytes.len == 0 or (arm and f.bytes.len % 4 != 0)) return error.InvalidFunctionSize;
            off.* = text_size;
            text_size = try std.math.add(u32, text_size, try narrow(f.bytes.len));
        }
        // Intern in first-use order. Each descriptor has the same layout
        // as NativeString in the Run runtime, with a zero reference count
        // reserved for immutable storage. Empty strings are the word zero.
        var pool: Buffer = .{ .a = a };
        var strings: std.StringHashMapUnmanaged(u32) = .empty;
        var tables: std.StringHashMapUnmanaged(u32) = .empty;
        for (functions) |f| {
            for (f.relocs) |r| {
                if (r.kind != .literal and r.kind != .literal_table) continue;
                if (arch != .x86_64 and arch != .aarch64) return error.UnsupportedLiteralTarget;
                if (r.symbol.len == 0) return error.InvalidStringLiteral;
                const table = r.kind == .literal_table;
                if (table and tables.contains(r.symbol)) continue;
                var entries: LiteralEntries = .{ .bytes = r.symbol, .table = table };
                while (try entries.next()) |text| {
                    const entry = try strings.getOrPut(a, text);
                    if (entry.found_existing) continue;
                    const index = try narrow(symbols.items.len);
                    entry.value_ptr.* = index;
                    try pool.pad(8);
                    const where = try pool.reserve(16);
                    pool.put(u64, where + 8, text.len);
                    _ = try pool.append(text);
                    try symbols.append(a, .{
                        .name = try std.fmt.allocPrint(a, ".Lrun.str.{d}", .{index}),
                        .binding = .local,
                        .offset = where,
                        .size = pool.pos() - where,
                        .literal = true,
                    });
                }
                if (!table) continue;
                // Put the table after its descriptors. Mach-O, ELF and COFF
                // keep this section together, so one reference to the base
                // suffices and every displacement is an unsigned word.
                const index = try narrow(symbols.items.len);
                try tables.put(a, r.symbol, index);
                try pool.pad(4);
                const where = pool.pos();
                entries.bytes = r.symbol;
                while (try entries.next()) |text| {
                    const target = symbols.items[strings.get(text).?].offset;
                    const slot = try pool.reserve(4);
                    pool.put(u32, slot, where - target);
                }
                try symbols.append(a, .{
                    .name = try std.fmt.allocPrint(a, ".Lrun.table.{d}", .{index}),
                    .binding = .local,
                    .offset = where,
                    .size = pool.pos() - where,
                    .literal = true,
                });
            }
        }
        var locals: u32 = 0;
        for ([_]bool{ false, true }) |public| {
            for (functions, offsets) |f, off| {
                if (f.public != public) continue;
                try validateName(f.name);
                const entry = try indices.getOrPut(a, f.name);
                if (entry.found_existing) return error.DuplicateSymbol;
                entry.value_ptr.* = try narrow(symbols.items.len);
                try symbols.append(a, .{ .name = f.name, .binding = if (public) .public else .local, .offset = off, .size = try narrow(f.bytes.len) });
            }
            if (!public) locals = try narrow(symbols.items.len);
        }
        const defined = try narrow(symbols.items.len);
        for (functions, offsets) |f, off| {
            for (f.relocs) |r| {
                if (r.kind == .literal or r.kind == .literal_table) {
                    if (r.offset >= f.bytes.len or (arm and r.offset % 4 != 0)) return error.InvalidRelocationOffset;
                    if (!std.mem.startsWith(u8, f.bytes[r.offset..], address.literal(arch))) return error.InvalidAddressEncoding;
                    const idx = if (r.kind == .literal) strings.get(r.symbol).? else tables.get(r.symbol).?;
                    if (arm) {
                        try relocs.append(a, .{ .offset = off + r.offset, .symbol = idx, .call = false, .kind = .page });
                        try relocs.append(a, .{ .offset = off + r.offset + 4, .symbol = idx, .call = false, .kind = .page_offset });
                    } else {
                        try relocs.append(a, .{ .offset = off + r.offset + 3, .symbol = idx, .call = false, .kind = .relative });
                    }
                    continue;
                }
                try validateName(r.symbol);
                if (r.kind == .address) {
                    const idx = indices.get(r.symbol) orelse return error.UndefinedFunctionAddress;
                    if (idx >= defined) return error.UndefinedFunctionAddress;
                    if (r.offset >= f.bytes.len or (arm and r.offset % 4 != 0)) return error.InvalidRelocationOffset;
                    if (!std.mem.startsWith(u8, f.bytes[r.offset..], address.template(arch))) return error.InvalidAddressEncoding;
                    try relocs.append(a, .{ .offset = off + r.offset, .symbol = idx, .call = false, .kind = .address });
                    continue;
                }
                const call = try isCall(arch, f.bytes, r.offset);
                const entry = try indices.getOrPut(a, r.symbol);
                if (!entry.found_existing) {
                    entry.value_ptr.* = try narrow(symbols.items.len);
                    try symbols.append(a, .{ .name = r.symbol, .binding = .undef, .offset = 0, .size = 0 });
                }
                try relocs.append(a, .{ .offset = off + r.offset, .symbol = entry.value_ptr.*, .call = call });
            }
        }
        std.mem.sort(Fixup, relocs.items, {}, Fixup.ascending);
        // Check overlap before separating section-local patches from the
        // branch relocations that go in the object file.
        var addresses: std.ArrayList(Fixup) = .empty;
        var kept: usize = 0;
        var end: u32 = 0;
        for (relocs.items) |r| {
            if (r.offset < end) return error.OverlappingRelocations;
            if (r.kind == .address) {
                end = r.offset + try narrow(address.template(arch).len);
                try addresses.append(a, r);
            } else {
                end = r.offset + 4;
                relocs.items[kept] = r;
                kept += 1;
            }
        }
        return .{ .arch = arch, .functions = functions, .text_size = text_size, .literals = pool.data.items, .symbols = symbols.items, .relocs = relocs.items[0..kept], .addresses = addresses.items, .locals = locals, .defined = defined };
    }
};
