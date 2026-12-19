//! Bounded readers for standard COFF, short import members, and PE DLL exports.
const std = @import("std");
const A = std.mem.Allocator;
pub const limit = 256 * 1024 * 1024;
pub const amd64 = 0x8664;
pub const arm64 = 0xaa64;
pub const eq = std.mem.eql;
pub fn slice(b: []const u8, p: usize, n: usize) ![]const u8 {
    if (p > b.len or n > b.len - p) return error.TruncatedInput;
    return b[p..][0..n];
}
pub fn get(comptime T: type, b: []const u8, p: usize) !T {
    return std.mem.readInt(T, (try slice(b, p, @sizeOf(T)))[0..@sizeOf(T)], .little);
}
fn cstr(b: []const u8, p: usize) ![]const u8 {
    if (p >= b.len) return error.InvalidString;
    const n = std.mem.indexOfScalar(u8, b[p..], 0) orelse return error.InvalidString;
    return b[p..][0..n];
}
pub const Group = enum(u8) { text, rdata, data, pdata, idata, reloc };
pub const Section = struct { name: []const u8, size: usize, bytes: []const u8, relocs: []const u8, flags: u32, import_pointer: ?[]const u8 = null, group: ?Group = null, offset: usize = 0 };
pub const Symbol = struct { name: []const u8 = "", section: i16 = 0, value: u32 = 0, storage: u8 = 0, aux: bool = true };
pub const Object = struct { machine: u16, sections: []Section, syms: []Symbol, active: bool };
pub fn object(a: A, b: []const u8, active: bool) !Object {
    const mach = try get(u16, b, 0);
    if (mach != amd64 and mach != arm64) return error.UnsupportedCoffMachine;
    if (try get(u16, b, 16) != 0) return error.ExpectedCoffObject;
    const ns = try get(u16, b, 2);
    const headers = try slice(b, 20, @as(usize, ns) * 40);
    const ptr = try get(u32, b, 8);
    const count: usize = try get(u32, b, 12);
    const symbols = try slice(b, ptr, count * 18);
    const strings = if (ptr == 0 and count == 0) "" else try slice(b, @as(usize, ptr) + symbols.len, try get(u32, b, @as(usize, ptr) + symbols.len));
    const sections = try a.alloc(Section, ns);
    for (sections, 0..) |*sec, i| {
        const h = headers[i * 40 ..];
        var name = std.mem.sliceTo(h[0..8], 0);
        if (std.mem.startsWith(u8, name, "/")) name = try cstr(strings, try std.fmt.parseInt(usize, name[1..], 10));
        const size = try get(u32, h, 16);
        const flags = try get(u32, h, 36);
        if (flags & 0x1000000 != 0) return error.UnsupportedExtendedRelocations;
        sec.* = .{ .name = name, .flags = flags, .size = size, .bytes = if (flags & 0x80 != 0) "" else try slice(b, try get(u32, h, 20), size), .relocs = try slice(b, try get(u32, h, 24), @as(usize, try get(u16, h, 32)) * 10) };
    }
    if (count > limit / @sizeOf(Symbol)) return error.TooManySymbols;
    const syms = try a.alloc(Symbol, count);
    @memset(syms, .{});
    var i: usize = 0;
    while (i < count) {
        const s = symbols[i * 18 ..];
        syms[i] = .{ .name = if (try get(u32, s, 0) == 0) try cstr(strings, try get(u32, s, 4)) else std.mem.sliceTo(s[0..8], 0), .value = try get(u32, s, 8), .section = try get(i16, s, 12), .storage = s[16], .aux = false };
        i += 1 + @as(usize, s[17]);
        if (i > count) return error.InvalidAuxiliaryCount;
    }
    return .{ .machine = mach, .sections = sections, .syms = syms, .active = active };
}
pub const Import = struct { machine: u16, dll: []const u8, name: []const u8, data: bool };
pub const Inputs = struct {
    objects: std.ArrayList(Object) = .empty,
    imports: std.StringHashMapUnmanaged(Import) = .empty,
    pub fn add(self: *Inputs, a: A, b: []const u8) !void {
        if (!std.mem.startsWith(u8, b, "!<arch>\n")) {
            try self.objects.append(a, try object(a, b, true));
            return;
        }
        var p: usize = 8;
        while (p < b.len) {
            const h = try slice(b, p, 60);
            if (!eq(u8, h[58..60], "`\n")) return error.InvalidArchive;
            const n = try std.fmt.parseInt(usize, std.mem.trim(u8, h[48..58], " "), 10);
            var member = try slice(b, p + 60, n);
            p += 60 + std.mem.alignForward(usize, n, 2);
            const name = std.mem.trimEnd(u8, h[0..16], " ");
            if (eq(u8, name, "/") or eq(u8, name, "//") or eq(u8, name, "/SYM64/")) continue;
            if (std.mem.startsWith(u8, name, "#1/")) {
                const len = try std.fmt.parseInt(usize, name[3..], 10);
                const long = try slice(member, 0, len);
                if (std.mem.startsWith(u8, long, "__.SYMDEF")) continue;
                member = member[len..];
            }
            if (try get(u32, member, 0) == 0xffff0000) {
                const flags = try get(u16, member, 18);
                if (try get(u16, member, 4) != 0 or flags >> 2 != 1 or flags & 3 > 2) return error.UnsupportedImportMember;
                const names = try slice(member, 20, try get(u32, member, 12));
                const sym = try cstr(names, 0);
                const imp = Import{ .machine = try get(u16, member, 6), .dll = try cstr(names, sym.len + 1), .name = sym, .data = flags & 3 != 0 };
                const item = try self.imports.getOrPut(a, sym);
                if (item.found_existing and (!std.ascii.eqlIgnoreCase(item.value_ptr.dll, imp.dll) or item.value_ptr.machine != imp.machine or item.value_ptr.data != imp.data)) return error.ConflictingImport;
                item.value_ptr.* = imp;
            } else try self.objects.append(a, try object(a, member, false));
        }
    }
};
const Dll = struct {
    b: []const u8,
    headers: []const u8,
    fn section(d: Dll, rva: usize) ![]const u8 {
        var it = std.mem.window(u8, d.headers, 40, 40);
        while (it.next()) |h| {
            const va = try get(u32, h, 12);
            if (rva >= va and rva - va < @max(try get(u32, h, 8), try get(u32, h, 16))) return h;
        }
        return error.InvalidExportRva;
    }
    fn at(d: Dll, rva: usize) ![]const u8 {
        const h = try d.section(rva);
        const offset = rva - try get(u32, h, 12);
        const bytes = try slice(d.b, try get(u32, h, 20), try get(u32, h, 16));
        if (offset >= bytes.len) return error.InvalidExportRva;
        return bytes[offset..];
    }
};
pub fn exports(a: A, inputs: *Inputs, b: []const u8, path: []const u8, machine: u16) !void {
    if (try get(u16, b, 0) != 0x5a4d) return error.ExpectedRuntimeDll;
    const p: usize = try get(u32, b, 60);
    if (try get(u32, b, p) != 0x4550 or try get(u16, b, p + 4) != machine or try get(u16, b, p + 22) & 0x2000 == 0 or try get(u16, b, p + 24) != 0x20b) return error.InvalidRuntimeDll;
    const opt = try slice(b, p + 24, try get(u16, b, p + 20));
    const dll = Dll{ .b = b, .headers = try slice(b, p + 24 + opt.len, @as(usize, try get(u16, b, p + 6)) * 40) };
    const directory = try get(u32, opt, 112);
    const exp = try dll.at(directory);
    const names = try dll.at(try get(u32, exp, 32));
    const ords = try dll.at(try get(u32, exp, 36));
    const funcs = try dll.at(try get(u32, exp, 28));
    for (0..try get(u32, exp, 24)) |i| {
        const name = try cstr(try dll.at(try get(u32, names, i * 4)), 0);
        const ord = try get(u16, ords, i * 2);
        if (ord >= try get(u32, exp, 20)) return error.InvalidExportOrdinal;
        const va = try get(u32, funcs, @as(usize, ord) * 4);
        const forwarded = va >= directory and va - directory < try get(u32, opt, 116);
        const data = !forwarded and try get(u32, try dll.section(va), 36) & 0x20000000 == 0;
        if (!inputs.imports.contains(name)) try inputs.imports.put(a, name, .{ .dll = std.fs.path.basename(path), .machine = machine, .name = name, .data = data });
    }
}
