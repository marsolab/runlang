//! ELF64 little-endian input readers. Offsets from the file are untrusted.
const std = @import("std");
pub const A = std.mem.Allocator;
pub const Hdr = std.elf.Elf64_Ehdr;
pub const Sec = std.elf.Elf64_Shdr;
pub const Sym = std.elf.Elf64_Sym;
pub const Rela = std.elf.Elf64_Rela;
pub const limit = 256 * 1024 * 1024;

pub fn span(bytes: []const u8, off: u64, size: u64) ![]const u8 {
    if (off > bytes.len or size > bytes.len - off) return error.TruncatedElf;
    return bytes[@intCast(off)..][0..@intCast(size)];
}
pub fn table(comptime T: type, bytes: []const u8) ![]align(1) const T {
    if (bytes.len % @sizeOf(T) != 0) return error.InvalidTableSize;
    return std.mem.bytesAsSlice(T, bytes);
}
pub fn string(bytes: []const u8, pos: usize) ![]const u8 {
    if (pos >= bytes.len) return error.InvalidString;
    const tail = bytes[pos..];
    return tail[0 .. std.mem.indexOfScalar(u8, tail, 0) orelse return error.InvalidString];
}
pub const Object = struct {
    bytes: []const u8,
    arch: std.elf.EM,
    sections: []align(1) const Sec,
    symbols: []align(1) const Sym,
    strings: []const u8,
    section_names: []const u8,
    symtab: usize,
    active: bool = false,
    offsets: []usize = &.{},

    pub fn parse(bytes: []const u8, shared: bool) !Object {
        const h = std.mem.bytesToValue(Hdr, try span(bytes, 0, @sizeOf(Hdr)));
        if (!std.mem.eql(u8, h.e_ident[0..7], "\x7fELF\x02\x01\x01") or h.e_version != 1 or
            (h.e_ident[7] != 0 and h.e_ident[7] != 3)) return error.UnsupportedElfFormat;
        if (h.e_type != (if (shared) std.elf.ET.DYN else std.elf.ET.REL)) return error.UnsupportedElfType;
        if (h.e_machine != .X86_64 and h.e_machine != .AARCH64) return error.UnsupportedElfMachine;
        if (h.e_flags != 0 or h.e_shentsize != @sizeOf(Sec) or h.e_shnum == 0) return error.UnsupportedElfHeader;
        const sections = try table(Sec, try span(bytes, h.e_shoff, @as(usize, h.e_shnum) * @sizeOf(Sec)));
        if (h.e_shstrndx >= sections.len) return error.InvalidSectionNameTable;
        const names = sections[h.e_shstrndx];
        if (names.sh_type != 3) return error.InvalidSectionNameTable;
        const section_names = try span(bytes, names.sh_offset, names.sh_size);
        for (sections, 0..) |s, i| {
            if (s.sh_type != @as(u32, if (shared) 11 else 2)) continue;
            if (s.sh_link >= sections.len or s.sh_entsize != @sizeOf(Sym)) return error.InvalidSymbolTable;
            const strings = sections[s.sh_link];
            if (strings.sh_type != 3) return error.InvalidStringTable;
            return .{ .bytes = bytes, .section_names = section_names, .arch = h.e_machine, .sections = sections, .symbols = try table(Sym, try span(bytes, s.sh_offset, s.sh_size)), .strings = try span(bytes, strings.sh_offset, strings.sh_size), .symtab = i };
        }
        return error.MissingSymbols;
    }
};

pub fn readArchive(a: A, bytes: []const u8, objects: *std.ArrayList(Object)) !void {
    var pos: usize = 8;
    while (pos < bytes.len) {
        const header = try span(bytes, pos, 60);
        if (!std.mem.eql(u8, header[58..], "`\n")) return error.InvalidArchive;
        const size = try std.fmt.parseUnsigned(usize, std.mem.trim(u8, header[48..58], " "), 10);
        var payload = try span(bytes, pos + 60, size);
        pos = std.mem.alignForward(usize, pos + 60 + size, 2);
        if (pos > bytes.len) return error.InvalidArchive;
        var name = std.mem.trimEnd(u8, header[0..16], " ");
        if (std.mem.eql(u8, name, "/") or std.mem.eql(u8, name, "//") or std.mem.eql(u8, name, "/SYM64/")) continue;
        if (std.mem.startsWith(u8, name, "#1/")) {
            const length = try std.fmt.parseUnsigned(usize, name[3..], 10);
            name = std.mem.trimEnd(u8, try span(payload, 0, length), "\x00");
            payload = payload[length..];
        }
        if (std.mem.startsWith(u8, name, "__.SYMDEF")) continue;
        try objects.append(a, try Object.parse(payload, false));
    }
}
