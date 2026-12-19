//! Final-link writer for Apple arm64 and x86_64 objects.
const std = @import("std");
const m = std.macho;
const host = @import("builtin");
const A = std.mem.Allocator;
const Bytes = std.ArrayList(u8);
const page = 16384;
const executable_base: u64 = 0x100000000;
const max_image = 256 * 1024 * 1024;
const system = "/usr/lib/libSystem.B.dylib";

fn range(bytes: []const u8, start: usize, count: usize) ![]const u8 {
    if (start > bytes.len or count > bytes.len - start) return error.TruncatedMachO;
    return bytes[start..][0..count];
}
fn read(comptime T: type, bytes: []const u8, pos: usize) !T {
    return std.mem.bytesToValue(T, try range(bytes, pos, @sizeOf(T)));
}
fn put(comptime T: type, bytes: []u8, pos: usize, value: T) void {
    std.mem.writeInt(T, bytes[pos..][0..@sizeOf(T)], value, .little);
}
fn appendStruct(list: *Bytes, a: A, value: anytype) !void {
    try list.appendSlice(a, std.mem.asBytes(&value));
}
fn name16(s: []const u8) [16]u8 {
    var name = [_]u8{0} ** 16;
    @memcpy(name[0..s.len], s);
    return name;
}
fn stringAt(strings: []const u8, off: usize) ![]const u8 {
    if (off >= strings.len) return error.InvalidSymbolName;
    const end = std.mem.indexOfScalar(u8, strings[off..], 0) orelse return error.InvalidSymbolName;
    return strings[off..][0..end];
}
fn alignTo(pos: usize, alignment: usize) usize {
    return std.mem.alignForward(usize, pos, alignment);
}

const Kind = enum { text, data, init_funcs, term_funcs, skip };
const Section = struct { hdr: m.section_64, kind: Kind, pos: usize = 0 };
const Symbol = struct { name: []const u8, kind: u8, sect: u8, desc: u16, value: u64 };
const Ref = struct { object: usize, index: usize };
const Cpu = enum(i32) {
    arm64 = m.CPU_TYPE_ARM64,
    x86_64 = m.CPU_TYPE_X86_64,

    fn subtype(cpu: Cpu) i32 {
        return if (cpu == .arm64) m.CPU_SUBTYPE_ARM_ALL else m.CPU_SUBTYPE_X86_64_ALL;
    }

    fn stubSize(cpu: Cpu) usize {
        return if (cpu == .arm64) 12 else 6;
    }
};
const Object = struct {
    cpu: Cpu,
    name: []const u8,
    bytes: []const u8,
    sections: []Section,
    symbols: []Symbol,
    install_name: ?[]const u8,
    system_ordinal: ?usize,
    minos: u32,
    sdk: u32,
};

fn classify(s: m.section_64) !Kind {
    const seg = std.mem.sliceTo(&s.segname, 0);
    const name = s.sectName();
    if (std.mem.eql(u8, seg, "__DWARF") or std.mem.eql(u8, name, "__compact_unwind") or
        std.mem.eql(u8, name, "__eh_frame")) return .skip;
    const ty = s.flags & 0xff;
    if (ty == m.S_MOD_INIT_FUNC_POINTERS or ty == m.S_MOD_TERM_FUNC_POINTERS) {
        if (s.size % 8 != 0 or s.@"align" > 3) return error.InvalidInitializerTable;
        return if (ty == m.S_MOD_INIT_FUNC_POINTERS) .init_funcs else .term_funcs;
    }
    switch (s.flags & 0xff) {
        m.S_REGULAR, m.S_ZEROFILL, m.S_CSTRING_LITERALS, m.S_4BYTE_LITERALS, m.S_8BYTE_LITERALS, m.S_16BYTE_LITERALS, m.S_LITERAL_POINTERS => {},
        else => return error.UnsupportedSectionType,
    }
    if (std.mem.eql(u8, seg, "__TEXT")) return .text;
    if (std.mem.eql(u8, seg, "__DATA") or std.mem.eql(u8, seg, "__DATA_CONST")) return .data;
    return error.UnsupportedInputSegment;
}

fn parse(a: A, name: []const u8, bytes: []const u8, dylib: bool, platform: m.PLATFORM) !Object {
    const hdr = try read(m.mach_header_64, bytes, 0);
    if (hdr.magic != m.MH_MAGIC_64) return error.ExpectedThinMachO64;
    if (hdr.filetype != (if (dylib) @as(u32, m.MH_DYLIB) else m.MH_OBJECT)) return error.UnexpectedMachOFiletype;
    const cpu = std.enums.fromInt(Cpu, hdr.cputype) orelse return error.UnsupportedMachOCpu;
    if (hdr.cpusubtype != cpu.subtype() and !(dylib and cpu == .x86_64 and @as(u32, @bitCast(hdr.cpusubtype)) == 0x80000003))
        return error.UnsupportedMachOCpuSubtype;
    var commands = try range(bytes, @sizeOf(m.mach_header_64), hdr.sizeofcmds);
    var install_name: ?[]const u8 = null;
    var system_ordinal: ?usize = null;
    var ordinal: usize = 0;
    var sections: std.ArrayList(Section) = .empty;
    var symbols: ?[]Symbol = null;
    var tagged = false;
    var minos: u32 = 0;
    var sdk: u32 = 0;
    for (0..hdr.ncmds) |_| {
        const lc = try read(m.load_command, commands, 0);
        if (lc.cmdsize < 8 or lc.cmdsize % 8 != 0) return error.BadLoadCommand;
        const cmd = try range(commands, 0, lc.cmdsize);
        commands = commands[lc.cmdsize..];
        switch (lc.cmd) {
            .SEGMENT_64 => if (!dylib) {
                const sg = try read(m.segment_command_64, cmd, 0);
                for (0..sg.nsects) |i| {
                    const s = try read(m.section_64, cmd, @sizeOf(m.segment_command_64) + i * @sizeOf(m.section_64));
                    const kind = try classify(s);
                    if (kind != .skip) {
                        if (s.size > max_image or s.@"align" > 22) return error.InputSectionTooLarge;
                        if (s.flags & 0xff != m.S_ZEROFILL) _ = try range(bytes, s.offset, s.size);
                        _ = try range(bytes, s.reloff, @as(usize, s.nreloc) * 8);
                    }
                    try sections.append(a, .{ .hdr = s, .kind = kind });
                }
            },
            .SYMTAB => {
                if (symbols != null) return error.DuplicateSymbolTable;
                const tab = try read(m.symtab_command, cmd, 0);
                const raw = try range(bytes, tab.symoff, @as(usize, tab.nsyms) * 16);
                const strings = try range(bytes, tab.stroff, tab.strsize);
                symbols = try a.alloc(Symbol, tab.nsyms);
                for (symbols.?, 0..) |*sym, i| {
                    const pos = i * 16;
                    sym.* = .{ .name = try stringAt(strings, try read(u32, raw, pos)), .kind = raw[pos + 4], .sect = raw[pos + 5], .desc = try read(u16, raw, pos + 6), .value = try read(u64, raw, pos + 8) };
                }
            },
            .BUILD_VERSION => {
                const version = try read(m.build_version_command, cmd, 0);
                minos = @max(minos, version.minos);
                sdk = @max(sdk, version.sdk);
                if (version.platform != platform) return error.MachOPlatformMismatch;
                tagged = true;
            },
            .VERSION_MIN_TVOS, .VERSION_MIN_WATCHOS => return error.MachOPlatformMismatch,
            .VERSION_MIN_MACOSX, .VERSION_MIN_IPHONEOS => {
                const legacy: m.PLATFORM = if (lc.cmd == .VERSION_MIN_MACOSX) .MACOS else if (cpu == .x86_64) .IOSSIMULATOR else .IOS;
                if (legacy != platform) return error.MachOPlatformMismatch;
                tagged = true;
                minos = @max(minos, try read(u32, cmd, 8));
                sdk = @max(sdk, try read(u32, cmd, 12));
            },
            .ID_DYLIB => {
                if (!dylib or install_name != null) return error.UnexpectedDylibCommand;
                install_name = try stringAt(cmd, try read(u32, cmd, 8));
            },
            .LOAD_DYLIB, .LOAD_WEAK_DYLIB, .REEXPORT_DYLIB, .LOAD_UPWARD_DYLIB, .LAZY_LOAD_DYLIB => {
                if (!dylib) return error.UnexpectedDylibCommand;
                ordinal += 1;
                const dep = try stringAt(cmd, try read(u32, cmd, 8));
                if (hdr.flags & m.MH_TWOLEVEL != 0 and std.mem.eql(u8, dep, system)) system_ordinal = ordinal;
            },
            .LINKER_OPTION => return error.UnsupportedLinkerOption,
            else => {},
        }
    }
    if (!tagged and platform != .MACOS) return error.MissingMachOPlatform;
    if (commands.len != 0) return error.BadLoadCommand;
    return .{
        .cpu = cpu,
        .name = name,
        .bytes = bytes,
        .sections = sections.items,
        .symbols = symbols orelse return error.MissingSymbolTable,
        .minos = minos,
        .sdk = sdk,
        .system_ordinal = system_ordinal,
        .install_name = install_name,
    };
}

