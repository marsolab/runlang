//! ELF little-endian input readers. Offsets from the file are untrusted.
const std = @import("std");
pub const A = std.mem.Allocator;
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
// ARM relocatable objects often omit EF_ARM_ABI_FLOAT_HARD even when the
// procedure-call convention uses VFP registers. Inspect the AEABI attributes.
fn readUleb(bytes: []const u8, pos: *usize) !u32 {
    var value: u32 = 0;
    for (0..5) |i| {
        if (pos.* >= bytes.len) return error.BadArmAttributes;
        const b = bytes[pos.*];
        pos.* += 1;
        if (i == 4 and b > 15) return error.BadArmAttributes;
        value |= @as(u32, b & 127) << @intCast(i * 7);
        if (b < 128) return value;
    }
    return error.BadArmAttributes;
}

fn checkArmAttributes(bytes: []const u8) !void {
    if (bytes.len == 0 or bytes[0] != 'A') return error.BadArmAttributes;
    var rest = bytes[1..];
    while (rest.len != 0) {
        if (rest.len < 4) return error.BadArmAttributes;
        const group = try span(rest, 0, std.mem.readInt(u32, rest[0..4], .little));
        const vendor = try string(group, 4);
        rest = rest[group.len..];
        if (!std.mem.eql(u8, vendor, "aeabi")) continue;
        var records = group[4 + vendor.len + 1 ..];
        while (records.len != 0) {
            var pos: usize = 0;
            if (try readUleb(records, &pos) != 1) return error.UnsupportedArmAttributesScope;
            const length = try span(records, pos, 4);
            pos += 4;
            const record = try span(records, 0, std.mem.readInt(u32, length[0..4], .little));
            if (record.len < pos) return error.BadArmAttributes;
            records = records[record.len..];
            while (pos < record.len) {
                const tag = try readUleb(record, &pos);
                if (tag == 4 or tag == 5 or (tag >= 32 and tag % 2 == 1)) {
                    pos += (try string(record, pos)).len + 1;
                    continue;
                }
                const value = try readUleb(record, &pos);
                if (tag == 28 and value != 0 and value != 3) return error.UnsupportedArmFloatAbi;
                if (tag == 7 and value != 0 and value != 'A') return error.UnsupportedArmProfile;
                if (tag == 32) pos += (try string(record, pos)).len + 1;
            }
        }
    }
}

pub fn Format(comptime wide: bool) type {
    return struct {
        pub const Hdr = if (wide) std.elf.Elf64_Ehdr else std.elf.Elf32_Ehdr;
        pub const Sec = if (wide) std.elf.Elf64_Shdr else std.elf.Elf32_Shdr;
        pub const Sym = if (wide) std.elf.Elf64_Sym else std.elf.Elf32_Sym;
        pub const Rel = if (wide) std.elf.Elf64_Rela else std.elf.Elf32_Rel;
        pub const Object = struct {
            bytes: []const u8,
            arch: std.elf.EM,
            sections: []align(1) const Sec,
            symbols: []align(1) const Sym,
            strings: []const u8,
            section_names: []const u8,
            symtab: usize,
            active: bool = false,
            indices: []u16 = &.{},
            offsets: []usize = &.{},

            pub fn parse(bytes: []const u8, shared: bool) !Object {
                const h = std.mem.bytesToValue(Hdr, try span(bytes, 0, @sizeOf(Hdr)));
                if (!std.mem.eql(u8, h.e_ident[0..7], if (wide) "\x7fELF\x02\x01\x01" else "\x7fELF\x01\x01\x01") or h.e_version != 1 or
                    (h.e_ident[7] != 0 and h.e_ident[7] != 3)) return error.UnsupportedElfFormat;
                if (h.e_ehsize != @sizeOf(Hdr)) return error.UnsupportedElfHeader;
                if (h.e_type != (if (shared) std.elf.ET.DYN else std.elf.ET.REL)) return error.UnsupportedElfType;
                if (if (wide) h.e_machine != .X86_64 and h.e_machine != .AARCH64 else h.e_machine != .ARM and h.e_machine != .@"386") return error.UnsupportedElfMachine;
                if ((if (h.e_machine == .ARM) h.e_flags & ~@as(u32, 0x200) != 0x05000000 else h.e_flags != 0) or h.e_shentsize != @sizeOf(Sec) or h.e_shnum == 0) return error.UnsupportedElfHeader;
                const sections = try table(Sec, try span(bytes, h.e_shoff, @as(usize, h.e_shnum) * @sizeOf(Sec)));
                if (h.e_shstrndx >= sections.len) return error.InvalidSectionNameTable;
                const names = sections[h.e_shstrndx];
                if (names.sh_type != 3) return error.InvalidSectionNameTable;
                const section_names = try span(bytes, names.sh_offset, names.sh_size);
                if (h.e_machine == .ARM) for (sections) |sec| {
                    if (sec.sh_type == 0x70000003) try checkArmAttributes(try span(bytes, sec.sh_offset, sec.sh_size));
                };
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
    };
}
