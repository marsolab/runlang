//! In-process final linker for the wasm32 LLVM linking-v2 object subset.
const std = @import("std");
const object = @import("wasm_link_object.zig");
const A = std.mem.Allocator;
const Buffer = std.Io.Writer.Allocating;
const Writer = std.Io.Writer;
const Sym = object.Symbol;
const Obj = object.Object;

fn uint(w: *Writer, n: usize) !void {
    try w.writeLeb128(std.math.cast(u32, n) orelse return error.OutputTooLarge);
}
fn bytes(w: *Writer, s: []const u8) !void {
    try uint(w, s.len);
    try w.writeAll(s);
}
fn section(w: *Writer, id: u8, body: *Buffer) !void {
    try w.writeByte(id);
    try bytes(w, body.written());
    body.clearRetainingCapacity();
}
fn offsetExpr(w: *Writer, n: u32) !void {
    try w.writeByte(0x41);
    try w.writeLeb128(@as(i32, @bitCast(n)));
    try w.writeByte(0xb);
}
const Def = struct { obj: *Obj, sym: Sym };
const Host = struct { module: []const u8, field: []const u8, ty: u32, sig: []const u8 };
fn undefinedSymbol(name: []const u8) error{UndefinedSymbol} {
    std.log.err("undefined wasm symbol: {s}", .{name});
    return error.UndefinedSymbol;
}
const Linker = struct {
    a: A,
    objects: []Obj,
    defs: std.StringHashMapUnmanaged(Def) = .empty,
    hosts: std.StringArrayHashMapUnmanaged(Host) = .empty,
    table: std.AutoArrayHashMapUnmanaged(u32, void) = .empty,
    exports: std.StringArrayHashMapUnmanaged(u32) = .empty,
    ntypes: u32 = 0,
    nfuncs: u32 = 0,
    ndata: usize = 0,
    stack: u32 = 64 * 1024,
    heap: u32 = 0,
    data_end: u32 = 0,
    ctor_start: bool = false,
    freestanding: bool = false,
    synthetic_ctors: bool = false,
    weak_stubs: std.StringHashMapUnmanaged(void) = .empty,
    pages: u32 = 0,
    table_min: u32 = 0,

    fn layout(l: *Linker) !void {
        var top: u64 = l.stack; // stack first, then static data, then the libc heap
        for (l.objects) |*o| {
            o.type_base = l.ntypes;
            l.ntypes = try std.math.add(u32, l.ntypes, @intCast(o.types.items.len));
            l.pages = @max(l.pages, o.memory_min);
            l.table_min = @max(l.table_min, o.table_min);
            l.ndata += o.data.items.len;
            for (o.data.items, o.alignment.items) |*seg, alignment| {
                top = std.mem.alignForward(u64, top, alignment);
                seg.addr = std.math.cast(u32, top) orelse return error.OutputTooLarge;
                top += seg.bytes.len;
            }
            for (o.symbols.items) |s| {
                if (s.undefined or s.local or s.kind == .section) continue;
                const entry = try l.defs.getOrPut(l.a, s.name);
                if (entry.found_existing and s.weak) continue;
                if (entry.found_existing and !entry.value_ptr.sym.weak) {
                    std.log.err("duplicate wasm symbol: {s}", .{s.name});
                    return error.DuplicateSymbol;
                }
                entry.value_ptr.* = .{ .obj = o, .sym = s };
            }
        }
        l.data_end = std.math.cast(u32, top) orelse return error.OutputTooLarge;
        l.heap = std.math.cast(u32, std.mem.alignForward(u64, top, 16)) orelse return error.OutputTooLarge;
        l.pages = @max(l.pages, std.math.divCeil(u32, l.heap, 65536) catch unreachable);
        if (l.pages > 65536) return error.UnsupportedMemory;

        // Resolve all undefined symbols, even those with no remaining use sites.
        for (l.objects) |*o| {
            for (o.symbols.items) |s| {
                if (!s.undefined or s.kind == .global or s.kind == .table) continue;
                if (!s.weak and l.weak_stubs.contains(s.name)) return undefinedSymbol(s.name);
                if (l.defs.get(s.name)) |def| {
                    if (def.sym.kind != s.kind) return error.SymbolKindMismatch;
                    if (s.kind == .function and !object.same(o.types.items[try o.signature(s.index)], def.obj.types.items[try def.obj.signature(def.sym.index)])) {
                        std.log.err("incompatible function type for wasm symbol: {s}", .{s.name});
                        return error.FunctionSignatureMismatch;
                    }
                } else {
                    if (s.kind == .data and (l.address(s.name) != null or s.weak)) continue;
                    if (s.kind != .function) return undefinedSymbol(s.name);
                    const imp = o.imports.items[s.index];
                    if (!s.explicit and object.same(imp.module, "env")) return undefinedSymbol(s.name);
                    const sig = o.types.items[imp.ty];
                    const entry = try l.hosts.getOrPut(l.a, s.name);
                    if (entry.found_existing) {
                        const prev = entry.value_ptr.*;
                        if (!object.same(prev.module, imp.module) or !object.same(prev.field, imp.field) or !object.same(prev.sig, sig)) return error.ConflictingHostImport;
                    } else entry.value_ptr.* = .{ .module = imp.module, .field = imp.field, .sig = sig, .ty = o.type_base + imp.ty };
                }
            }
        }
        var index: u32 = @intCast(l.hosts.count());
        for (l.objects) |*o| {
            o.func_base = index;
            index = try std.math.add(u32, index, @intCast(o.functions.items.len));
        }
        l.nfuncs = index - @as(u32, @intCast(l.hosts.count()));
    }

    fn address(l: *Linker, name: []const u8) ?u32 {
        if (object.same(name, "__stack_low")) return 0;
        if (object.same(name, "__stack_high")) return l.stack;
        if (object.same(name, "__heap_base")) return l.heap;
        if (object.same(name, "__data_end")) return l.data_end;
        if (object.same(name, "__heap_end")) return std.math.cast(u32, @as(u64, l.pages) * 65536);
        return null;
    }

    fn value(l: *Linker, o: *Obj, s: Sym) !u32 {
        if (s.kind == .global) {
            if (object.same(s.name, "__stack_pointer")) return 0;
            // TLS metadata imported by single-threaded libc's DWARF sections
            // is stripped. Executable TLS accesses require a TLS layout.
            return error.UnsupportedExecutableTls;
        }
        if (s.kind == .table) return 0;
        if (s.kind == .data and s.undefined and !l.defs.contains(s.name)) {
            if (l.address(s.name)) |v| return v;
            if (s.weak) return 0;
        }
        const def = if (!s.local) l.defs.get(s.name) orelse return @intCast(l.hosts.getIndex(s.name) orelse return error.UndefinedSymbol) else Def{ .obj = o, .sym = s };
        return switch (def.sym.kind) {
            .function => def.obj.func_base + (def.sym.index - @as(u32, @intCast(def.obj.imports.items.len))),
            .data => try std.math.add(u32, def.obj.data.items[def.sym.index].addr, def.sym.offset),
            else => error.UnsupportedSymbol,
        };
    }

    fn functionIndex(l: *Linker, o: *Obj, index: u32) !u32 {
        if (index >= o.imports.items.len) return o.func_base + (index - @as(u32, @intCast(o.imports.items.len)));
        for (o.symbols.items) |s| if (s.kind == .function and s.index == index) return l.value(o, s);
        return error.MissingFunctionSymbol;
    }

    fn exportFunction(l: *Linker, name: []const u8, index: u32) !void {
        if (object.same(name, "memory")) return error.DuplicateExport;
        const entry = try l.exports.getOrPut(l.a, name);
        if (entry.found_existing and entry.value_ptr.* != index) return error.DuplicateExport;
        entry.value_ptr.* = index;
    }

    fn relocate(l: *Linker, o: *Obj, r: object.Reloc) !void {
        var v: u32 = undefined;
        if (r.kind == .type_index_leb) {
            if (r.index >= o.types.items.len) return error.InvalidTypeRelocation;
            v = o.type_base + r.index;
        } else {
            if (r.index >= o.symbols.items.len) return error.InvalidSymbolIndex;
            const s = o.symbols.items[r.index];
            const kind: @TypeOf(s.kind) = switch (r.kind) {
                .function_index_leb, .table_index_sleb, .table_index_i32 => .function,
                .memory_addr_leb, .memory_addr_sleb, .memory_addr_i32 => .data,
                .global_index_leb => .global,
                .table_number_leb => .table,
                else => return error.UnsupportedRelocation,
            };
            if (s.kind != kind) return error.RelocationKindMismatch;
            v = try l.value(o, s);
            if (r.kind == .table_index_sleb or r.kind == .table_index_i32) {
                if (s.undefined and s.weak and l.weak_stubs.contains(s.name)) {
                    v = 0;
                } else {
                    const slot = try l.table.getOrPut(l.a, v);
                    v = @intCast(slot.index + 1);
                }
            }
            v = std.math.cast(u32, @as(i64, v) + r.addend) orelse return error.AddressOverflow;
        }
        const chunks = if (r.data) o.data.items else o.code.items;
        const width: usize = switch (r.kind) {
            .table_index_i32, .memory_addr_i32 => 4,
            else => 5,
        };
        // Binary search by original payload offset. Vector counts and size
        // prefixes are rebuilt, so a relocation must lie inside one entry.
        var lo: usize = 0;
        var hi = chunks.len;
        while (lo < hi) {
            const mid = lo + (hi - lo) / 2;
            if (chunks[mid].offset <= r.offset) lo = mid + 1 else hi = mid;
        }
        if (lo == 0) return error.InvalidRelocationOffset;
        const chunk = chunks[lo - 1];
        const pos = r.offset - chunk.offset;
        if (pos > chunk.bytes.len or width > chunk.bytes.len - pos) return error.InvalidRelocationOffset;
        const dst = chunk.bytes[pos..][0..width];
        if (width == 4) {
            std.mem.writeInt(u32, dst[0..4], v, .little);
        } else {
            if (dst[4] & 128 != 0) return error.InvalidRelocationEncoding;
            for (dst[0..4]) |*b| {
                if (b.* & 128 == 0) return error.InvalidRelocationEncoding;
                b.* = @as(u8, @truncate(v)) | 128;
                v >>= 7;
            }
            dst[4] = @intCast(v);
            if ((r.kind == .table_index_sleb or r.kind == .memory_addr_sleb) and v & 8 != 0) dst[4] |= 0x70;
        }
    }

    fn fillConstructors(l: *Linker) !void {
        if (!l.synthetic_ctors) return;
        const def = l.defs.get("__wasm_call_ctors").?;
        const Entry = struct {
            priority: u32,
            index: u32,
            fn less(_: void, x: @This(), y: @This()) bool {
                return x.priority < y.priority;
            }
        };
        var entries: std.ArrayList(Entry) = .empty;
        for (l.objects) |*o| for (o.constructors.items) |ctor| {
            if (ctor.index >= o.symbols.items.len) return error.InvalidConstructor;
            const sym = o.symbols.items[ctor.index];
            if (sym.kind != .function or !object.same(o.types.items[try o.signature(sym.index)], void_signature)) return error.InvalidConstructor;
            try entries.append(l.a, .{ .priority = ctor.priority, .index = try l.value(o, sym) });
        };
        std.mem.sort(Entry, entries.items, {}, Entry.less);
        var code = Buffer.init(l.a);
        try code.writer.writeByte(0);
        for (entries.items) |entry| {
            try code.writer.writeByte(0x10);
            try uint(&code.writer, entry.index);
        }
        try code.writer.writeByte(0xb);
        def.obj.code.items[def.sym.index].bytes = code.written();
    }

    fn emit(l: *Linker) ![]const u8 {
        try l.layout();
        try l.fillConstructors();
        for (l.objects) |*o| {
            for (o.elements.items) |index| try l.table.put(l.a, try l.functionIndex(o, index), {});
            for (o.exports.items) |exp| try l.exportFunction(exp.name, try l.functionIndex(o, exp.index));
        }
        for (l.objects) |*o| for (o.relocs.items) |r| try l.relocate(o, r);
        var out = Buffer.init(l.a);
        var body = Buffer.init(l.a);
        const w = &body.writer;
        try out.writer.writeAll(object.header);
        try uint(w, l.ntypes);
        for (l.objects) |o| for (o.types.items) |ty| try w.writeAll(ty);
        try section(&out.writer, 1, &body);
        if (l.hosts.count() > 0) {
            try uint(w, l.hosts.count());
            for (l.hosts.values()) |h| {
                try bytes(w, h.module);
                try bytes(w, h.field);
                try w.writeByte(0);
                try uint(w, h.ty);
            }
            try section(&out.writer, 2, &body);
        }
        try uint(w, l.nfuncs);
        for (l.objects) |o| for (o.functions.items) |ty| try uint(w, o.type_base + ty);
        try section(&out.writer, 3, &body);

        try w.writeAll("\x01\x70\x00");
        try uint(w, @max(l.table.count() + 1, l.table_min));
        try section(&out.writer, 4, &body);
        try w.writeAll("\x01\x00");
        try uint(w, l.pages);
        try section(&out.writer, 5, &body);
        try w.writeAll("\x01\x7f\x01");
        try offsetExpr(w, l.stack);
        try section(&out.writer, 6, &body);

        const entries = [_][]const u8{ "_start", "main" };
        for (entries) |name| if (l.defs.get(name)) |def| {
            if (def.sym.kind != .function) return error.InvalidEntryPoint;
            try l.exportFunction(name, try l.value(def.obj, def.sym));
        };
        if (!l.exports.contains("main") and !l.exports.contains("_start")) {
            // wasi-libc names Clang's argc/argv main separately from the
            // no-argument entry. Standalone callers can supply argc and argv.
            if (l.defs.get("__main_argc_argv") orelse l.defs.get("__main_void")) |main| {
                if (main.sym.kind != .function) return error.InvalidEntryPoint;
                try l.exportFunction("main", try l.value(main.obj, main.sym));
            } else if (!l.freestanding or l.exports.count() == 0) return error.MissingEntryPoint;
        }
        try uint(w, l.exports.count() + 1);
        try bytes(w, "memory");
        try w.writeAll("\x02\x00");
        for (l.exports.keys(), l.exports.values()) |name, index| {
            try bytes(w, name);
            try w.writeByte(0);
            try uint(w, index);
        }
        try section(&out.writer, 7, &body);
        if (l.ctor_start) {
            const def = l.defs.get("__wasm_call_ctors").?;
            try uint(w, try l.value(def.obj, def.sym));
            try section(&out.writer, 8, &body);
        }
        if (l.table.count() > 0) {
            try w.writeAll("\x01\x00");
            try offsetExpr(w, 1);
            try uint(w, l.table.count());
            for (l.table.keys()) |index| try uint(w, index);
            try section(&out.writer, 9, &body);
        }
        try uint(w, l.nfuncs);
        for (l.objects) |o| for (o.code.items) |code| try bytes(w, code.bytes);
        try section(&out.writer, 10, &body);
        if (l.ndata > 0) {
            try uint(w, l.ndata);
            for (l.objects) |o| for (o.data.items) |seg| {
                try w.writeByte(0);
                try offsetExpr(w, seg.addr);
                try bytes(w, seg.bytes);
            };
            try section(&out.writer, 11, &body);
        }
        return out.written();
    }
};