const Reloc = struct {
    offset: usize,
    symbol: u24,
    pcrel: bool,
    length: u2,
    external: bool,
    kind: u4,

    fn at(obj: Object, s: Section, i: usize) !Reloc {
        const pos = s.hdr.reloff + i * 8;
        const off = try read(u32, obj.bytes, pos);
        const bits = try read(u32, obj.bytes, pos + 4);
        return .{ .offset = off, .symbol = @truncate(bits), .pcrel = bits & (1 << 24) != 0, .length = @truncate(bits >> 25), .external = bits & (1 << 27) != 0, .kind = @truncate(bits >> 28) };
    }
};

fn uleb(out: *Bytes, a: A, n: usize) !void {
    var value = n;
    while (value >= 128) : (value >>= 7) try out.append(a, @as(u8, @truncate(value)) | 0x80);
    try out.append(a, @intCast(value));
}
const Target = union(enum) { address: u64, imported: struct { name: []const u8, ordinal: u8 } };
const Link = struct {
    base: u64,
    shared: bool,
    platform: m.PLATFORM,
    cpu: Cpu,
    a: A,
    objects: []Object,
    defs: std.StringArrayHashMapUnmanaged(Ref) = .empty,
    exports: std.StringHashMapUnmanaged(void) = .empty,
    slots: std.AutoArrayHashMapUnmanaged(Ref, void) = .empty,
    system_lib: ?std.DynLib,
    binds_runtime: bool = false,
    system_imports: std.StringHashMapUnmanaged(void) = .empty,
    minos: u32,
    sdk: u32,
    image: []u8 = &.{},
    stubs: usize = 0,
    got: usize = 0,
    data: usize = 0,
    linkedit: usize = 0,
    bind: Bytes = .empty,
    rebase: Bytes = .empty,

    fn section(obj: Object, index: usize) !Section {
        if (index == 0 or index > obj.sections.len) return error.BadSectionIndex;
        const s = obj.sections[index - 1];
        if (s.kind == .skip) return error.ReferenceToDiscardedSection;
        return s;
    }
    fn symbol(l: *Link, ref: Ref) !Symbol {
        const symbols = l.objects[ref.object].symbols;
        if (ref.index >= symbols.len) return error.BadSymbolIndex;
        return symbols[ref.index];
    }
    fn resolve(l: *Link, ref: Ref) !Target {
        var sym = try l.symbol(ref);
        var obj = l.objects[ref.object];
        if (sym.kind & (m.N_EXT | m.N_TYPE) == (m.N_EXT | m.N_SECT)) {
            const canonical = l.defs.get(sym.name) orelse return error.UndefinedSymbol;
            sym = try l.symbol(canonical);
            obj = l.objects[canonical.object];
        }
        if (sym.kind == m.N_EXT and sym.value == 0) {
            if (l.defs.get(sym.name)) |def| {
                obj = l.objects[def.object];
                sym = try l.symbol(def);
            } else {
                if (std.mem.startsWith(u8, sym.name, "___ubsan_handle_")) {
                    const alias = try std.mem.concat(l.a, u8, &.{ "_run_link", sym.name[2..] });
                    if (l.exports.contains(alias)) return .{ .imported = .{ .name = alias, .ordinal = 2 } };
                }
                if (l.exports.contains(sym.name)) return .{ .imported = .{ .name = sym.name, .ordinal = 2 } };
                if (try l.systemSymbol(sym.name))
                    return .{ .imported = .{ .name = sym.name, .ordinal = 1 } };
                std.log.err("undefined symbol: {s}", .{sym.name});
                return error.UndefinedSymbol;
            }
        }
        if (sym.kind & m.N_TYPE != m.N_SECT) return error.UnsupportedSymbol;
        const s = try section(obj, sym.sect);
        if (sym.value < s.hdr.addr or sym.value - s.hdr.addr > s.hdr.size) return error.BadSymbolValue;
        return .{ .address = l.base + s.pos + (sym.value - s.hdr.addr) };
    }
    fn entryAddress(l: *Link, ref: Ref) !u64 {
        const sym = try l.symbol(ref);
        const s = try section(l.objects[ref.object], sym.sect);
        if (s.kind != .text or s.hdr.flags & (m.S_ATTR_PURE_INSTRUCTIONS | m.S_ATTR_SOME_INSTRUCTIONS) == 0)
            return error.InvalidMain;
        const addr = (try l.resolve(ref)).address;
        if (addr >= l.base + s.pos + s.hdr.size or (l.cpu == .arm64 and addr % 4 != 0))
            return error.InvalidMain;
        return addr;
    }
    fn systemSymbol(l: *Link, name: []const u8) !bool {
        if (l.system_imports.contains(name)) return true;
        // The public C ABI shared by both macOS architectures. The target
        // runtime's two-level imports supply additional target-specific names.
        const common = std.StaticStringMap(void).initComptime(.{
            .{"_abort"},            .{"_exit"},              .{"__exit"},   .{"_malloc"},   .{"_calloc"}, .{"_realloc"}, .{"_free"},
            .{"_memcmp"},           .{"_memcpy"},            .{"_memmove"}, .{"_memset"},   .{"_strlen"}, .{"_strcmp"},  .{"_puts"},
            .{"_putchar"},          .{"_printf"},            .{"_fprintf"}, .{"_snprintf"}, .{"_fwrite"}, .{"_read"},    .{"_write"},
            .{"___stack_chk_fail"}, .{"___stack_chk_guard"},
        });
        if (common.has(name)) return true;
        if (comptime host.os.tag != .macos) return false;
        if (l.system_lib) |*lib| {
            if (name.len > 1 and name[0] == '_') return lib.lookup(*anyopaque, try l.a.dupeZ(u8, name[1..])) != null;
        }
        return false;
    }
    fn collect(l: *Link) !void {
        for (l.objects, 0..) |obj, oi| {
            for (obj.symbols, 0..) |sym, i| {
                if (sym.kind == m.N_EXT and sym.value != 0) return error.UnsupportedCommonSymbol;
                if (sym.kind & (m.N_EXT | m.N_TYPE | m.N_STAB) != (m.N_EXT | m.N_SECT)) continue;
                const ref: Ref = .{ .object = oi, .index = i };
                const def = try l.defs.getOrPut(l.a, sym.name);
                if (def.found_existing) {
                    if (sym.desc & m.N_WEAK_DEF != 0) continue;
                    if ((try l.symbol(def.value_ptr.*)).desc & m.N_WEAK_DEF == 0) {
                        std.log.err("duplicate symbol: {s}", .{sym.name});
                        return error.DuplicateSymbol;
                    }
                }
                def.value_ptr.* = ref;
            }
        }
        for (l.objects, 0..) |obj, oi| {
            for (obj.sections) |s| {
                if (s.kind == .skip) continue;
                for (0..s.hdr.nreloc) |i| {
                    const r = try Reloc.at(obj, s, i);
                    const needs_slot = switch (l.cpu) {
                        .arm64 => r.kind == 2 or r.kind == 5 or r.kind == 6 or r.kind == 8 or r.kind == 9,
                        .x86_64 => r.kind == 2 or r.kind == 3 or r.kind == 4,
                    };
                    if (!r.external or !needs_slot) continue;
                    const ref: Ref = .{ .object = oi, .index = r.symbol };
                    const sym = try l.symbol(ref);
                    if (r.kind == 2 and (sym.kind & m.N_TYPE == m.N_SECT or l.defs.contains(sym.name))) continue;
                    try l.slots.put(l.a, ref, {});
                }
            }
        }
    }
    fn layoutSections(l: *Link, start: usize, kind: Kind) !usize {
        var pos = start;
        for (l.objects) |obj| for (obj.sections) |*s| {
            if (s.kind != kind) continue;
            const alignment = @as(usize, 1) << @intCast(s.hdr.@"align");
            const code = s.hdr.flags & (m.S_ATTR_PURE_INSTRUCTIONS | m.S_ATTR_SOME_INSTRUCTIONS) != 0;
            pos = alignTo(pos, if (code) @max(4, alignment) else alignment);
            s.pos = pos;
            pos += s.hdr.size;
            if (pos > max_image) return error.ImageTooLarge;
        };
        return pos;
    }
    fn pointer(l: *Link, pos: usize, target: Target, addend: u64) !void {
        if (pos < l.data) return error.TextRelocation;
        switch (target) {
            .address => |addr| {
                put(u64, l.image, pos, addr +% addend);
                try l.rebase.appendSlice(l.a, &.{ m.REBASE_OPCODE_SET_TYPE_IMM | 1, m.REBASE_OPCODE_SET_SEGMENT_AND_OFFSET_ULEB | @as(u8, if (l.shared) 1 else 2) });
                try uleb(&l.rebase, l.a, pos - l.data);
                try l.rebase.append(l.a, m.REBASE_OPCODE_DO_REBASE_IMM_TIMES | 1);
            },
            .imported => |imp| {
                if (addend != 0) return error.UnsupportedImportAddend;
                if (imp.ordinal == 2) l.binds_runtime = true;
                try l.bind.appendSlice(l.a, &.{ m.BIND_OPCODE_SET_DYLIB_ORDINAL_IMM | imp.ordinal, m.BIND_OPCODE_SET_SYMBOL_TRAILING_FLAGS_IMM });
                try l.bind.appendSlice(l.a, imp.name);
                try l.bind.appendSlice(l.a, &.{ 0, m.BIND_OPCODE_SET_TYPE_IMM | 1, m.BIND_OPCODE_SET_SEGMENT_AND_OFFSET_ULEB | @as(u8, if (l.shared) 1 else 2) });
                try uleb(&l.bind, l.a, pos - l.data);
                try l.bind.append(l.a, m.BIND_OPCODE_DO_BIND);
            },
        }
    }
    fn relocateIntel(l: *Link, obj: Object, s: Section, pos: usize, ref: Ref, r: Reloc) !void {
        // SIGNED, BRANCH, GOT_LOAD, GOT, SIGNED_1/_2/_4. For the latter three,
        // the assembler already includes the trailing immediate in the addend.
        if (!r.pcrel or r.length != 2 or r.kind < 1 or r.kind == 5 or r.kind > 8)
            return error.UnsupportedX86Relocation;
        const raw: i64 = try read(i32, l.image, pos);
        const next: i64 = @intCast(l.base + pos + 4);
        var displacement: i128 = undefined;
        if (r.external) {
            const dest = switch (r.kind) {
                3, 4 => l.base + l.got + 8 * (l.slots.getIndex(ref) orelse return error.MissingGotEntry),
                else => switch (try l.resolve(ref)) {
                    .address => |v| v,
                    .imported => if (r.kind == 2) l.base + l.stubs + l.cpu.stubSize() * (l.slots.getIndex(ref) orelse return error.MissingStub) else return error.ExpectedLocalAddress,
                },
            };
            displacement = @as(i128, dest) + raw - next;
        } else {
            if (r.kind == 3 or r.kind == 4) return error.UnsupportedX86Relocation;
            const target = try section(obj, r.symbol);
            // Local relocations contain a displacement between input sections.
            const input_next = @as(i128, s.hdr.addr) + r.offset + 4;
            displacement = raw + input_next - target.hdr.addr + l.base + target.pos - next;
        }
        put(i32, l.image, pos, std.math.cast(i32, displacement) orelse return error.DisplacementOutOfRange);
    }
    fn relocate(l: *Link, obj: Object, oi: usize, s: Section) !void {
        var index: usize = 0;
        while (index < s.hdr.nreloc) {
            var r = try Reloc.at(obj, s, index);
            index += 1;
            var addend: i64 = 0;
            if (l.cpu == .arm64 and r.kind == 10) {
                if (r.external or r.pcrel or r.length != 2 or index == s.hdr.nreloc) return error.BadAddend;
                addend = @as(i24, @bitCast(r.symbol));
                const off = r.offset;
                r = try Reloc.at(obj, s, index);
                index += 1;
                if (r.offset != off or r.kind < 2 or r.kind > 4) return error.BadAddend;
            }
            const width = @as(usize, 1) << r.length;
            if (r.offset > s.hdr.size or width > s.hdr.size - r.offset) return error.BadRelocationOffset;
            const pos = s.pos + r.offset;
            const ref: Ref = .{ .object = oi, .index = r.symbol };
            if (r.kind == @as(u4, if (l.cpu == .arm64) 1 else 5)) {
                // A SUBTRACTOR / UNSIGNED pair encodes (second - first + constant).
                if (r.pcrel or !r.external or r.length < 2 or index == s.hdr.nreloc) return error.BadSubtractor;
                const plus = try Reloc.at(obj, s, index);
                index += 1;
                if (plus.kind != 0 or plus.offset != r.offset or plus.length != r.length or plus.pcrel or !plus.external)
                    return error.BadSubtractor;
                const rhs = try l.resolve(ref);
                const lhs = try l.resolve(.{ .object = oi, .index = plus.symbol });
                if (lhs != .address or rhs != .address) return error.ExpectedLocalAddress;
                const delta = @as(i64, @intCast(lhs.address)) - @as(i64, @intCast(rhs.address));
                if (r.length == 2) {
                    const value = std.math.cast(i32, delta + try read(i32, l.image, pos)) orelse return error.DifferenceOutOfRange;
                    put(i32, l.image, pos, value);
                } else {
                    put(i64, l.image, pos, delta +% try read(i64, l.image, pos));
                }
                continue;
            }
            if (r.kind == 0 and r.length == 3 and !r.pcrel) {
                const raw = try read(u64, l.image, pos);
                if (r.external) {
                    try l.pointer(pos, try l.resolve(ref), raw);
                } else {
                    const dest = try section(obj, r.symbol);
                    if (raw < dest.hdr.addr or raw - dest.hdr.addr > dest.hdr.size) return error.BadLocalRelocation;
                    try l.pointer(pos, .{ .address = l.base + dest.pos }, raw - dest.hdr.addr);
                }
                continue;
            }
            if (l.cpu == .x86_64) {
                try l.relocateIntel(obj, s, pos, ref, r);
                continue;
            }
            if (!r.external or r.length != 2 or r.pcrel != (r.kind == 2 or r.kind == 3 or r.kind == 5 or r.kind == 8))
                return error.UnsupportedRelocation;
            const instr = try read(u32, l.image, pos);
            const dest: u64 = switch (r.kind) {
                2 => switch (try l.resolve(ref)) {
                    .address => |v| v,
                    .imported => l.base + l.stubs + 12 * (l.slots.getIndex(ref) orelse return error.MissingStub),
                },
                3, 4 => switch (try l.resolve(ref)) {
                    .address => |v| v,
                    .imported => return error.ExpectedLocalAddress,
                },
                5, 6, 8, 9 => l.base + l.got + 8 * (l.slots.getIndex(ref) orelse return error.MissingGotEntry),
                else => return error.UnsupportedRelocation,
            };
            const addr = @as(i64, @intCast(dest)) + addend;
            if (r.kind == 2) {
                if (instr & 0x7fffffff != 0x14000000) return error.BadBranch;
                const diff = addr - @as(i64, @intCast(l.base + pos));
                if (@mod(diff, 4) != 0 or diff < -(1 << 27) or diff >= (1 << 27)) return error.BranchOutOfRange;
                put(u32, l.image, pos, (instr & 0xfc000000) | @as(u26, @truncate(@as(u64, @bitCast(diff >> 2)))));
            } else if (r.pcrel) {
                put(u32, l.image, pos, try adrp(instr, l.base + pos, addr));
            } else {
                // LDR/STR unsigned immediate is scaled by the access width.
                var shift: u6 = 0;
                if (instr & 0x3b000000 == 0x39000000) {
                    shift = @intCast(instr >> 30);
                    if (instr & 0x04800000 == 0x04800000 and shift == 0) shift = 4;
                } else if (instr & 0x7f000000 != 0x11000000) return error.BadPageOffsetInstruction;
                const low: u32 = @intCast(@mod(addr, 4096));
                if (low % (@as(u32, 1) << @intCast(shift)) != 0) return error.MisalignedPageOffset;
                put(u32, l.image, pos, (instr & ~@as(u32, 0x3ffc00)) | ((low >> @intCast(shift)) << 10));
            }
        }
    }
};

