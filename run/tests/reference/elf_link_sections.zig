//! ELF section directory and static symbols for nm, objdump and readelf.
//! The dynamic loader uses program headers, independent of this directory.
const std = @import("std");
const input = @import("elf_link_input.zig");
const A = input.A;
const base: u64 = 0x400000;
const Bytes = std.ArrayList(u8);
const Directory = struct {
    a: A,
    sections: std.ArrayList(input.Sec) = .empty,
    names: Bytes = .empty,

    fn append(d: *Directory, name: []const u8, t: u32, flags: u64, off: usize, size: usize, alignment: usize, entsize: usize, link: u32, info: u32) !u32 {
        if (d.sections.items.len >= 0xff00) return error.TooManyElfSections;
        var h = std.mem.zeroes(input.Sec);
        h.sh_name = try appendName(d.a, &d.names, name);
        h.sh_type = t;
        h.sh_flags = flags;
        h.sh_offset = off;
        h.sh_size = size;
        h.sh_addralign = alignment;
        h.sh_entsize = entsize;
        h.sh_link = link;
        h.sh_info = info;
        if (flags & 2 != 0) h.sh_addr = base + off;
        const index: u32 = @intCast(d.sections.items.len);
        try d.sections.append(d.a, h);
        return index;
    }
};
fn appendName(a: A, b: *Bytes, name: []const u8) !u32 {
    const index: u32 = @intCast(b.items.len);
    try b.appendSlice(a, name);
    try b.append(a, 0);
    return index;
}
fn appendData(a: A, b: *Bytes, data: []const u8, alignment: usize) !usize {
    const pos = std.mem.alignForward(usize, b.items.len, alignment);
    if (pos > input.limit or data.len > input.limit - pos) return error.ImageTooLarge;
    try b.appendNTimes(a, 0, pos - b.items.len);
    try b.appendSlice(a, data);
    return pos;
}
pub const Layout = struct { start: usize, wrapper: usize, stubs: usize, imports: usize, slots: usize, got_size: usize, symoff: usize, stroff: usize, strsize: usize, hash: usize, rela: usize, relasize: usize, dynoff: usize, dynsize: usize };

pub fn finish(a: A, b: *Bytes, h: *input.Hdr, objects: []input.Object, defs: anytype, x: Layout) !void {
    var d = Directory{ .a = a };
    try d.names.append(a, 0);
    try d.sections.append(a, std.mem.zeroes(input.Sec));
    const indices = try a.alloc([]u16, objects.len);
    for (objects, 0..) |o, oi| {
        if (!o.active) continue;
        indices[oi] = try a.alloc(u16, o.sections.len);
        @memset(indices[oi], 0);
        for (o.sections, o.offsets, 0..) |s, off, i| {
            if (off == 0) continue;
            const name = try input.string(o.section_names, s.sh_name);
            indices[oi][i] = @intCast(try d.append(name, s.sh_type, s.sh_flags, off, @intCast(s.sh_size), @intCast(s.sh_addralign), @intCast(s.sh_entsize), 0, 0));
        }
    }
    _ = try d.append(".text.start", 1, 6, x.start, x.wrapper + 16 - x.start, 16, 0, 0, 0);
    _ = try d.append(".plt", 1, 6, x.stubs, 16 * x.imports, 16, 16, 0, 0);
    _ = try d.append(".got", 1, 3, x.slots, x.got_size, 8, 8, 0, 0);
    const dynstr = try d.append(".dynstr", 3, 2, x.stroff, x.strsize, 1, 0, 0, 0);
    const dynsym = try d.append(".dynsym", 11, 2, x.symoff, 24 * (1 + x.imports), 8, 24, dynstr, 1);
    _ = try d.append(".hash", 5, 2, x.hash, 4 * (4 + x.imports), 4, 4, dynsym, 0);
    _ = try d.append(".rela.dyn", 4, 2, x.rela, x.relasize, 8, 24, dynsym, 0);
    _ = try d.append(".dynamic", 6, 3, x.dynoff, x.dynsize, 8, 16, dynstr, 0);

    var names: Bytes = .empty;
    try names.append(a, 0);
    var syms: std.ArrayList(input.Sym) = .empty;
    try syms.append(a, std.mem.zeroes(input.Sym));
    // Preserve input order to make the file reproducible.
    for (objects, 0..) |o, oi| {
        if (!o.active) continue;
        for (o.symbols, 0..) |sym, si| {
            if (sym.st_bind() == 0 or sym.st_shndx == 0) continue;
            const name = try input.string(o.strings, sym.st_name);
            const provider = defs.get(name) orelse continue;
            if (provider.obj != oi or provider.sym != si) continue;
            var out = sym;
            if (sym.st_shndx != 0xfff1) {
                if (sym.st_shndx >= o.sections.len) return error.InvalidSymbolSection;
                out.st_shndx = indices[oi][sym.st_shndx];
                if (out.st_shndx == 0) continue;
                if (sym.st_value > o.sections[sym.st_shndx].sh_size) return error.InvalidSymbolValue;
                out.st_value = base + o.offsets[sym.st_shndx] + sym.st_value;
            }
            out.st_name = try appendName(a, &names, name);
            try syms.append(a, out);
        }
    }
    const strtab = try d.append(".strtab", 3, 0, try appendData(a, b, names.items, 1), names.items.len, 1, 0, 0, 0);
    const symbytes = std.mem.sliceAsBytes(syms.items);
    _ = try d.append(".symtab", 2, 0, try appendData(a, b, symbytes, 8), symbytes.len, 8, 24, strtab, 1);
    h.e_shstrndx = @intCast(try d.append(".shstrtab", 3, 0, b.items.len, 0, 1, 0, 0, 0));
    d.sections.items[h.e_shstrndx].sh_size = d.names.items.len;
    _ = try appendData(a, b, d.names.items, 1);
    h.e_shnum = @intCast(d.sections.items.len);
    h.e_shentsize = @sizeOf(input.Sec);
    h.e_shoff = try appendData(a, b, std.mem.sliceAsBytes(d.sections.items), 8);
}