const void_signature = "\x60\x00\x00";

fn syntheticFunction(a: A, o: *Obj, name: []const u8, ty: []const u8) !void {
    const index: u32 = @intCast(o.functions.items.len);
    try o.symbols.append(a, .{ .kind = .function, .name = name, .index = index, .undefined = false, .weak = false, .local = false, .explicit = false });
    try o.functions.append(a, @intCast(o.types.items.len));
    try o.types.append(a, ty);
    // Missing weak direct-call targets trap. Their table relocations use null.
    try o.code.append(a, .{ .offset = 0, .bytes = try a.dupe(u8, "\x00\x00\x0b") });
}
fn synthesize(l: *Linker, collected: *@import("wasm_link_archive.zig").Inputs) !void {
    var generated = Obj{};
    var has_ctors = false;
    var calls_ctors = false;
    for (collected.active.items) |o| {
        has_ctors = has_ctors or o.constructors.items.len != 0;
        for (o.symbols.items) |s| {
            if (s.kind != .function or !s.undefined) continue;
            if (object.same(s.name, "__wasm_call_ctors")) calls_ctors = true;
            if (s.weak and !collected.defined.contains(s.name)) {
                const seen = try l.weak_stubs.getOrPut(l.a, s.name);
                if (!seen.found_existing) try syntheticFunction(l.a, &generated, s.name, o.types.items[try o.signature(s.index)]);
            }
        }
    }
    if (calls_ctors or has_ctors) {
        if (collected.defined.contains("__wasm_call_ctors")) return error.ReservedSymbol;
        try syntheticFunction(l.a, &generated, "__wasm_call_ctors", void_signature);
        l.synthetic_ctors = true;
        l.ctor_start = has_ctors and !calls_ctors;
    }
    try collected.active.append(l.a, generated);
    l.objects = collected.active.items;
}