fn adrp(instr: u32, pc: u64, addr: i64) !u32 {
    if (instr & 0x9fffffe0 != 0x90000000) return error.BadPageInstruction;
    const delta = (addr >> 12) - @as(i64, @intCast(pc >> 12));
    if (delta < -(1 << 20) or delta >= (1 << 20)) return error.PageOutOfRange;
    const imm: u21 = @truncate(@as(u64, @bitCast(delta)));
    return (instr & 0x9f00001f) | (@as(u32, imm & 3) << 29) | (@as(u32, imm >> 2) << 5);
}

const Commands = struct {
    a: A,
    bytes: Bytes = .empty,
    count: u32 = 0,
    fn add(c: *Commands, cmd: anytype) !void {
        try appendStruct(&c.bytes, c.a, cmd);
        c.count += 1;
    }
    fn segment(c: *Commands, name: []const u8, vm: u64, size: u64, offset: u64, filesz: u64, prot: u32, sections: []const m.section_64) !void {
        try c.add(m.segment_command_64{
            .segname = name16(name),
            .vmaddr = vm,
            .vmsize = size,
            .fileoff = offset,
            .filesize = filesz,
            .cmdsize = @intCast(@sizeOf(m.segment_command_64) + sections.len * @sizeOf(m.section_64)),
            .nsects = @intCast(sections.len),
            .initprot = @bitCast(prot),
            .maxprot = @bitCast(prot),
        });
        for (sections) |s| try appendStruct(&c.bytes, c.a, s);
    }
    fn path(c: *Commands, kind: m.LC, value: []const u8) !void {
        const library = kind == .LOAD_DYLIB or kind == .ID_DYLIB;
        const prefix: u32 = if (library) 24 else 12;
        const len: u32 = @intCast(alignTo(prefix + value.len + 1, 8));
        try c.add(m.load_command{ .cmd = kind, .cmdsize = len });
        try appendStruct(&c.bytes, c.a, prefix);
        if (library) {
            try appendStruct(&c.bytes, c.a, @as(u32, 0));
            try appendStruct(&c.bytes, c.a, @as(u32, if (kind == .ID_DYLIB) 0x10000 else 0));
            try appendStruct(&c.bytes, c.a, @as(u32, if (kind == .ID_DYLIB) 0x10000 else 0));
        }
        try c.bytes.appendSlice(c.a, value);
        try c.bytes.appendNTimes(c.a, 0, len - prefix - value.len);
    }
};

