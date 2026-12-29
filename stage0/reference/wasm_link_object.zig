//! LLVM WebAssembly linking-v2 object reader. Offsets in relocation records
//! are relative to section payloads, including their vector/entry headers.
const std = @import("std");
const A = std.mem.Allocator;
const List = std.ArrayList;
const R = std.Io.Reader;
pub const header = "\x00asm\x01\x00\x00\x00";
pub fn same(x: []const u8, y: []const u8) bool {
    return std.mem.eql(u8, x, y);
}
fn num(r: *R) !u32 {
    return r.takeLeb128(u32);
}
fn blob(r: *R) ![]const u8 {
    return r.take(try num(r));
}
fn byteIs(r: *R, value: u8) !void {
    if (try r.takeByte() != value) return error.UnsupportedObjectEncoding;
}
fn end(r: *R) !void {
    if (r.bufferedLen() != 0) return error.MalformedObject;
}
fn at(comptime T: type, xs: []const T, i: usize) !T {
    if (i >= xs.len) return error.InvalidObjectIndex;
    return xs[i];
}
const SymbolKind = enum(u8) { function, data, global, section, tag, table };
pub const Symbol = struct {
    kind: SymbolKind,
    name: []const u8 = "",
    index: u32 = 0,
    offset: u32 = 0,
    local: bool,
    weak: bool,
    undefined: bool,
    explicit: bool,
};
pub const Chunk = struct {
    offset: usize,
    bytes: []u8,
    addr: u32 = 0,
};
pub const Import = struct { module: []const u8, field: []const u8, ty: u32 };
pub const RelocKind = enum(u8) {
    function_index_leb = 0,
    table_index_sleb = 1,
    table_index_i32 = 2,
    memory_addr_leb = 3,
    memory_addr_sleb = 4,
    memory_addr_i32 = 5,
    type_index_leb = 6,
    global_index_leb = 7,
    table_number_leb = 20,
};
pub const Reloc = struct { data: bool, kind: RelocKind, offset: u32, index: u32, addend: i32 };
pub const Object = struct {
    types: List([]const u8) = .empty,
    imports: List(Import) = .empty,
    functions: List(u32) = .empty,
    code: List(Chunk) = .empty,
    data: List(Chunk) = .empty,
    alignment: List(u32) = .empty,
    symbols: List(Symbol) = .empty,
    relocs: List(Reloc) = .empty,
    constructors: List(struct { priority: u32, index: u32 }) = .empty,
    exports: List(struct { name: []const u8, index: u32 }) = .empty,
    elements: List(u32) = .empty,
    globals: List([]const u8) = .empty,
    has_table: bool = false,
    has_memory: bool = false,
    memory_min: u32 = 0,
    table_min: u32 = 0,
    // Maps are assigned by the linker after collecting all objects.
    type_base: u32 = 0,
    func_base: u32 = 0,

    pub fn signature(o: *const Object, index: u32) !u32 {
        if (index < o.imports.items.len) return o.imports.items[index].ty;
        return at(u32, o.functions.items, index - o.imports.items.len);
    }

    fn readImports(o: *Object, a: A, r: *R) !void {
        for (0..try num(r)) |_| {
            const module = try blob(r);
            const field = try blob(r);
            switch (try r.takeByte()) {
                0 => {
                    const ty = try num(r);
                    _ = try at([]const u8, o.types.items, ty);
                    try o.imports.append(a, .{ .module = module, .field = field, .ty = ty });
                },
                1 => {
                    if (o.has_table or !same(module, "env") or !same(field, "__indirect_function_table")) return error.UnsupportedTable;
                    try byteIs(r, 0x70);
                    try byteIs(r, 0);
                    o.table_min = try num(r);
                    o.has_table = true;
                },
                2 => {
                    if (o.has_memory or !same(module, "env") or !same(field, "__linear_memory")) return error.UnsupportedMemory;
                    const limits = try num(r);
                    if (limits & 4 != 0) return error.UnsupportedMemory64;
                    if (limits != 0) return error.UnsupportedMemoryLimits;
                    o.memory_min = try num(r);
                    o.has_memory = true;
                },
                3 => {
                    if (!same(module, "env") or (!same(field, "__stack_pointer") and !same(field, "__tls_base"))) return error.UnsupportedGlobal;
                    try o.globals.append(a, field);
                    try byteIs(r, 0x7f);
                    const mutable = try r.takeByte();
                    if (mutable > 1 or (same(field, "__stack_pointer") and mutable != 1)) return error.UnsupportedGlobal;
                },
                else => return error.UnsupportedImport,
            }
        }
    }

    fn readSymbols(o: *Object, a: A, r: *R) !void {
        for (0..try num(r)) |_| {
            const kind = std.enums.fromInt(SymbolKind, try r.takeByte()) orelse return error.UnsupportedSymbol;
            const flags = try num(r);
            if (flags & ~@as(u32, 0xf7) != 0) return error.UnsupportedSymbolFlags; // reject TLS and absolute symbols
            var s = Symbol{ .kind = kind, .weak = flags & 1 != 0, .local = flags & 2 != 0, .undefined = flags & 16 != 0, .explicit = flags & 64 != 0 };
            if (s.undefined and s.local) return error.MalformedObject;
            switch (kind) {
                .section => s.index = try num(r), // DWARF relocations are discarded
                .function, .table, .global => {
                    s.index = try num(r);
                    const imported_name = switch (kind) {
                        .function => blk: {
                            _ = try o.signature(s.index);
                            if ((s.index < o.imports.items.len) != s.undefined) return error.InvalidFunctionSymbol;
                            break :blk if (s.undefined) o.imports.items[s.index].field else "";
                        },
                        .global => if (s.undefined) try at([]const u8, o.globals.items, s.index) else return error.UnsupportedGlobal,
                        .table => if (o.has_table and s.undefined and s.index == 0) "__indirect_function_table" else return error.UnsupportedTable,
                        else => unreachable,
                    };
                    s.name = if (!s.undefined or s.explicit) try blob(r) else imported_name;
                },
                .data => {
                    s.name = try blob(r);
                    if (!s.undefined) {
                        s.index = try num(r);
                        s.offset = try num(r);
                        const size = try num(r);
                        const seg = try at(Chunk, o.data.items, s.index);
                        if (@as(u64, s.offset) + size > seg.bytes.len) return error.InvalidDataSymbol;
                    }
                },
                .tag => return error.UnsupportedExceptionTag,
            }
            try o.symbols.append(a, s);
        }
    }

    fn linking(o: *Object, a: A, r: *R) !void {
        if (try num(r) != 2) return error.UnsupportedLinkingVersion;
        var seen: u16 = 0;
        while (r.bufferedLen() != 0) {
            const id = try r.takeByte();
            var sub = R.fixed(try blob(r));
            if (id >= 16) return error.UnsupportedLinkingSubsection;
            const mask = @as(u16, 1) << @intCast(id);
            if (seen & mask != 0) return error.MalformedObject;
            seen |= mask;
            switch (id) {
                8 => try o.readSymbols(a, &sub),
                5 => for (0..try num(&sub)) |_| {
                    _ = try blob(&sub);
                    const power = try num(&sub);
                    if (power > 30 or try num(&sub) & ~@as(u32, 1) != 0) return error.UnsupportedSegment;
                    try o.alignment.append(a, @as(u32, 1) << @intCast(power));
                },
                6 => for (0..try num(&sub)) |_| try o.constructors.append(a, .{ .priority = try num(&sub), .index = try num(&sub) }),
                7 => return error.UnsupportedComdat,
                else => return error.UnsupportedLinkingSubsection,
            }
            try end(&sub);
        }
    }
};
const Section = struct { id: u8, name: []const u8 = "" };
fn constOffset(r: *R) !void {
    try byteIs(r, 0x41);
    _ = try r.takeLeb128(i32);
    try byteIs(r, 0xb);
}
fn chunk(a: A, r: *R) !Chunk {
    const bytes = try blob(r);
    return .{ .bytes = try a.dupe(u8, bytes), .offset = r.seek - bytes.len };
}

