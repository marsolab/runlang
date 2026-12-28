//! Android ELF shared-library linker for PIC C and Run objects. Internal references bind locally.
const std = @import("std");
const input = @import("android_link_input.zig");
const reloc = @import("android_link_reloc.zig");
const A = input.A;

const Bytes = std.ArrayList(u8);

const page = 16384; // Android 4 KiB and 16 KiB page configurations
const Ref = struct { obj: usize, sym: usize };
const Names = std.StringHashMapUnmanaged(void);
const Index = std.StringHashMapUnmanaged(usize);
const eq = std.mem.eql;
fn reserve(a: A, b: *Bytes, size: usize, alignment: usize) !usize {
    if (!std.math.isPowerOfTwo(alignment) or alignment > page) return error.UnsupportedAlignment;
    const pos = std.mem.alignForward(usize, b.items.len, alignment);
    if (pos > input.limit or size > input.limit - pos) return error.ImageTooLarge;
    try b.appendNTimes(a, 0, pos - b.items.len + size);
    return pos;
}
fn add(a: A, b: *Bytes, data: []const u8, alignment: usize) !usize {
    const pos = try reserve(a, b, data.len, alignment);
    @memcpy(b.items[pos..][0..data.len], data);
    return pos;
}
fn str(a: A, b: *Bytes, name: []const u8) !usize {
    const pos = try add(a, b, name, 1);
    try b.append(a, 0);
    return pos;
}
fn Backend(comptime wide: bool) type {
    const F = input.Format(wide);
    const Obj = F.Object;
    const Word = if (wide) u64 else u32;
    const width = @sizeOf(Word);
    const Ph = if (wide) std.elf.Elf64_Phdr else std.elf.Elf32_Phdr;
    const Dyn = extern struct { tag: Word, val: Word };
    const Job = struct { obj: usize, section: usize, r: F.Rel };
    return struct {
        const Link = @This();
        fn segment(t: u32, flags: u32, off: usize, size: usize, alignment: usize) Ph {
            return .{ .p_type = t, .p_flags = flags, .p_offset = @intCast(off), .p_vaddr = @intCast(off), .p_paddr = @intCast(off), .p_filesz = @intCast(size), .p_memsz = @intCast(size), .p_align = @intCast(alignment) };
        }
        a: A,
        objects: []Obj,
        machine: std.elf.EM,
        defs: std.StringHashMapUnmanaged(Ref) = .empty,
        exports: Names = .empty,
        needed: std.StringArrayHashMapUnmanaged(void) = .empty,
        imports: std.StringArrayHashMapUnmanaged(bool) = .empty, // weak binding
        got: std.AutoArrayHashMapUnmanaged(Ref, void) = .empty,
        jobs: std.ArrayList(Job) = .empty,
        dynamic_relocs: std.ArrayList(F.Rel) = .empty,
        out: Bytes = .empty,
        sections: std.ArrayList(F.Sec) = .empty,
        section_names: Bytes = .empty,
        stubs: usize = 0,
        slots: usize = 0,
        imported_slots: usize = 0,

        fn activate(l: *Link, oi: usize) !void {
            const obj = &l.objects[oi];
            if (obj.arch != l.machine) return error.ElfMachineMismatch;
            obj.active = true;
            for (obj.sections) |sec| {
                if (sec.sh_flags & 2 != 0 and (sec.sh_flags & (0x400 | 0x800 | 0x200) != 0 or sec.sh_flags & 5 == 5))
                    return error.UnsupportedSectionFlags;
                const name = try input.string(obj.section_names, sec.sh_name);
                if (eq(u8, name, ".note.GNU-stack") and sec.sh_flags & 4 != 0) return error.UnsupportedExecutableStack;
                if (sec.sh_size == 0) continue;
                if (eq(u8, name, ".init") or eq(u8, name, ".fini") or
                    std.mem.startsWith(u8, name, ".ctors") or std.mem.startsWith(u8, name, ".dtors"))
                    return error.UnsupportedLegacyConstructor;
            }
            obj.offsets = try l.a.alloc(usize, obj.sections.len);
            @memset(obj.offsets, 0);
            obj.indices = try l.a.alloc(u16, obj.sections.len);
            @memset(obj.indices, 0);
            for (obj.symbols, 0..) |s, i| {
                if (s.st_shndx == 0xfff2) return error.UnsupportedCommonSymbol;
                if (s.st_type() == 10) return error.UnsupportedIndirectFunction;
                if (s.st_bind() == 0 or s.st_shndx == 0) continue;
                if (s.st_bind() != 1 and s.st_bind() != 2) return error.UnsupportedSymbolBinding;
                const name = try input.string(obj.strings, s.st_name);
                const item = try l.defs.getOrPut(l.a, name);
                if (item.found_existing) {
                    const old = item.value_ptr.*;
                    if (s.st_bind() == 2) continue;
                    if (l.objects[old.obj].symbols[old.sym].st_bind() != 2) {
                        std.log.err("duplicate ELF symbol: {s}", .{name});
                        return error.DuplicateDefinition;
                    }
                }
                item.value_ptr.* = .{ .obj = oi, .sym = i };
            }
        }
        fn select(l: *Link) !void {
            var providers: Index = .empty;
            for (l.objects, 0..) |o, i| {
                if (o.arch != l.machine) return error.ElfMachineMismatch;
                if (o.active) {
                    try l.activate(i);
                    continue;
                }
                for (o.symbols) |s| {
                    if (s.st_bind() == 0 or s.st_shndx == 0) continue;
                    const slot = try providers.getOrPut(l.a, try input.string(o.strings, s.st_name));
                    if (!slot.found_existing) slot.value_ptr.* = i;
                }
            }
            var scanned = try l.a.alloc(bool, l.objects.len);
            @memset(scanned, false);
            while (true) {
                var progress = false;
                for (l.objects, 0..) |o, i| {
                    if (!o.active or scanned[i]) continue;
                    scanned[i] = true;
                    progress = true;
                    for (o.symbols) |s| {
                        if (s.st_shndx != 0 or s.st_bind() != 1) continue;
                        const name = try input.string(o.strings, s.st_name);
                        if (!l.defs.contains(name)) if (providers.get(name)) |p| try l.activate(p);
                    }
                }
                if (!progress) break;
            }
        }
        fn imported(l: *Link, name: []const u8, weak: bool) !usize {
            var key = name;
            if (!l.exports.contains(key) and std.mem.startsWith(u8, key, "__ubsan_handle_"))
                key = try std.mem.concat(l.a, u8, &.{ "run_link_", key[2..] });
            if (!weak and !l.exports.contains(key)) {
                std.log.err("unresolved ELF symbol: {s}", .{name});
                return error.UndefinedSymbol;
            }
            const item = try l.imports.getOrPut(l.a, key);
            if (!item.found_existing or !weak) item.value_ptr.* = weak;
            return item.index;
        }
        fn target(l: *Link, ref: Ref) !union(enum) { local: u64, external: usize } {
            const obj = l.objects[ref.obj];
            const s = obj.symbols[ref.sym];
            if (s.st_bind() != 0) {
                const n = try input.string(obj.strings, s.st_name);
                if (l.defs.get(n)) |def| return .{ .local = try l.address(def) };
                if (s.st_other & 3 != 0) return error.UndefinedHiddenSymbol;
                return .{ .external = try l.imported(n, s.st_bind() == 2) };
            }
            return .{ .local = try l.address(ref) };
        }
        fn address(l: *Link, ref: Ref) !u64 {
            const o = l.objects[ref.obj];
            const s = o.symbols[ref.sym];
            if (s.st_shndx == 0xfff1) return error.UnsupportedAbsoluteSymbol;
            if (s.st_shndx >= o.sections.len or o.offsets[s.st_shndx] == 0 or s.st_value > o.sections[s.st_shndx].sh_size) return error.UnsupportedSymbolSection;
            return o.offsets[s.st_shndx] + s.st_value;
        }
        fn scan(l: *Link) !void {
            for (l.objects, 0..) |o, oi| {
                if (!o.active) continue;
                for (o.sections) |s| {
                    if (s.sh_type != 4 and s.sh_type != 9) continue;
                    if (s.sh_info >= o.sections.len) return error.InvalidRelocationSection;
                    if (o.sections[s.sh_info].sh_flags & 2 == 0) continue;
                    if (s.sh_link != o.symtab or s.sh_type != @as(u32, if (wide) 4 else 9) or s.sh_entsize != @sizeOf(F.Rel)) return error.UnsupportedRelocationTable;
                    for (try input.table(F.Rel, try input.span(o.bytes, s.sh_offset, s.sh_size))) |r| {
                        if (r.r_type() == 0) continue;
                        if (r.r_sym() >= o.symbols.len) return error.InvalidSymbolIndex;
                        const ref = Ref{ .obj = oi, .sym = r.r_sym() };
                        const sym = o.symbols[ref.sym];
                        if (sym.st_shndx == 0 and sym.st_bind() != 0) {
                            const n = try input.string(o.strings, sym.st_name);
                            const got_base = l.machine == .@"386" and r.r_type() == 10 and eq(u8, n, "_GLOBAL_OFFSET_TABLE_");
                            if (!got_base and !l.defs.contains(n)) _ = try l.imported(n, sym.st_bind() == 2);
                        }
                        if (reloc.needsGot(l.machine, r.r_type())) try l.got.put(l.a, ref, {});
                        try l.jobs.append(l.a, .{ .obj = oi, .section = s.sh_info, .r = r });
                    }
                }
            }
        }
        fn layout(l: *Link, kind: enum { rx, rw, relro, init, fini, exidx }) !void {
            for (l.objects) |o| {
                if (!o.active) continue;
                for (o.sections, 0..) |s, i| {
                    if (s.sh_flags & 2 == 0) continue;

                    const name = try input.string(o.section_names, s.sh_name);
                    const matches = switch (s.sh_type) {
                        14 => kind == .init,
                        15 => kind == .fini,
                        0x70000001 => if (o.arch == .ARM) kind == .exidx else if (o.arch == .X86_64) kind == .rx else return error.UnsupportedAllocatedSection, // SHT_X86_64_UNWIND
                        1, 7, 8 => if (s.sh_flags & 1 == 0) kind == .rx else if (std.mem.startsWith(u8, name, ".data.rel.ro")) kind == .relro else kind == .rw,
                        else => return error.UnsupportedAllocatedSection,
                    };
                    if (!matches) continue;
                    if (s.sh_type == 14 or s.sh_type == 15) {
                        if (s.sh_addralign > width or s.sh_size % width != 0) return error.InvalidConstructorArray;
                        if (!eq(u8, name, ".init_array") and !eq(u8, name, ".fini_array"))
                            return error.UnsupportedConstructorPriority;
                    }
                    if (s.sh_size > input.limit or s.sh_addralign > page) return error.UnsupportedSectionLayout;
                    const p = try reserve(l.a, &l.out, @intCast(s.sh_size), @intCast(@max(1, s.sh_addralign)));
                    o.offsets[i] = p;
                    o.indices[i] = try l.section(name, s.sh_type, s.sh_flags, p, @intCast(s.sh_size), @intCast(s.sh_addralign), @intCast(s.sh_entsize), 0);
                    if (l.machine == .ARM and s.sh_type == 0x70000001) {
                        if (s.sh_link >= o.indices.len or o.indices[s.sh_link] == 0 or s.sh_size % 8 != 0 or s.sh_addralign > 4) return error.InvalidExidx;
                        l.sections.items[o.indices[i]].sh_link = o.indices[s.sh_link];
                    }
                    if (s.sh_type != 8) @memcpy(l.out.items[p..][0..@intCast(s.sh_size)], try input.span(o.bytes, s.sh_offset, s.sh_size));
                }
            }
        }
        fn section(l: *Link, name: []const u8, kind: u32, flags: Word, off: usize, size: usize, alignment: usize, entsize: usize, link: u32) !u16 {
            if (l.sections.items.len >= 0xff00) return error.TooManySections;
            const idx: u16 = @intCast(l.sections.items.len);
            try l.sections.append(l.a, .{ .sh_name = @intCast(try str(l.a, &l.section_names, name)), .sh_type = kind, .sh_flags = flags, .sh_offset = @intCast(off), .sh_addr = if (flags & 2 != 0) @intCast(off) else 0, .sh_size = @intCast(size), .sh_link = link, .sh_info = 0, .sh_addralign = @intCast(alignment), .sh_entsize = @intCast(entsize) });
            return idx;
        }
        fn pointer(l: *Link, off: usize, symbol: usize, kind: u32, value: i64) !void {
            const info: Word = (@as(Word, @intCast(symbol)) << (if (wide) 32 else 8)) | kind;
            var r = std.mem.zeroes(F.Rel);
            r.r_offset = @intCast(off);
            r.r_info = info;
            if (wide) r.r_addend = value else reloc.put(l.out.items, off, u32, @truncate(@as(u64, @bitCast(value))));
            try l.dynamic_relocs.append(l.a, r);
        }
        fn fix(l: *Link) !void {
            const relative: u32 = switch (l.machine) {
                .AARCH64 => 1027,
                .ARM => 23,
                else => 8,
            };
            const abs: u32 = switch (l.machine) {
                .AARCH64 => 257,
                .ARM => 2,
                else => 1,
            };
            for (l.imports.keys(), 0..) |_, i| {
                const pc = l.stubs + i * 16;
                const slot = l.imported_slots + i * width;
                try reloc.stub(l.machine, l.out.items[pc..], pc, slot);
                try l.pointer(slot, i + 1, abs, 0);
            }
            for (l.got.keys(), 0..) |ref, i| {
                const slot = l.slots + i * width;
                switch (try l.target(ref)) {
                    .local => |v| try l.pointer(slot, 0, relative, @intCast(v)),
                    .external => |idx| try l.pointer(slot, idx + 1, abs, 0),
                }
            }
            for (l.jobs.items) |job| {
                const o = l.objects[job.obj];
                const s = o.sections[job.section];
                const r = job.r;
                const k: u32 = r.r_type();
                if (r.r_offset > s.sh_size) return error.InvalidRelocationOffset;
                const off = o.offsets[job.section] + @as(usize, @intCast(r.r_offset));
                const bytes = l.out.items[off..][0..@intCast(s.sh_size - r.r_offset)];
                if (bytes.len < 4) return error.InvalidRelocationOffset;
                const addend: i64 = if (wide) r.r_addend else try reloc.addend32(l.machine, k, bytes);
                const ref = Ref{ .obj = job.obj, .sym = r.r_sym() };
                if (l.machine == .@"386" and k == 10) {
                    try reloc.apply32(l.machine, k, bytes, off, l.slots, addend, l.slots);
                    continue;
                }
                const value = if (reloc.needsGot(l.machine, k)) l.slots + width * l.got.getIndex(ref).? else blk: {
                    const resolved = try l.target(ref);
                    if (k == abs or (l.machine == .ARM and k == 38)) {
                        if (s.sh_flags & 1 == 0) return error.AndroidTextRelocation;
                        if (bytes.len < width) return error.InvalidRelocationOffset;
                        switch (resolved) {
                            .local => |v| try l.pointer(off, 0, relative, try std.math.add(i64, @intCast(v), addend)),
                            .external => |idx| try l.pointer(off, idx + 1, abs, addend),
                        }
                        continue;
                    }
                    break :blk switch (resolved) {
                        .local => |v| v,
                        .external => |idx| if (reloc.branch(l.machine, k)) l.stubs + 16 * idx + @as(usize, if (l.machine != .ARM) 0 else if (k == 10 or k == 30) 1 else 4) else return error.UnsupportedDirectImportRelocation,
                    };
                };
                if (wide) {
                    if ((l.machine == .X86_64 and (k == 10 or k == 11)) or (l.machine == .AARCH64 and k == 258)) return error.NonPicRelocation;
                    try reloc.apply(l.machine, k, bytes, off, value, addend);
                } else try reloc.apply32(l.machine, k, bytes, off, value, addend, l.slots);
            }
        }

        fn emit(l: *Link, soname: []const u8) !void {
            try l.select();
            if (l.defs.count() == 0) return error.NoDefinitions;
            try l.scan();
            try l.section_names.append(l.a, 0);
            try l.sections.append(l.a, std.mem.zeroes(F.Sec));
            const phnum: usize = if (l.machine == .ARM) 6 else 5;
            _ = try reserve(l.a, &l.out, @sizeOf(F.Hdr) + phnum * @sizeOf(Ph), width);
            try l.layout(.rx);
            l.stubs = try reserve(l.a, &l.out, 16 * l.imports.count(), 16);
            _ = try l.section(".plt", 1, 6, l.stubs, 16 * l.imports.count(), 16, 0, 0);
            const exidx = try reserve(l.a, &l.out, 0, 4);
            try l.layout(.exidx);
            const rx_end = l.out.items.len;
            const rw = try reserve(l.a, &l.out, 0, page);
            try l.layout(.rw);
            const relro = try reserve(l.a, &l.out, 0, page);
            try l.layout(.relro);
            const init = try reserve(l.a, &l.out, 0, width);
            try l.layout(.init);
            const fini = l.out.items.len;
            try l.layout(.fini);
            const arrays_end = l.out.items.len;
            l.slots = try reserve(l.a, &l.out, l.got.count() * width, width);
            l.imported_slots = try reserve(l.a, &l.out, l.imports.count() * width, width);
            _ = try l.section(".got", 1, 3, l.slots, l.out.items.len - l.slots, width, width, 0);
            try l.fix();
            // EHABI binary-searches this table by function address.
            if (l.machine == .ARM) {
                var last: i64 = -1;
                var i = exidx;
                while (i < rx_end) : (i += 8) {
                    const raw: u31 = @truncate(std.mem.readInt(u32, l.out.items[i..][0..4], .little));
                    const addr = @as(i64, @intCast(i)) + @as(i31, @bitCast(raw));
                    if (addr <= last or addr >= @as(i64, @intCast(exidx))) return error.InvalidExidxOrder;
                    last = addr;
                }
            }
            var strings: Bytes = .empty;
            try strings.append(l.a, 0);
            var dyn: std.ArrayList(Dyn) = .empty;
            for (l.needed.keys()) |name| try dyn.append(l.a, .{ .tag = 1, .val = @intCast(try str(l.a, &strings, name)) });
            try dyn.append(l.a, .{ .tag = 14, .val = @intCast(try str(l.a, &strings, soname)) });
            var syms: std.ArrayList(F.Sym) = .empty;
            try syms.append(l.a, std.mem.zeroes(F.Sym));
            for (l.imports.keys(), l.imports.values()) |name, weak| {
                var sym = std.mem.zeroes(F.Sym);
                sym.st_name = @intCast(try str(l.a, &strings, name));
                sym.st_info = if (weak) 0x20 else 0x10;
                try syms.append(l.a, sym);
            }
            for (l.objects, 0..) |o, oi| {
                if (!o.active) continue;
                for (o.symbols, 0..) |sym, si| {
                    if (sym.st_bind() == 0 or sym.st_shndx == 0 or sym.st_other & 3 == 1 or sym.st_other & 3 == 2) continue;
                    const name = try input.string(o.strings, sym.st_name);
                    const ref = l.defs.get(name) orelse continue;
                    if (ref.obj != oi or ref.sym != si) continue;
                    if (sym.st_shndx >= o.indices.len) return error.UnsupportedSymbolSection;
                    if (o.indices[sym.st_shndx] == 0) continue;
                    var out = sym;
                    out.st_value = @intCast(try l.address(ref));
                    out.st_shndx = o.indices[sym.st_shndx];
                    out.st_name = @intCast(try str(l.a, &strings, name));
                    try syms.append(l.a, out);
                }
            }
            const stroff = try add(l.a, &l.out, strings.items, 1);
            const stridx = try l.section(".dynstr", 3, 2, stroff, strings.items.len, 1, 0, 0);
            const symoff = try add(l.a, &l.out, std.mem.sliceAsBytes(syms.items), width);
            const symidx = try l.section(".dynsym", 11, 2, symoff, l.out.items.len - symoff, width, @sizeOf(F.Sym), stridx);
            l.sections.items[symidx].sh_info = 1;
            const buckets = @max(1, syms.items.len / 2);
            const hash = try reserve(l.a, &l.out, 4 * (2 + buckets + syms.items.len), 4);
            reloc.put(l.out.items, hash, u32, @intCast(buckets));
            reloc.put(l.out.items, hash + 4, u32, @intCast(syms.items.len));
            for (syms.items[1..], 1..) |sym, i| {
                const name = try input.string(strings.items, sym.st_name);
                var h: u32 = 0;
                for (name) |c| {
                    h = (h << 4) +% c;
                    const high = h & 0xf0000000;
                    h = (h ^ (high >> 24)) & ~high;
                }
                const bucket = hash + 8 + 4 * (h % buckets);
                const next = std.mem.readInt(u32, l.out.items[bucket..][0..4], .little);
                reloc.put(l.out.items, hash + 8 + 4 * (buckets + i), u32, next);
                reloc.put(l.out.items, bucket, u32, @intCast(i));
            }
            _ = try l.section(".hash", 5, 2, hash, l.out.items.len - hash, 4, 4, symidx);
            const rel = try add(l.a, &l.out, std.mem.sliceAsBytes(l.dynamic_relocs.items), width);
            const relsize = l.out.items.len - rel;
            _ = try l.section(if (wide) ".rela.dyn" else ".rel.dyn", if (wide) 4 else 9, 2, rel, relsize, width, @sizeOf(F.Rel), symidx);
            const tags = [_]struct { usize, usize }{
                .{ 4, hash },                  .{ 5, stroff },                    .{ 10, strings.items.len },               .{ 6, symoff }, .{ 11, @sizeOf(F.Sym) },
                .{ if (wide) 7 else 17, rel }, .{ if (wide) 8 else 18, relsize }, .{ if (wide) 9 else 19, @sizeOf(F.Rel) }, .{ 25, init },  .{ 27, fini - init },
                .{ 26, fini },                 .{ 28, arrays_end - fini },        .{ 16, 0 },                               .{ 0, 0 },
            };
            for (tags) |tag| try dyn.append(l.a, .{ .tag = @intCast(tag[0]), .val = @intCast(tag[1]) });
            const dy = try add(l.a, &l.out, std.mem.sliceAsBytes(dyn.items), width);
            const dysize = l.out.items.len - dy;
            _ = try l.section(".dynamic", 6, 3, dy, dysize, width, @sizeOf(Dyn), stridx);
            const ph = [_]Ph{ segment(1, 5, 0, rx_end, page), segment(1, 6, rw, l.out.items.len - rw, page), segment(2, 6, dy, dysize, width), segment(0x6474e551, 6, 0, 0, 16), segment(0x6474e552, 4, relro, l.out.items.len - relro, page), segment(0x70000001, 4, exidx, rx_end - exidx, 4) };
            @memcpy(l.out.items[@sizeOf(F.Hdr)..][0 .. phnum * @sizeOf(Ph)], std.mem.sliceAsBytes(ph[0..phnum]));
            var hdr = std.mem.zeroes(F.Hdr);
            @memcpy(hdr.e_ident[0..7], if (wide) "\x7fELF\x02\x01\x01" else "\x7fELF\x01\x01\x01");
            hdr.e_type = .DYN;
            hdr.e_machine = l.machine;
            hdr.e_version = 1;
            hdr.e_flags = if (l.machine == .ARM) 0x05000200 else 0;
            hdr.e_ehsize = @sizeOf(F.Hdr);
            hdr.e_phoff = @sizeOf(F.Hdr);
            hdr.e_phnum = @intCast(phnum);
            hdr.e_phentsize = @sizeOf(Ph);
            hdr.e_shstrndx = try l.section(".shstrtab", 3, 0, l.out.items.len, 0, 1, 0, 0);
            l.sections.items[hdr.e_shstrndx].sh_size = @intCast(l.section_names.items.len);
            _ = try add(l.a, &l.out, l.section_names.items, 1);
            hdr.e_shoff = @intCast(try add(l.a, &l.out, std.mem.sliceAsBytes(l.sections.items), width));
            hdr.e_shnum = @intCast(l.sections.items.len);
            hdr.e_shentsize = @sizeOf(F.Sec);
            @memcpy(l.out.items[0..@sizeOf(F.Hdr)], std.mem.asBytes(&hdr));
        }
        fn library(l: *Link, bytes: []const u8, path: []const u8) !void {
            const lib = try Obj.parse(bytes, true);
            if (lib.arch != l.machine) return error.ElfMachineMismatch;
            var name = std.fs.path.basename(path);
            for (lib.sections) |s| {
                if (s.sh_type != 6) continue;
                if (s.sh_link >= lib.sections.len) return error.InvalidStringTable;
                const st = lib.sections[s.sh_link];
                const strings = try input.span(bytes, st.sh_offset, st.sh_size);
                for (try input.table(Dyn, try input.span(bytes, s.sh_offset, s.sh_size))) |d| {
                    if (d.tag == 14) name = try input.string(strings, @intCast(d.val));
                    if (d.tag == 0) break;
                }
            }
            if (name.len == 0 or std.mem.indexOfAny(u8, name, "/\\") != null) return error.InvalidSoname;
            try l.needed.put(l.a, name, {});
            var versions: ?[]align(1) const u16 = null;
            for (lib.sections) |s| if (s.sh_type == 0x6fffffff and s.sh_link == lib.symtab) {
                versions = try input.table(u16, try input.span(bytes, s.sh_offset, s.sh_size));
                if (versions.?.len != lib.symbols.len) return error.BadVersions;
            };
            for (lib.symbols, 0..) |s, i| {
                if (versions) |v| if (v[i] == 0 or v[i] & 0x8000 != 0) continue;
                if (s.st_shndx != 0 and (s.st_bind() == 1 or s.st_bind() == 2) and (s.st_type() <= 2) and (s.st_other & 3 == 0 or s.st_other & 3 == 3)) try l.exports.put(l.a, try input.string(lib.strings, s.st_name), {});
            }
        }
        fn run(io: std.Io, a: A, machine: std.elf.EM, output: []const u8, runtime: []const u8, inputs: []const []const u8) !void {
            const cwd = std.Io.Dir.cwd();
            var objects: std.ArrayList(Obj) = .empty;
            var l = Link{ .a = a, .objects = &.{}, .machine = machine };
            if (runtime.len != 0) try l.library(try cwd.readFileAlloc(io, runtime, a, .limited(input.limit)), runtime);
            for (inputs) |path| {
                const bytes = try cwd.readFileAlloc(io, path, a, .limited(input.limit));
                if (std.mem.startsWith(u8, bytes, "!<arch>\n")) try F.readArchive(a, bytes, &objects) else if (bytes.len >= 18 and std.mem.eql(u8, bytes[0..4], "\x7fELF") and std.mem.readInt(u16, bytes[16..18], .little) == 3) try l.library(bytes, path) else {
                    var o = try Obj.parse(bytes, false);
                    o.active = true;
                    try objects.append(a, o);
                }
            }
            l.objects = objects.items;
            try l.emit(std.fs.path.basename(output));
            try @import("link_output.zig").write(io, a, output, l.out.items, false);
        }
    };
}
/// Link PIC objects and lazily selected archive members into an Android DSO.
/// Pass the target runtime DSO (or "" for none), and include target-API NDK
/// stub DSOs in inputs to resolve platform imports. Dependencies use DT_SONAME
/// with a basename fallback. The output is replaced only after relocation.
pub fn linkArch(io: std.Io, a: std.mem.Allocator, output: []const u8, runtime: []const u8, inputs: []const []const u8, arch: std.Target.Cpu.Arch) !void {
    if (comptime @import("builtin").cpu.arch.endian() != .little) return error.UnsupportedLinkerHost;
    var arena = std.heap.ArenaAllocator.init(a);
    defer arena.deinit();
    const m: std.elf.EM = switch (arch) {
        .x86_64 => .X86_64,
        .aarch64 => .AARCH64,
        .arm, .thumb => .ARM,
        .x86 => .@"386",
        else => return error.UnsupportedAndroidArch,
    };
    if (arch == .x86_64 or arch == .aarch64) return Backend(true).run(io, arena.allocator(), m, output, runtime, inputs);
    return Backend(false).run(io, arena.allocator(), m, output, runtime, inputs);
}