// An embedded ad-hoc signature covers the final load commands and file pages.
const Signing = struct {
    const identifier = "run.executable";
    const hash_start = 88 + identifier.len + 1;
    fn size(limit: usize) usize {
        return 20 + hash_start + 32 * ((limit + 4095) / 4096);
    }
    fn be(buf: []u8, offset: usize, n: usize) void {
        std.mem.writeInt(u32, buf[offset..][0..4], @intCast(n), .big);
    }
    fn finish(bytes: []u8, limit: usize, text_size: usize, shared: bool) void {
        const sig = bytes[limit..];
        be(sig, 0, 0xfade0cc0); // CSMAGIC_EMBEDDED_SIGNATURE
        be(sig, 4, sig.len);
        be(sig, 8, 1);
        be(sig, 16, 20);
        const cd = sig[20..];
        be(cd, 0, 0xfade0c02); // CSMAGIC_CODEDIRECTORY
        be(cd, 4, cd.len);
        be(cd, 8, 0x20400);
        be(cd, 12, 0x20002); // CS_LINKER_SIGNED | CS_ADHOC
        be(cd, 16, hash_start);
        be(cd, 20, 88);
        const count = (limit + 4095) / 4096;
        be(cd, 28, count);
        be(cd, 32, limit);
        cd[36..40].* = .{ 32, 2, 0, 12 }; // SHA-256, 4 KiB signing pages
        std.mem.writeInt(u64, cd[72..80], text_size, .big);
        std.mem.writeInt(u64, cd[80..88], @intFromBool(!shared), .big); // main binary
        @memcpy(cd[88..][0..identifier.len], identifier);
        for (0..count) |i| std.crypto.hash.sha2.Sha256.hash(bytes[i * 4096 .. @min(limit, (i + 1) * 4096)], cd[hash_start + i * 32 ..][0..32], .{});
    }
};