pub fn parse(a: A, bytes: []const u8) !Object {
    if (std.mem.startsWith(u8, bytes, "!<arch>\n") or std.mem.startsWith(u8, bytes, "!<thin>\n")) return error.UnsupportedWasmArchive;
    if (!std.mem.startsWith(u8, bytes, header)) return error.ExpectedWasmObject;
    var file = R.fixed(bytes[header.len..]);
    var sections: List(Section) = .empty;
    var o: Object = .{};
    var linked = false;
    var seen: u16 = 0;
    var data_count: ?u32 = null;
    while (file.bufferedLen() != 0) {
        const id = try file.takeByte();
        var r = R.fixed(try blob(&file));
        const name = if (id == 0) try blob(&r) else "";
        if (id > 12) return error.UnsupportedSection;
        const mask = @as(u16, 1) << @intCast(id);
        if (id != 0 and seen & mask != 0) return error.DuplicateSection;
        seen |= mask;
        switch (id) {
            0 => if (same(name, "linking")) {
                if (linked) return error.DuplicateSection;
                try o.linking(a, &r);
                linked = true;
            } else if (std.mem.startsWith(u8, name, "reloc.")) {
                const target = try at(Section, sections.items, try num(&r));
                if (target.id == 10 or target.id == 11) {
                    if (!same(name, if (target.id == 10) "reloc.CODE" else "reloc.DATA")) return error.InvalidRelocationTarget;
                    for (0..try num(&r)) |_| {
                        const kind = std.enums.fromInt(RelocKind, try r.takeByte()) orelse return error.UnsupportedRelocation;
                        const offset = try num(&r);
                        const index = try num(&r);
                        const addend: i32 = switch (kind) {
                            .memory_addr_leb, .memory_addr_sleb, .memory_addr_i32 => try r.takeLeb128(i32),
                            else => 0,
                        };
                        try o.relocs.append(a, .{ .kind = kind, .offset = offset, .index = index, .data = target.id == 11, .addend = addend });
                    }
                } else if (target.id == 0 and std.mem.startsWith(u8, target.name, ".debug_")) r.toss(r.bufferedLen()) else return error.UnsupportedRelocationTarget;
            } else if (same(name, "target_features")) {
                for (0..try num(&r)) |_| {
                    const prefix = try r.takeByte();
                    const feature = try blob(&r);
                    if (prefix == '+' and (same(feature, "memory64") or same(feature, "atomics") or same(feature, "multimemory"))) return error.UnsupportedTargetFeature;
                }
            } else if (std.mem.startsWith(u8, name, ".debug_") or same(name, "producers") or same(name, "name") or same(name, "sourceMappingURL")) r.toss(r.bufferedLen()) else return error.UnsupportedCustomSection,
            1 => for (0..try num(&r)) |_| {
                const start = r.seek;
                try byteIs(&r, 0x60);
                for (0..2) |_| {
                    for (try blob(&r)) |ty| switch (ty) {
                        0x7b...0x7f, 0x70, 0x6f => {},
                        else => return error.UnsupportedValueType,
                    };
                }
                try o.types.append(a, r.buffer[start..r.seek]);
            },
            2 => try o.readImports(a, &r),
            3 => for (0..try num(&r)) |_| {
                const ty = try num(&r);
                _ = try at([]const u8, o.types.items, ty);
                try o.functions.append(a, ty);
            },
            7 => for (0..try num(&r)) |_| {
                const export_name = try blob(&r);
                if (try r.takeByte() != 0) return error.UnsupportedExport;
                const index = try num(&r);
                _ = try o.signature(index);
                try o.exports.append(a, .{ .name = export_name, .index = index });
            },
            9 => for (0..try num(&r)) |_| {
                // LLVM's active funcref list. Rebuild a canonical table from
                // table-index relocations (null occupies slot zero).
                try byteIs(&r, 0);
                try constOffset(&r);
                for (0..try num(&r)) |_| {
                    const index = try num(&r);
                    _ = try o.signature(index);
                    try o.elements.append(a, index);
                }
            },
            10 => for (0..try num(&r)) |_| try o.code.append(a, try chunk(a, &r)),
            11 => for (0..try num(&r)) |_| {
                try byteIs(&r, 0);
                try constOffset(&r);
                try o.data.append(a, try chunk(a, &r));
            },
            12 => data_count = try num(&r),
            else => return error.UnsupportedSection,
        }
        try end(&r);
        try sections.append(a, .{ .id = id, .name = name });
    }
    if (!linked) return error.ExpectedRelocatableObject;
    if (o.code.items.len != o.functions.items.len or o.data.items.len != o.alignment.items.len or (data_count orelse o.data.items.len) != o.data.items.len) return error.MalformedObject;
    return o;
}