/// For a Run WASI command, runtime is the directory containing the target
/// runtime archives and staged SDK. An empty path links just the explicit
/// objects and archives. No compiler or system linker is started here.
pub fn link(io: std.Io, a: std.mem.Allocator, output: []const u8, runtime: []const u8, inputs: []const []const u8) !void {
    return linkModule(io, a, output, runtime, inputs, false);
}

pub fn linkModule(io: std.Io, a: std.mem.Allocator, output: []const u8, runtime: []const u8, inputs: []const []const u8, freestanding: bool) !void {
    if (inputs.len == 0) return error.NoInputObjects;
    var arena = std.heap.ArenaAllocator.init(a);
    defer arena.deinit();
    const alloc = arena.allocator();
    var collected = @import("wasm_link_archive.zig").Inputs{ .a = alloc };
    for (inputs) |path| try collected.add(io, path);
    if (runtime.len != 0) {
        for ([_][]const u8{ "crt1-command.o", "librunrt.a", "librunxev.a", "libc.a", "libzigc.a", "libcompiler_rt.a", "libubsan_rt.a" }) |name| {
            if (object.same(name, "crt1-command.o") and collected.hasEntry("_start")) continue;
            const path = try std.fs.path.join(alloc, &.{ runtime, name });
            try collected.add(io, path);
        }
    }
    try collected.select();
    var linker = Linker{ .a = alloc, .objects = collected.active.items, .freestanding = freestanding };
    // Match Zig's wasm32-wasi command stack reservation. Standalone objects
    // keep a single stack page before the first data segment.
    if (runtime.len != 0 or (collected.hasEntry("_start") and collected.defined.contains("run_main__main"))) linker.stack = 16 * 1024 * 1024;
    try synthesize(&linker, &collected);
    const result = try linker.emit();
    try @import("link_output.zig").write(io, alloc, output, result, false);
}