fn writeStub(cpu: Cpu, image: []u8, stub: usize, ptr: usize) !void {
    if (cpu == .x86_64) {
        image[stub..][0..2].* = .{ 0xff, 0x25 }; // jmp *disp32(%rip)
        put(i32, image, stub + 2, @intCast(@as(i64, @intCast(ptr)) - @as(i64, @intCast(stub + 6))));
        return;
    }
    put(u32, image, stub, try adrp(0x90000010, stub, @intCast(ptr)));
    put(u32, image, stub + 4, 0xf9400210 | (@as(u32, @intCast((ptr % 4096) / 8)) << 10));
    put(u32, image, stub + 8, 0xd61f0200);
}

fn outputSection(base: u64, segment: []const u8, name: []const u8, start: usize, end: usize, flags: u32) m.section_64 {
    return .{
        .sectname = name16(name),
        .segname = name16(segment),
        .addr = base + start,
        .offset = @intCast(start),
        .size = end - start,
        .@"align" = 3,
        .flags = flags,
    };
}

const Export = struct {
    name: []const u8,
    address: usize,

    fn less(_: void, x: Export, y: Export) bool {
        return std.mem.lessThan(u8, x.name, y.name);
    }
};

const ExportNode = struct {
    symbols: []const Export,
    depth: usize,
    label: []const u8,
    children: struct { start: usize, end: usize } = .{ .start = 0, .end = 0 },
    offset: usize = 0,

    fn terminal(n: ExportNode) ?Export {
        if (n.symbols.len != 0 and n.symbols[0].name.len == n.depth) return n.symbols[0];
        return null;
    }
};

// dyld looks up exported names in a compressed prefix trie. Edge offsets are
// ULEBs relative to the root, so their encoded widths depend on node layout.
fn appendExports(l: *Link, out: *Bytes) !void {
    var symbols: std.ArrayList(Export) = .empty;
    for (l.defs.keys(), l.defs.values()) |name, ref| {
        const sym = try l.symbol(ref);
        if (sym.kind & m.N_PEXT != 0) continue;
        if (name.len == 0) return error.InvalidSymbolName;
        if (sym.desc & m.N_WEAK_DEF != 0) return error.UnsupportedWeakDylibExport;
        try symbols.append(l.a, .{
            .name = name,
            .address = (try l.resolve(ref)).address - l.base,
        });
    }
    std.mem.sort(Export, symbols.items, {}, Export.less);
    var nodes: std.ArrayList(ExportNode) = .empty;
    try nodes.append(l.a, .{ .symbols = symbols.items, .depth = 0, .label = "" });
    var i: usize = 0;
    while (i < nodes.items.len) : (i += 1) {
        const node = nodes.items[i];
        const start = nodes.items.len;
        var remaining = node.symbols[@intFromBool(node.terminal() != null)..];
        while (remaining.len != 0) {
            const first = remaining[0].name;
            var count: usize = 1;
            while (count < remaining.len and remaining[count].name[node.depth] == first[node.depth]) count += 1;
            const last = remaining[count - 1].name;
            var depth = node.depth + 1;
            while (depth < first.len and depth < last.len and first[depth] == last[depth]) depth += 1;
            try nodes.append(l.a, .{ .symbols = remaining[0..count], .depth = depth, .label = first[node.depth..depth] });
            remaining = remaining[count..];
        }
        nodes.items[i].children = .{ .start = start, .end = nodes.items.len };
    }

    const origin = out.items.len;
    while (true) {
        out.shrinkRetainingCapacity(origin);
        var stable = true;
        for (nodes.items) |*node| {
            const offset = out.items.len - origin;
            if (offset > max_image) return error.ImageTooLarge;
            if (node.offset != offset) stable = false;
            node.offset = offset;
            if (node.terminal()) |symbol| {
                const bits = @bitSizeOf(usize) - @clz(symbol.address | 1);
                try uleb(out, l.a, 1 + (@as(usize, bits) + 6) / 7);
                try out.append(l.a, m.EXPORT_SYMBOL_FLAGS_KIND_REGULAR);
                try uleb(out, l.a, symbol.address);
            } else try out.append(l.a, 0);
            const children = nodes.items[node.children.start..node.children.end];
            try out.append(l.a, @intCast(children.len));
            for (children) |child| {
                try out.appendSlice(l.a, child.label);
                try out.append(l.a, 0);
                try uleb(out, l.a, child.offset);
            }
        }
        if (stable) break;
    }
}

fn frameworkDirectory(path: []const u8) ?[]const u8 {
    const directory = std.fs.path.basename(std.fs.path.dirname(path) orelse return null);
    return if (std.mem.endsWith(u8, directory, ".framework")) directory else null;
}

fn relocatableName(a: A, path: []const u8) ![]const u8 {
    const file = std.fs.path.basename(path);
    if (frameworkDirectory(path)) |directory| return std.mem.concat(a, u8, &.{ "@rpath/", directory, "/", file });
    return std.mem.concat(a, u8, &.{ "@rpath/", file });
}

