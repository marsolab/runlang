//! In-process ELF64 executable linker for Linux/glibc. Fixed virtual addresses
//! allow local absolute pointers without dynamic text relocations.
const std = @import("std");
const input = @import("elf_link_input.zig");
const reloc = @import("elf_link_reloc.zig");
const A = input.A;
const Obj = input.Object;
const Bytes = std.ArrayList(u8);
const base: u64 = 0x400000;
const page = 65536; // valid PT_LOAD alignment on 4/16/64 KiB kernels
const Ref = struct { obj: usize, sym: usize };
const Names = std.StringHashMapUnmanaged(void);
const Index = std.StringHashMapUnmanaged(usize);
const Job = struct { obj: usize, section: usize, r: input.Rela };
const Dyn = extern struct { tag: u64, val: u64 };
const Ph = std.elf.Elf64_Phdr;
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
fn segment(t: u32, flags: u32, off: u64, size: u64, alignment: u64) Ph {
    return .{ .p_type = t, .p_flags = flags, .p_offset = off, .p_vaddr = base + off, .p_paddr = base + off, .p_filesz = size, .p_memsz = size, .p_align = alignment };
}

const Link = struct {
    a: A,
    objects: []Obj,
    machine: std.elf.EM,
    defs: std.StringHashMapUnmanaged(Ref) = .empty,
    exports: Names = .empty,
    have_libc: bool = false,
    imports: std.StringArrayHashMapUnmanaged(bool) = .empty, // weak binding
    got: std.AutoArrayHashMapUnmanaged(Ref, void) = .empty,
    jobs: std.ArrayList(Job) = .empty,
    dynamic_relocs: std.ArrayList(input.Rela) = .empty,
    out: Bytes = .empty,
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
        if (!l.defs.contains("main") and !l.defs.contains("run_main__main") and !l.defs.contains("run_program_main")) {
            for ([_][]const u8{ "main", "run_main__main", "run_program_main" }) |n| if (providers.get(n)) |i| {
                try l.activate(i);
                break;
            };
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
        if (!weak and !l.exports.contains(key) and (l.have_libc or !libcSymbol(key))) {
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
        if (s.st_shndx == 0xfff1) return s.st_value;
        if (s.st_shndx >= o.sections.len or o.offsets[s.st_shndx] == 0 or s.st_value > o.sections[s.st_shndx].sh_size) return error.UnsupportedSymbolSection;
        return base + o.offsets[s.st_shndx] + s.st_value;
    }
    fn scan(l: *Link) !void {
        for (l.objects, 0..) |o, oi| {
            if (!o.active) continue;
            for (o.sections) |s| {
                if (s.sh_type != 4 and s.sh_type != 9) continue;
                if (s.sh_info >= o.sections.len) return error.InvalidRelocationSection;
                if (o.sections[s.sh_info].sh_flags & 2 == 0) continue;
                if (s.sh_link != o.symtab or s.sh_type != 4 or s.sh_entsize != @sizeOf(input.Rela)) return error.UnsupportedRelocationTable;
                for (try input.table(input.Rela, try input.span(o.bytes, s.sh_offset, s.sh_size))) |r| {
                    if (r.r_type() == 0) continue;
                    if (r.r_sym() >= o.symbols.len) return error.InvalidSymbolIndex;
                    const ref = Ref{ .obj = oi, .sym = r.r_sym() };
                    const sym = o.symbols[ref.sym];
                    if (sym.st_shndx == 0 and sym.st_bind() != 0) {
                        const n = try input.string(o.strings, sym.st_name);
                        if (!l.defs.contains(n)) _ = try l.imported(n, sym.st_bind() == 2);
                    }
                    if (reloc.needsGot(l.machine, r.r_type())) try l.got.put(l.a, ref, {});
                    try l.jobs.append(l.a, .{ .obj = oi, .section = s.sh_info, .r = r });
                }
            }
        }
    }
    fn layout(l: *Link, kind: enum { rx, rw, init, fini }) !void {
        for (l.objects) |o| {
            if (!o.active) continue;
            for (o.sections, 0..) |s, i| {
                if (s.sh_flags & 2 == 0) continue;

                const matches = switch (s.sh_type) {
                    14 => kind == .init,
                    15 => kind == .fini,
                    0x70000001 => if (o.arch == .X86_64) kind == .rx else return error.UnsupportedAllocatedSection, // SHT_X86_64_UNWIND
                    1, 7, 8 => if (s.sh_flags & 1 == 0) kind == .rx else kind == .rw,
                    else => return error.UnsupportedAllocatedSection,
                };
                if (!matches) continue;
                if (s.sh_type == 14 or s.sh_type == 15) {
                    if (s.sh_addralign > 8 or s.sh_size % 8 != 0) return error.InvalidConstructorArray;
                    const name = try input.string(o.section_names, s.sh_name);
                    if (!eq(u8, name, ".init_array") and !eq(u8, name, ".fini_array"))
                        return error.UnsupportedConstructorPriority;
                }
                const p = try reserve(l.a, &l.out, @intCast(s.sh_size), @intCast(@max(1, s.sh_addralign)));
                o.offsets[i] = p;
                if (s.sh_type != 8) @memcpy(l.out.items[p..][0..@intCast(s.sh_size)], try input.span(o.bytes, s.sh_offset, s.sh_size));
            }
        }
    }
    fn dynPointer(l: *Link, offset: usize, index: usize, addend: i64) !void {
        const k: u32 = if (l.machine == .X86_64) 1 else 257;
        try l.dynamic_relocs.append(l.a, .{ .r_offset = base + offset, .r_info = (@as(u64, index + 1) << 32) | k, .r_addend = addend });
    }
    fn fix(l: *Link) !void {
        for (l.imports.keys(), 0..) |_, i| {
            const stub = l.stubs + 16 * i;
            const slot = l.imported_slots + 8 * i;
            try reloc.stub(l.machine, l.out.items[stub..], base + stub, base + slot);
            try l.dynPointer(slot, i, 0);
        }
        for (l.got.keys(), 0..) |ref, i| {
            const slot = l.slots + i * 8;
            switch (try l.target(ref)) {
                .local => |v| reloc.put(l.out.items, slot, u64, v),
                .external => |idx| try l.dynPointer(slot, idx, 0),
            }
        }
        for (l.jobs.items) |job| {
            const o = l.objects[job.obj];
            const r = job.r;
            const s = o.sections[job.section];
            if (r.r_offset > s.sh_size) return error.InvalidRelocationOffset;
            const start = o.offsets[job.section];
            const off = start + @as(usize, @intCast(r.r_offset));
            const ref = Ref{ .obj = job.obj, .sym = r.r_sym() };
            const k = r.r_type();
            const value = if (l.got.getIndex(ref) != null and reloc.needsGot(l.machine, k))
                base + l.slots + 8 * l.got.getIndex(ref).?
            else switch (try l.target(ref)) {
                .local => |v| v,
                .external => |idx| blk: {
                    if (reloc.branch(l.machine, k)) break :blk base + l.stubs + 16 * idx;
                    if (reloc.absolute64(l.machine, k) and s.sh_flags & 1 != 0) {
                        if (s.sh_size - r.r_offset < 8) return error.InvalidRelocationOffset;
                        try l.dynPointer(off, idx, r.r_addend);
                        continue;
                    }
                    return error.UnsupportedDirectImportRelocation;
                },
            };
            reloc.apply(l.machine, k, l.out.items[off .. start + @as(usize, @intCast(s.sh_size))], base + off, value, r.r_addend) catch |err| {
                std.log.err("ELF relocation {d}: {s}", .{ k, @errorName(err) });
                return err;
            };
        }
    }
    fn emit(l: *Link, runtime: []const u8) !void {
        try l.select();
        const normal = l.defs.get("main");
        const entry = normal orelse l.defs.get("run_main__main") orelse l.defs.get("run_program_main") orelse return error.MissingMain;
        const entry_sym = l.objects[entry.obj].symbols[entry.sym];
        if (entry_sym.st_shndx >= l.objects[entry.obj].sections.len or l.objects[entry.obj].sections[entry_sym.st_shndx].sh_flags & 4 == 0) return error.InvalidMain;
        const start_idx = try l.imported("__libc_start_main", false);
        const wrapper_idx = if (normal == null) try l.imported("run_start_program", false) else 0;
        try l.scan();
        const phnum = 6;
        _ = try reserve(l.a, &l.out, 64 + phnum * @sizeOf(Ph), 8);
        const interp = if (l.machine == .X86_64) "/lib64/ld-linux-x86-64.so.2" else "/lib/ld-linux-aarch64.so.1";
        const interp_off = try str(l.a, &l.out, interp);
        try l.layout(.rx);
        const start = try reserve(l.a, &l.out, 48, 16);
        const wrapper = try reserve(l.a, &l.out, 16, 8);
        l.stubs = try reserve(l.a, &l.out, 16 * l.imports.count(), 16);
        const rx_end = l.out.items.len;
        const rw_start = try reserve(l.a, &l.out, 0, page);
        try l.layout(.rw);
        const init = try reserve(l.a, &l.out, 0, 8);
        try l.layout(.init);
        const fini = l.out.items.len;
        try l.layout(.fini);
        const arrays_end = l.out.items.len;
        l.slots = try reserve(l.a, &l.out, l.got.count() * 8, 8);
        l.imported_slots = try reserve(l.a, &l.out, l.imports.count() * 8, 8);
        try l.fix();
        const entry_addr = try l.address(entry);
        if (normal == null) try reloc.wrapper(l.machine, l.out.items[wrapper..], base + wrapper, entry_addr, base + l.stubs + 16 * wrapper_idx);
        try reloc.startup(l.machine, l.out.items[start..], base + start, if (normal != null) entry_addr else base + wrapper, base + l.stubs + 16 * start_idx);

        var strings: Bytes = .empty;
        try strings.append(l.a, 0);
        const rt = try str(l.a, &strings, std.fs.path.basename(runtime));
        const libc = try str(l.a, &strings, "libc.so.6");
        // A Windows host's drive path does not name a directory in Linux.
        const search_path = if (@import("builtin").os.tag == .windows) "$ORIGIN" else std.fs.path.dirname(runtime) orelse ".";
        const dir = try str(l.a, &strings, search_path);
        const symoff = try reserve(l.a, &l.out, (l.imports.count() + 1) * 24, 8);
        for (l.imports.keys(), l.imports.values(), 1..) |name, weak, i| {
            reloc.put(l.out.items, symoff + i * 24, u32, @intCast(try str(l.a, &strings, name)));
            l.out.items[symoff + i * 24 + 4] = if (weak) 0x20 else 0x10;
        }
        const stroff = try add(l.a, &l.out, strings.items, 1);
        // The executable exports no dynamic definitions. Its SysV hash table
        // has one empty bucket and one chain entry per dynamic symbol.
        const hash = try reserve(l.a, &l.out, 4 * (4 + l.imports.count()), 4);
        reloc.put(l.out.items, hash, u32, 1);
        reloc.put(l.out.items, hash + 4, u32, @intCast(l.imports.count() + 1));
        const rela = try add(l.a, &l.out, std.mem.sliceAsBytes(l.dynamic_relocs.items), 8);
        const dynoff = try reserve(l.a, &l.out, 0, 8);
        const dynamics = [_]Dyn{
            .{ .tag = 1, .val = rt },                              .{ .tag = 1, .val = libc },          .{ .tag = 29, .val = dir },
            .{ .tag = 4, .val = base + hash },                     .{ .tag = 5, .val = base + stroff }, .{ .tag = 10, .val = strings.items.len },
            .{ .tag = 6, .val = base + symoff },                   .{ .tag = 11, .val = 24 },           .{ .tag = 7, .val = base + rela },
            .{ .tag = 8, .val = l.dynamic_relocs.items.len * 24 }, .{ .tag = 9, .val = 24 },            .{ .tag = 25, .val = base + init },
            .{ .tag = 27, .val = fini - init },                    .{ .tag = 26, .val = base + fini },  .{ .tag = 28, .val = arrays_end - fini },
            .{ .tag = 21, .val = 0 },                              .{ .tag = 0, .val = 0 },
        };
        _ = try add(l.a, &l.out, std.mem.asBytes(&dynamics), 8);
        const ph = [_]Ph{
            segment(6, 4, 64, phnum * @sizeOf(Ph), 8),            segment(3, 4, interp_off, interp.len + 1, 1),
            segment(1, 5, 0, rx_end, page),                       segment(1, 6, rw_start, l.out.items.len - rw_start, page),
            segment(2, 6, dynoff, @sizeOf(@TypeOf(dynamics)), 8), segment(0x6474e551, 6, 0, 0, 16),
        };
        @memcpy(l.out.items[64..][0..@sizeOf(@TypeOf(ph))], std.mem.asBytes(&ph));
        var h = std.mem.zeroes(input.Hdr);
        @memcpy(h.e_ident[0..7], "\x7fELF\x02\x01\x01");
        h.e_type = .EXEC;
        h.e_machine = l.machine;
        h.e_version = 1;
        h.e_entry = base + start;
        h.e_ehsize = 64;
        h.e_phoff = 64;
        h.e_phentsize = @sizeOf(Ph);
        h.e_phnum = phnum;
        try @import("elf_link_sections.zig").finish(l.a, &l.out, &h, l.objects, l.defs, .{
            .start = start,
            .wrapper = wrapper,
            .stubs = l.stubs,
            .imports = l.imports.count(),
            .slots = l.slots,
            .got_size = (l.got.count() + l.imports.count()) * 8,
            .symoff = symoff,
            .stroff = stroff,
            .strsize = strings.items.len,
            .hash = hash,
            .rela = rela,
            .relasize = l.dynamic_relocs.items.len * 24,
            .dynoff = dynoff,
            .dynsize = @sizeOf(@TypeOf(dynamics)),
        });
        @memcpy(l.out.items[0..64], std.mem.asBytes(&h));
    }
};

// Cross-linking does not require a target sysroot. These stable glibc APIs
// cover the C calls emitted by Run. Runtime definitions come from .dynsym.
fn libcSymbol(name: []const u8) bool {
    const names = "__printf_chk __fprintf_chk __sprintf_chk __snprintf_chk __vprintf_chk __vfprintf_chk __vsprintf_chk __vsnprintf_chk " ++
        "__memcpy_chk __memmove_chk __memset_chk __strcpy_chk __strncpy_chk " ++
        "__libc_start_main __stack_chk_fail __errno_location abort exit _exit malloc calloc realloc free aligned_alloc posix_memalign memcpy memmove memset memcmp memchr strlen strnlen strcmp strncmp strchr strrchr strcpy strncpy strdup strndup strstr strerror atoi strtol strtoul strtoll strtoull printf fprintf sprintf snprintf vfprintf vsnprintf puts fputs putchar fputc fwrite fread fflush fopen fclose stdin stdout stderr read write close open lseek mmap munmap mprotect sysconf getpid getenv clock_gettime nanosleep qsort bsearch";
    var it = std.mem.tokenizeScalar(u8, names, ' ');
    while (it.next()) |n| if (eq(u8, n, name)) return true;
    return false;
}

// GNU .gnu.version entries with the high bit set are non-default symbol
// versions. Only unversioned/default exports can satisfy our relocations.
fn addExports(l: *Link, obj: Obj) !void {
    var versions: ?[]align(1) const u16 = null;
    for (obj.sections) |s| {
        if (s.sh_type != 0x6fffffff or s.sh_link != obj.symtab) continue;
        versions = try input.table(u16, try input.span(obj.bytes, s.sh_offset, s.sh_size));
        if (versions.?.len != obj.symbols.len) return error.InvalidSymbolVersionTable;
        break;
    }
    for (obj.symbols, 0..) |s, i| {
        if (versions) |v| if (v[i] == 0 or v[i] & 0x8000 != 0) continue;
        if (s.st_shndx == 0 or (s.st_bind() != 1 and s.st_bind() != 2) or (s.st_other & 3 != 0 and s.st_other & 3 != 3)) continue;
        switch (s.st_type()) {
            0, 1, 2, 10 => {},
            else => continue,
        }
        try l.exports.put(l.a, try input.string(obj.strings, s.st_name), {});
    }
}

// A target installation can provide libc beside the Run runtime. Also check
// conventional multiarch/native sysroot locations, without loading or running
// target code in the linker process.
fn loadLibc(io: std.Io, l: *Link, runtime: []const u8) !void {
    const triple: []const u8 = if (l.machine == .X86_64) "x86_64-linux-gnu" else "aarch64-linux-gnu";
    const paths = [_][]const u8{
        try std.fs.path.join(l.a, &.{ std.fs.path.dirname(runtime) orelse ".", "libc.so.6" }),
        try std.fmt.allocPrint(l.a, "/lib/{s}/libc.so.6", .{triple}),
        try std.fmt.allocPrint(l.a, "/usr/{s}/lib/libc.so.6", .{triple}),
        if (l.machine == .X86_64) "/lib64/libc.so.6" else "/lib/libc.so.6",
    };
    for (paths, 0..) |p, i| {
        // The sibling path uses the host path flavor (including Windows).
        if (i != 0 and @import("builtin").os.tag != .linux) break;
        const bytes = std.Io.Dir.cwd().readFileAlloc(io, p, l.a, .limited(input.limit)) catch |err| switch (err) {
            error.FileNotFound => continue,
            else => return err,
        };
        const lib = try Obj.parse(bytes, true);
        if (lib.arch != l.machine) {
            if (i == 0) return error.LibcMachineMismatch;
            continue;
        }
        try addExports(l, lib);
        l.have_libc = true;
        return;
    }
}

pub fn link(io: std.Io, a: A, output: []const u8, runtime: []const u8, inputs: []const []const u8) !void {
    return linkImpl(io, a, output, runtime, inputs, null);
}
pub fn linkArch(io: std.Io, a: A, output: []const u8, runtime: []const u8, inputs: []const []const u8, arch: std.Target.Cpu.Arch) !void {
    return linkImpl(io, a, output, runtime, inputs, arch);
}
fn linkImpl(io: std.Io, allocator: A, output: []const u8, runtime: []const u8, inputs: []const []const u8, arch: ?std.Target.Cpu.Arch) !void {
    if (comptime @import("builtin").cpu.arch.endian() != .little) return error.UnsupportedLinkerHost;
    var arena = std.heap.ArenaAllocator.init(allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cwd = std.Io.Dir.cwd();
    const path = try cwd.realPathFileAlloc(io, runtime, a);
    const rt = try Obj.parse(try cwd.readFileAlloc(io, path, a, .limited(input.limit)), true);
    if (arch) |expected| if (expected != switch (rt.arch) {
        .AARCH64 => std.Target.Cpu.Arch.aarch64,
        .X86_64 => std.Target.Cpu.Arch.x86_64,
        else => unreachable,
    }) return error.ElfMachineMismatch;
    var objects: std.ArrayList(Obj) = .empty;
    for (inputs) |p| {
        const bytes = try cwd.readFileAlloc(io, p, a, .limited(input.limit));
        if (std.mem.startsWith(u8, bytes, "!<arch>\n")) try input.readArchive(a, bytes, &objects) else {
            var o = try Obj.parse(bytes, false);
            o.active = true;
            try objects.append(a, o);
        }
    }
    var l = Link{ .a = a, .machine = rt.arch, .objects = objects.items };
    try addExports(&l, rt);
    try loadLibc(io, &l, path);
    try l.emit(path);
    try @import("link_output.zig").write(io, a, output, l.out.items, true);
}