fn emit(l: *Link, dylib_path: ?[]const u8, output: []const u8) ![]u8 {
    try l.collect();
    const main = l.defs.get("_main");
    const program = l.defs.get("_run_main__main");
    const trampoline = !l.shared and main == null;
    const base = l.base;
    if (trampoline and program == null) return error.MissingMain;
    const start = alignTo(try l.layoutSections(page, .text), 4);
    l.stubs = start + @as(usize, if (!trampoline) 0 else if (l.cpu == .arm64) 20 else 13);
    l.data = alignTo(l.stubs + l.slots.count() * l.cpu.stubSize(), page);
    l.got = alignTo(try l.layoutSections(l.data, .data), 8);
    const entry_got = l.got + l.slots.count() * 8;
    const data_end = entry_got + @as(usize, if (trampoline) 8 else 0);
    const init_end = try l.layoutSections(data_end, .init_funcs);
    const term_end = try l.layoutSections(init_end, .term_funcs);
    l.linkedit = alignTo(@max(l.data + 1, term_end), page);
    if (l.linkedit > max_image) return error.ImageTooLarge;
    var out: Bytes = .empty;
    try out.appendNTimes(l.a, 0, l.linkedit);
    l.image = out.items;
    for (l.objects, 0..) |obj, oi| for (obj.sections) |s| {
        if (s.kind == .skip) continue;
        if (s.hdr.flags & 0xff != m.S_ZEROFILL)
            @memcpy(l.image[s.pos..][0..s.hdr.size], try range(obj.bytes, s.hdr.offset, s.hdr.size));
        l.relocate(obj, oi, s) catch |err| {
            std.log.err("{s} ({s}): {s}", .{ obj.name, s.hdr.sectName(), @errorName(err) });
            return err;
        };
    };
    for (l.slots.keys(), 0..) |ref, i| {
        const stub = l.stubs + l.cpu.stubSize() * i;
        const ptr = l.got + 8 * i;
        try l.pointer(ptr, try l.resolve(ref), 0);
        try writeStub(l.cpu, l.image, stub, ptr);
    }
    // Tail-call run_start_program(argc, argv, program), preserving dyld's arguments.
    if (trampoline) {
        if (!l.exports.contains("_run_start_program")) return error.MissingRuntimeEntry;
        const run_entry = try l.entryAddress(program.?);
        if (l.cpu == .x86_64) {
            l.image[start..][0..3].* = .{ 0x48, 0x8d, 0x15 }; // lea program(%rip), %rdx
            put(i32, l.image, start + 3, @intCast(@as(i64, @intCast(run_entry - base)) - @as(i64, @intCast(start + 7))));
            try writeStub(l.cpu, l.image, start + 7, entry_got);
        } else {
            put(u32, l.image, start, try adrp(0x90000002, base + start, @intCast(run_entry)));
            put(u32, l.image, start + 4, 0x91000042 | (@as(u32, @intCast(run_entry % 4096)) << 10));
            try writeStub(l.cpu, l.image, start + 8, entry_got);
        }
        try l.pointer(entry_got, .{ .imported = .{ .name = "_run_start_program", .ordinal = 2 } }, 0);
    }
    try l.rebase.append(l.a, m.REBASE_OPCODE_DONE);
    try l.bind.append(l.a, m.BIND_OPCODE_DONE);
    // dyld requires each opcode stream in __LINKEDIT to be pointer-aligned.
    try l.rebase.appendNTimes(l.a, 0, alignTo(l.rebase.items.len, 8) - l.rebase.items.len);
    try l.bind.appendNTimes(l.a, 0, alignTo(l.bind.items.len, 8) - l.bind.items.len);
    const bind_offset = l.linkedit + l.rebase.items.len;
    try out.appendSlice(l.a, l.rebase.items);
    try out.appendSlice(l.a, l.bind.items);
    try out.appendNTimes(l.a, 0, alignTo(out.items.len, 8) - out.items.len);
    const export_off = out.items.len;
    if (l.shared) {
        try appendExports(l, &out);
        try out.appendNTimes(l.a, 0, alignTo(out.items.len, 8) - out.items.len);
    }
    const symoff = out.items.len;
    var nsyms: u32 = 0;
    var strings: Bytes = .empty;
    try strings.append(l.a, 0);
    for (l.defs.keys(), l.defs.values()) |name, ref| {
        const sym = try l.symbol(ref);
        if (l.shared and sym.kind & m.N_PEXT != 0) continue;
        nsyms += 1;
        const addr = (try l.resolve(ref)).address;
        const ix = out.items.len;
        try out.appendNTimes(l.a, 0, 16);
        put(u32, out.items, ix, @intCast(strings.items.len));
        out.items[ix + 4] = m.N_SECT | m.N_EXT;
        put(u16, out.items, ix + 6, sym.desc & m.N_WEAK_DEF);
        const sym_section = try Link.section(l.objects[ref.object], (try l.symbol(ref)).sect);
        out.items[ix + 5] = switch (sym_section.kind) {
            .text => 1,
            .data => 2,
            .init_funcs => 3,
            .term_funcs => if (init_end != data_end) 4 else 3,
            .skip => return error.ReferenceToDiscardedSection,
        };
        put(u64, out.items, ix + 8, addr);
        try strings.appendSlice(l.a, name);
        try strings.append(l.a, 0);
    }
    const stroff = out.items.len;
    try out.appendSlice(l.a, strings.items);
    const limit = alignTo(out.items.len, 16);
    const sigsize = if (l.platform == .MACOS) Signing.size(limit) else 0;
    try out.appendNTimes(l.a, 0, limit + sigsize - out.items.len);

    var c = Commands{ .a = l.a };
    if (!l.shared) try c.segment("__PAGEZERO", 0, base, 0, 0, 0, &.{});
    try c.segment("__TEXT", base, l.data, 0, l.data, 5, &.{outputSection(base, "__TEXT", "__text", page, l.data, m.S_ATTR_SOME_INSTRUCTIONS)});
    var data_sections: std.ArrayList(m.section_64) = .empty;
    try data_sections.append(l.a, outputSection(base, "__DATA", "__data", l.data, data_end, m.S_REGULAR));
    if (init_end != data_end) try data_sections.append(l.a, outputSection(base, "__DATA", "__mod_init_func", data_end, init_end, m.S_MOD_INIT_FUNC_POINTERS));
    if (term_end != init_end) try data_sections.append(l.a, outputSection(base, "__DATA", "__mod_term_func", init_end, term_end, m.S_MOD_TERM_FUNC_POINTERS));
    try c.segment("__DATA", base + l.data, l.linkedit - l.data, l.data, l.linkedit - l.data, 3, data_sections.items);
    try c.segment("__LINKEDIT", base + l.linkedit, alignTo(out.items.len - l.linkedit, page), l.linkedit, out.items.len - l.linkedit, 1, &.{});
    if (l.shared) {
        try c.path(.ID_DYLIB, try relocatableName(l.a, output));
    } else try c.path(.LOAD_DYLINKER, "/usr/lib/dyld");
    if (l.platform != .MACOS) try c.path(.RPATH, if (!l.shared) "@executable_path/Frameworks" else if (frameworkDirectory(output) != null) "@loader_path/.." else "@loader_path");
    try c.path(.LOAD_DYLIB, system);
    if (l.binds_runtime) try c.path(.LOAD_DYLIB, dylib_path orelse return error.MissingRuntime);
    try c.add(m.build_version_command{ .cmdsize = @sizeOf(m.build_version_command), .platform = l.platform, .minos = l.minos, .sdk = l.sdk, .ntools = 0 });
    const uuid_offset = @sizeOf(m.mach_header_64) + c.bytes.items.len + 8;
    try c.add(m.uuid_command{ .uuid = [_]u8{0} ** 16 });
    if (!l.shared) try c.add(m.entry_point_command{ .entryoff = if (main) |ref| try l.entryAddress(ref) - base else start });
    var info = std.mem.zeroes(m.dyld_info_command);
    info.cmd = .DYLD_INFO_ONLY;
    info.cmdsize = @sizeOf(m.dyld_info_command);
    info.rebase_off = @intCast(l.linkedit);
    info.rebase_size = @intCast(l.rebase.items.len);
    info.bind_off = @intCast(bind_offset);
    info.bind_size = @intCast(l.bind.items.len);
    if (symoff != export_off) {
        info.export_off = @intCast(export_off);
        info.export_size = @intCast(symoff - export_off);
    }
    try c.add(info);
    try c.add(m.symtab_command{ .symoff = @intCast(symoff), .nsyms = nsyms, .stroff = @intCast(stroff), .strsize = @intCast(strings.items.len) });
    try c.add(m.dysymtab_command{ .nextdefsym = nsyms, .iundefsym = nsyms });
    if (sigsize != 0) try c.add(m.linkedit_data_command{ .cmd = .CODE_SIGNATURE, .dataoff = @intCast(limit), .datasize = @intCast(sigsize) });
    const hdr = m.mach_header_64{
        .cputype = @intFromEnum(l.cpu),
        .cpusubtype = l.cpu.subtype(),
        .filetype = if (l.shared) m.MH_DYLIB else m.MH_EXECUTE,
        .ncmds = c.count,
        .sizeofcmds = @intCast(c.bytes.items.len),
        .flags = m.MH_NOUNDEFS | m.MH_DYLDLINK | m.MH_TWOLEVEL | @as(u32, if (l.shared) m.MH_NO_REEXPORTED_DYLIBS else m.MH_PIE),
    };
    if (@sizeOf(m.mach_header_64) + c.bytes.items.len > page) return error.LoadCommandsTooLarge;
    @memcpy(out.items[0..@sizeOf(m.mach_header_64)], std.mem.asBytes(&hdr));
    @memcpy(out.items[@sizeOf(m.mach_header_64)..][0..c.bytes.items.len], c.bytes.items);
    var digest: [32]u8 = undefined;
    std.crypto.hash.sha2.Sha256.hash(out.items[0..limit], &digest, .{});
    digest[6] = (digest[6] & 0x0f) | 0x80;
    digest[8] = (digest[8] & 0x3f) | 0x80;
    @memcpy(out.items[uuid_offset..][0..16], digest[0..16]);
    if (sigsize != 0) Signing.finish(out.items, limit, l.data, l.shared);
    return out.items;
}

const Archive = struct {
    platform: m.PLATFORM,
    cpu: ?Cpu = null,
    a: A,
    members: std.ArrayList(Object) = .empty,
    providers: std.StringHashMapUnmanaged(usize) = .empty,
    defined: std.StringHashMapUnmanaged(void) = .empty,
    active: std.ArrayList(Object) = .empty,

    fn checkCpu(ar: *Archive, obj: Object) !void {
        if (ar.cpu) |cpu| {
            if (cpu != obj.cpu) return error.MixedMachOArchitectures;
        }
        ar.cpu = obj.cpu;
    }

    fn definition(s: Symbol) bool {
        return s.kind & (m.N_STAB | m.N_TYPE | m.N_EXT) == (m.N_SECT | m.N_EXT);
    }
    fn activate(ar: *Archive, obj: Object) !void {
        try ar.checkCpu(obj);
        for (obj.symbols) |sym| {
            if (definition(sym)) try ar.defined.put(ar.a, sym.name, {});
        }
        try ar.active.append(ar.a, obj);
    }
    fn need(ar: *Archive, name: []const u8) !void {
        if (ar.defined.contains(name)) return;
        if (ar.providers.get(name)) |i| try ar.activate(ar.members.items[i]);
    }
    fn index(ar: *Archive, bytes: []const u8) !void {
        var p: usize = 8; // !<arch>\n
        var names: []const u8 = "";
        while (p < bytes.len) {
            const header = try range(bytes, p, 60);
            if (!std.mem.eql(u8, header[58..], "`\n")) return error.BadArchiveHeader;
            const size = try std.fmt.parseUnsigned(usize, std.mem.trim(u8, header[48..58], " "), 10);
            var name = std.mem.trimEnd(u8, header[0..16], " ");
            var body = try range(bytes, p + 60, size);
            p = alignTo(p + 60 + size, 2);
            if (p > bytes.len) return error.TruncatedArchive;
            if (std.mem.eql(u8, name, "//")) {
                names = body;
                continue;
            }
            if (std.mem.eql(u8, name, "/") or std.mem.eql(u8, name, "/SYM64/")) continue;
            if (std.mem.startsWith(u8, name, "#1/")) {
                const length = try std.fmt.parseUnsigned(usize, name[3..], 10);
                name = std.mem.trimEnd(u8, try range(body, 0, length), "\x00");
                body = body[length..];
            } else if (std.mem.startsWith(u8, name, "/")) {
                const offset = try std.fmt.parseUnsigned(usize, name[1..], 10);
                if (offset >= names.len) return error.BadArchiveName;
                name = names[offset..];
                name = name[0..(std.mem.indexOfScalar(u8, name, '\n') orelse return error.BadArchiveName)];
            }
            const symbol_index = std.mem.trimEnd(u8, name, "/");
            if (std.mem.eql(u8, symbol_index, "__.SYMDEF") or std.mem.eql(u8, symbol_index, "__.SYMDEF SORTED") or
                std.mem.eql(u8, symbol_index, "__.SYMDEF_64") or std.mem.eql(u8, symbol_index, "__.SYMDEF_64 SORTED")) continue;
            const obj = parse(ar.a, name, body, false, ar.platform) catch |err| {
                std.log.err("archive member {s}: {s}", .{ name, @errorName(err) });
                return err;
            };
            try ar.checkCpu(obj);
            for (obj.symbols) |sym| {
                if (!definition(sym)) continue;
                const slot = try ar.providers.getOrPut(ar.a, sym.name);
                if (!slot.found_existing) slot.value_ptr.* = ar.members.items.len;
            }
            try ar.members.append(ar.a, obj);
        }
    }
    fn select(ar: *Archive, shared: bool) !void {
        if (shared and ar.active.items.len == 0) {
            for (ar.members.items) |obj| try ar.activate(obj);
        }
        if (!shared and !ar.defined.contains("_main") and !ar.defined.contains("_run_main__main")) {
            try ar.need("_main");
            if (!ar.defined.contains("_main")) try ar.need("_run_main__main");
        }
        var i: usize = 0;
        while (i < ar.active.items.len) : (i += 1) {
            for (ar.active.items[i].symbols) |sym| {
                if (sym.kind == m.N_EXT and sym.value == 0 and sym.desc & m.N_WEAK_REF == 0)
                    try ar.need(sym.name);
            }
        }
    }
};

fn big(comptime T: type, bytes: []const u8, pos: usize) !T {
    return std.mem.readInt(T, (try range(bytes, pos, @sizeOf(T)))[0..@sizeOf(T)], .big);
}

fn machSlice(bytes: []const u8, cpu: Cpu) ![]const u8 {
    const magic = try big(u32, bytes, 0);
    if (magic != m.FAT_MAGIC and magic != m.FAT_MAGIC_64) return bytes;
    const wide = magic == m.FAT_MAGIC_64;
    const size: usize = if (wide) 32 else 20;
    const count = try big(u32, bytes, 4);
    const entries = try range(bytes, 8, @as(usize, count) * size);
    var selected: ?[]const u8 = null;
    for (0..count) |i| {
        const record = entries[i * size ..][0..size];
        if (try big(i32, record, 0) != @intFromEnum(cpu)) continue;
        const subtype = try big(u32, record, 4);
        if (subtype != @as(u32, @intCast(cpu.subtype())) and !(cpu == .x86_64 and subtype == 0x80000003)) continue;
        if (selected != null) return error.DuplicateArchitectureSlice;
        const offset = if (wide) try big(u64, record, 8) else try big(u32, record, 8);
        const length = if (wide) try big(u64, record, 16) else try big(u32, record, 12);
        const alignment = try big(u32, record, if (wide) 24 else 16);
        if (offset < 8 + entries.len or alignment >= 63 or offset % (@as(u64, 1) << @intCast(alignment)) != 0)
            return error.MalformedArchitectureSlice;
        selected = try range(bytes, @intCast(offset), @intCast(length));
    }
    return selected orelse error.MissingArchitectureSlice;
}

pub fn link(io: std.Io, a: A, output: []const u8, runtime: []const u8, inputs: []const []const u8) !void {
    return linkTarget(io, a, output, runtime, inputs, null, .MACOS, false);
}

pub fn linkArch(io: std.Io, a: A, output: []const u8, runtime: []const u8, inputs: []const []const u8, arch: std.Target.Cpu.Arch) !void {
    return linkApple(io, a, output, runtime, inputs, arch, .MACOS, false);
}

/// Link for an explicit Apple ABI. Shared output exports public object symbols;
/// an iOS application embeds the resulting library and its matching runtime.
pub fn linkApple(io: std.Io, a: A, output: []const u8, runtime: []const u8, inputs: []const []const u8, arch: std.Target.Cpu.Arch, platform: m.PLATFORM, shared: bool) !void {
    switch (platform) {
        .IOS => if (arch != .aarch64) return error.UnsupportedDeviceArchitecture,
        .MACOS, .IOSSIMULATOR => {},
        else => return error.UnsupportedApplePlatform,
    }
    return linkTarget(io, a, output, runtime, inputs, switch (arch) {
        .aarch64 => .arm64,
        .x86_64 => .x86_64,
        else => return error.UnsupportedMachOCpu,
    }, platform, shared);
}

fn linkTarget(io: std.Io, allocator: A, output: []const u8, runtime: []const u8, paths: []const []const u8, requested: ?Cpu, platform: m.PLATFORM, shared: bool) !void {
    var arena = std.heap.ArenaAllocator.init(allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cwd = std.Io.Dir.cwd();
    if (paths.len == 0) return error.MissingLinkInput;
    const path = if (runtime.len != 0) try cwd.realPathFileAlloc(io, runtime, a) else null;
    const library = if (path) |file| try cwd.readFileAlloc(io, file, a, .limited(max_image)) else null;
    var cpu_hint = requested;
    if (library) |bytes| {
        if (cpu_hint == null and try read(u32, bytes, 0) == m.MH_MAGIC_64)
            cpu_hint = std.enums.fromInt(Cpu, (try read(m.mach_header_64, bytes, 0)).cputype);
    }
    // Read thin objects before selecting universal slices, regardless of argument order.
    const buffers = try a.alloc([]const u8, paths.len);
    for (paths, buffers) |input, *buf| {
        buf.* = try cwd.readFileAlloc(io, input, a, .limited(max_image));
        if (cpu_hint == null and try read(u32, buf.*, 0) == m.MH_MAGIC_64) {
            cpu_hint = std.enums.fromInt(Cpu, (try read(m.mach_header_64, buf.*, 0)).cputype);
        }
    }
    var inputs = Archive{ .a = a, .cpu = requested, .platform = platform };
    for (paths, buffers) |input, buf| {
        const bytes = if (cpu_hint orelse inputs.cpu) |cpu| try machSlice(buf, cpu) else blk: {
            const magic = try big(u32, buf, 0);
            if (magic == m.FAT_MAGIC or magic == m.FAT_MAGIC_64) return error.AmbiguousMachOArchitecture;
            break :blk buf;
        };
        if (std.mem.startsWith(u8, bytes, "!<arch>\n")) {
            try inputs.index(bytes);
        } else {
            try inputs.activate(try parse(a, input, bytes, false, platform));
        }
    }
    try inputs.select(shared);
    const objects = inputs.active.items;
    const cpu = inputs.cpu orelse return error.MissingLinkInput;
    const same_cpu = (host.cpu.arch == .aarch64 and cpu == .arm64) or (host.cpu.arch == .x86_64 and cpu == .x86_64);
    var linker = Link{
        .shared = shared,
        .base = if (shared) 0 else executable_base,
        .platform = platform,
        .cpu = cpu,
        .a = a,
        .objects = objects,
        .system_lib = if (platform == .MACOS and host.os.tag == .macos and same_cpu) try std.DynLib.open(system) else null,
        .minos = if (platform == .MACOS) 13 << 16 else 0,
        .sdk = 0,
    };
    for (objects) |obj| {
        linker.minos = @max(linker.minos, obj.minos);
        linker.sdk = @max(linker.sdk, obj.sdk);
    }
    defer {
        if (comptime host.os.tag == .macos) {
            if (linker.system_lib) |*lib| lib.close();
        }
    }
    const install_name: ?[]const u8 = if (library) |bytes| runtime_name: {
        const dylib = try parse(a, path.?, try machSlice(bytes, cpu), true, platform);
        if (cpu != dylib.cpu) return error.RuntimeArchitectureMismatch;
        linker.minos = @max(linker.minos, dylib.minos);
        linker.sdk = @max(linker.sdk, dylib.sdk);
        for (dylib.symbols) |sym| {
            if (dylib.system_ordinal) |ordinal| {
                if (sym.kind == m.N_EXT and sym.value == 0 and sym.desc >> 8 == ordinal and sym.desc & m.N_WEAK_REF == 0)
                    try linker.system_imports.put(a, sym.name, {});
            }
            if (sym.kind == (m.N_EXT | m.N_SECT)) try linker.exports.put(a, sym.name, {});
        }
        if (platform != .MACOS) {
            if (dylib.install_name) |name| {
                if (std.mem.startsWith(u8, name, "@rpath/")) break :runtime_name name;
            }
            break :runtime_name try relocatableName(a, runtime);
        }
        if (host.os.tag == .macos) break :runtime_name path.?;
        break :runtime_name try std.mem.concat(a, u8, &.{ "@executable_path/", std.fs.path.basename(path.?) });
    } else null;
    linker.sdk = @max(linker.minos, linker.sdk);
    const bytes = try emit(&linker, install_name, output);
    try @import("link_output.zig").write(io, a, output, bytes, true);
}
