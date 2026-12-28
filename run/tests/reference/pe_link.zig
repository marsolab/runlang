//! PE32+ console images for the Run native driver. All positions before final
//! layout are section-relative. Imported functions get PC-relative tail thunks.
const std = @import("std");
const coff = @import("pe_link_coff.zig");
const A = std.mem.Allocator;
const Group = coff.Group;
const get = coff.get;
const eq = std.mem.eql;
const Bytes = std.ArrayList(u8);
const base: u64 = 0x140000000;
const page = 4096;
const Loc = struct { group: Group, off: usize };
const OutputSection = struct { buf: Bytes = .empty, rva: usize = 0, name: []const u8, flags: u32 };
const ImportSlot = struct { imp: coff.Import, stub: Loc, iat: Loc = .{ .group = .idata, .off = 0 } };
const Ref = struct { oi: usize, sym: usize };
fn write(comptime T: type, b: []u8, p: usize, v: T) void {
    std.mem.writeInt(T, b[p..][0..@sizeOf(T)], v, .little);
}
fn hex(comptime s: []const u8) [s.len / 2]u8 {
    var res: [s.len / 2]u8 = undefined;
    _ = std.fmt.hexToBytes(&res, s) catch unreachable;
    return res;
}
fn starts(s: []const u8, p: []const u8) bool {
    return std.mem.startsWith(u8, s, p);
}
fn kind(s: coff.Section) !?Group {
    const n = s.name;
    if (s.flags & 0x800 != 0 and !eq(u8, n, ".drectve") or starts(n, ".debug") or eq(u8, n, ".llvm_addrsig")) return null;
    if (eq(u8, n, ".drectve")) {
        var directives = std.mem.tokenizeAny(u8, s.bytes, " \x00\r\n\t");
        // Run's shared runtime supplies the UBSan handlers. Reject every
        // other linker directive to avoid silently changing link semantics.
        while (directives.next()) |d| if (!std.ascii.eqlIgnoreCase(d, "/DEFAULTLIB:libclang_rt.ubsan_standalone.a")) {
            std.log.err("unsupported COFF directive {s}", .{d});
            return error.UnsupportedLinkerDirective;
        };
        return null;
    }
    const root = std.mem.sliceTo(n, '$');
    if (eq(u8, root, ".text")) return .text;
    if (eq(u8, root, ".data") or eq(u8, root, ".bss")) return .data;
    if (eq(u8, root, ".rdata") or starts(n, ".rdata.") or eq(u8, root, ".xdata")) return .rdata;
    if (eq(u8, root, ".pdata")) return .pdata;
    std.log.err("unsupported COFF section {s}", .{n});
    return error.UnsupportedCoffSection;
}
const Link = struct {
    a: A,
    inputs: coff.Inputs,
    machine: u16,
    defs: std.StringHashMapUnmanaged(Ref) = .empty,
    imports: std.StringArrayHashMapUnmanaged(ImportSlot) = .empty,
    relocs: std.ArrayList(u32) = .empty,
    sections: [6]OutputSection = .{ .{ .name = ".text", .flags = 0x60000020 }, .{ .name = ".rdata", .flags = 0x40000040 }, .{ .name = ".data", .flags = 0xc0000040 }, .{ .name = ".pdata", .flags = 0x40000040 }, .{ .name = ".idata", .flags = 0xc0000040 }, .{ .name = ".reloc", .flags = 0x42000040 } },
    dir_size: usize = 0,
    noop: Loc = undefined,
    probe: ?Loc = null,
    fn x64(l: *Link) bool {
        return l.machine == coff.amd64;
    }
    fn reserve(l: *Link, g: Group, n: usize, al: usize) !Loc {
        const buf = &l.sections[@intFromEnum(g)].buf;
        const off = std.mem.alignForward(usize, buf.items.len, al);
        if (n > coff.limit or off > coff.limit - n) return error.ImageTooLarge;
        try buf.appendNTimes(l.a, 0, off + n - buf.items.len);
        return .{ .group = g, .off = off };
    }
    fn bytes(l: *Link, p: Loc) []u8 {
        return l.sections[@intFromEnum(p.group)].buf.items[p.off..];
    }
    fn addr(l: *Link, p: Loc) usize {
        return l.sections[@intFromEnum(p.group)].rva + p.off;
    }
    fn add(l: *Link, g: Group, b: []const u8, al: usize) !Loc {
        const p = try l.reserve(g, b.len, al);
        @memcpy(l.bytes(p)[0..b.len], b);
        return p;
    }
    fn select(l: *Link) !void {
        var candidates: std.StringHashMapUnmanaged(usize) = .empty;
        var pending: std.ArrayList(usize) = .empty;
        for (l.inputs.objects.items, 0..) |obj, i| {
            if (obj.active) try pending.append(l.a, i) else for (obj.syms) |s| {
                if (s.storage == 2 and s.section > 0) {
                    const member = try candidates.getOrPut(l.a, s.name);
                    if (!member.found_existing) member.value_ptr.* = i;
                }
            }
        }
        for (pending.items) |oi| try l.register(oi);
        const entries = [_][]const u8{ "main", "run_main__main", "run_program_main" };
        if (!l.defs.contains(entries[0]) and !l.defs.contains(entries[1]) and !l.defs.contains(entries[2])) {
            for (entries) |name| if (candidates.get(name)) |oi| {
                try l.register(oi);
                try pending.append(l.a, oi);
                break;
            };
        }
        // Rescan unresolved externals after each wave of archive extraction.
        var scan: usize = 0;
        while (scan < pending.items.len) : (scan += 1) {
            const obj = l.inputs.objects.items[pending.items[scan]];
            for (obj.syms) |s| {
                if (s.storage != 2 or s.section != 0 or l.defs.contains(s.name)) continue;
                const oi = candidates.get(s.name) orelse continue;
                const member = &l.inputs.objects.items[oi];
                if (member.active) continue;
                try l.register(oi);
                try pending.append(l.a, oi);
            }
        }
    }
    fn register(l: *Link, oi: usize) !void {
        const obj = &l.inputs.objects.items[oi];
        obj.active = true;
        for (obj.syms, 0..) |s, i| {
            if (s.storage != 2) continue;
            if (s.section == 0 and s.value != 0) return error.UnsupportedCommonSymbol;
            if (s.section <= 0) continue;
            const entry = try l.defs.getOrPut(l.a, s.name);
            if (entry.found_existing) {
                std.log.err("duplicate COFF symbol {s}", .{s.name});
                return error.DuplicateSymbol;
            }
            entry.value_ptr.* = .{ .oi = oi, .sym = i };
        }
    }
    fn sectionLoc(l: *Link, oi: usize, s: coff.Symbol) !Loc {
        const secs = l.inputs.objects.items[oi].sections;
        if (s.section <= 0 or @as(usize, @intCast(s.section)) > secs.len) return error.InvalidSectionIndex;
        const sec = secs[@intCast(s.section - 1)];
        if (sec.import_pointer) |name| {
            if (s.value != 0) return error.InvalidSymbolOffset;
            return l.imports.get(name).?.iat;
        }
        if (s.value > sec.size) return error.InvalidSymbolOffset;
        return .{ .group = sec.group orelse return error.SymbolInDiscardedSection, .off = sec.offset + s.value };
    }
    fn definition(l: *Link, name: []const u8) !Loc {
        const r = l.defs.get(name) orelse return error.UndefinedSymbol;
        return l.sectionLoc(r.oi, l.inputs.objects.items[r.oi].syms[r.sym]);
    }
    fn imported(l: *Link, name: []const u8) ![]const u8 {
        if (l.inputs.imports.contains(name)) return name;
        // MinGW's ANSI fprintf is part of the SDK's static CRT, not a
        // ucrtbase.dll export. Only use the bridge if this SDK provides it.
        if (starts(name, "__ubsan_handle_") or eq(u8, name, "__mingw_fprintf")) {
            const alias = try std.mem.concat(l.a, u8, &.{ "run_link_", name[2..] });
            if (l.inputs.imports.contains(alias)) return alias;
        }
        const dll: []const u8 = for ([_]struct { []const u8, []const u8 }{
            .{ "ucrtbase.dll", "_configure_narrow_argv __p___argc __p___argv exit abort puts putchar getchar fflush fwrite fread malloc calloc realloc free memcpy memmove memset memcmp strlen strcmp strcpy strncpy strcat strchr strncmp qsort atof atoi strtol strtoul __acrt_iob_func __stdio_common_vfprintf __stdio_common_vsprintf" },
            .{ "kernel32.dll", "ExitProcess GetStdHandle WriteFile ReadFile GetLastError SetLastError GetCommandLineA GetCommandLineW GetProcessHeap HeapAlloc HeapFree GetTickCount Sleep GetCurrentProcess GetCurrentProcessId GetCurrentThreadId CloseHandle VirtualAlloc VirtualFree" },
        }) |row| {
            if (inList(row[1], name)) break row[0];
        } else {
            std.log.err("undefined COFF external {s}", .{name});
            return error.UndefinedSymbol;
        };
        try l.inputs.imports.put(l.a, name, .{ .name = name, .machine = l.machine, .dll = dll, .data = false });
        return name;
    }
    fn slot(l: *Link, raw: []const u8) !*ImportSlot {
        const name = try l.imported(raw);
        const item = try l.imports.getOrPut(l.a, name);
        if (!item.found_existing) {
            const imp = l.inputs.imports.get(name).?;
            if (imp.machine != l.machine) return error.TargetMachineMismatch;
            item.value_ptr.* = .{ .imp = imp, .stub = try l.reserve(.text, if (l.x64()) 6 else 12, 4) };
        }
        return item.value_ptr;
    }
    fn symbol(l: *Link, oi: usize, s: coff.Symbol) !Loc {
        if (s.aux) return error.BadRelocationSymbol;
        if (s.section > 0) return l.sectionLoc(oi, s);
        if (s.section != 0 or s.storage != 2 or s.value != 0) return error.UnsupportedSymbol;
        if (l.defs.contains(s.name)) return l.definition(s.name);
        if (eq(u8, s.name, "__chkstk") or (l.x64() and eq(u8, s.name, "___chkstk_ms"))) {
            // Probe from the caller's SP to its requested frame, one page at
            // a time. AMD64 passes bytes in rax; ARM64 passes 16-byte units in x15.
            // The leaf helper only clobbers ABI scratch registers and flags.
            if (l.probe == null) l.probe = try l.add(.text, if (l.x64())
                &hex("4c8d5424084989c34981fb0010000072144981ea0010000041f602004981eb00100000ebe34d29da41f60200c3")
            else
                &hex("f0ed7cd3f10300911f0640f1a3000054310640d13f024039100640d1fbffff17310210cb3f024039c0035fd6"), 4);
            return l.probe.?;
        }
        if (eq(u8, s.name, "__main")) return l.noop;
        const indirect = starts(s.name, "__imp_");
        const entry = try l.slot(if (indirect) s.name[6..] else s.name);
        if (!indirect and entry.imp.data) return error.DataImportRequiresIAT;
        return if (indirect) entry.iat else entry.stub;
    }
    fn layout(l: *Link) !void {
        const Part = struct {
            s: *coff.Section,
            oi: usize,
            fn less(_: void, a: @This(), b: @This()) bool {
                return std.mem.lessThan(u8, a.s.name, b.s.name);
            }
        };
        var parts: std.ArrayList(Part) = .empty;
        for (l.inputs.objects.items, 0..) |obj, oi| {
            if (!obj.active) continue;
            for (obj.sections) |*s| try parts.append(l.a, .{ .s = s, .oi = oi });
        }
        // COFF orders contributions with a $ suffix lexically within the
        // output section; preserve input order within each equal name.
        std.mem.sort(Part, parts.items, {}, Part.less);
        for (parts.items) |part| {
            const s = part.s;
            const obj = l.inputs.objects.items[part.oi];
            // MinGW lowers an extern data load through a link-once reference
            // pointer. For a DLL variable the IAT is that pointer.
            if (starts(s.name, ".rdata$.refptr.")) {
                const name = s.name[".rdata$.refptr.".len..];
                if (!l.defs.contains(name)) if (l.inputs.imports.get(name)) |imp| {
                    if (imp.data) {
                        if (s.size != 8 or try get(u64, s.bytes, 0) != 0 or s.relocs.len != 10 or
                            try get(u32, s.relocs, 0) != 0 or try get(u16, s.relocs, 8) != @as(u16, if (l.x64()) 1 else 14)) return error.InvalidImportPointer;
                        const idx = try get(u32, s.relocs, 4);
                        if (idx >= obj.syms.len or obj.syms[idx].section != 0 or !eq(u8, obj.syms[idx].name, name)) return error.InvalidImportPointer;
                        _ = try l.slot(name);
                        s.import_pointer = name;
                        continue;
                    }
                };
            }
            s.group = try kind(s.*);
            const g = s.group orelse continue;
            const bits = (s.flags >> 20) & 15;
            if (bits > 13) return error.UnsupportedAlignment;
            const al: usize = if (bits == 0) 16 else @as(usize, 1) << @intCast(bits - 1);
            if (g == .pdata and (s.size % @as(usize, if (l.x64()) 12 else 8) != 0 or al > 4)) return error.InvalidExceptionTable;
            const p = try l.reserve(g, s.size, al);
            s.offset = p.off;
            @memcpy(l.bytes(p)[0..s.bytes.len], s.bytes);
        }
        for (l.inputs.objects.items, 0..) |obj, oi| {
            if (!obj.active) continue;
            for (obj.sections) |s| {
                if (s.group == null) continue;
                var it = std.mem.window(u8, s.relocs, 10, 10);
                while (it.next()) |r| {
                    const ix = try get(u32, r, 4);
                    if (ix >= obj.syms.len) return error.BadRelocationSymbol;
                    const sym = obj.syms[ix];
                    if (sym.section == 0 and !l.defs.contains(sym.name)) _ = try l.symbol(oi, sym);
                }
            }
        }
    }
    fn importTables(l: *Link) !void {
        var dlls: std.StringArrayHashMapUnmanaged(void) = .empty;
        for (l.imports.values()) |s| try dlls.put(l.a, s.imp.dll, {});
        l.dir_size = (dlls.count() + 1) * 20;
        _ = try l.reserve(.idata, l.dir_size, 4);
        for (dlls.keys(), 0..) |dll, idx| {
            const pos = idx * 20;
            const name = try l.add(.idata, dll, 1);
            _ = try l.reserve(.idata, 1, 1);
            var count: usize = 0;
            for (l.imports.values()) |s| {
                if (eq(u8, s.imp.dll, dll)) count += 1;
            }
            const lookup = try l.reserve(.idata, (count + 1) * 8, 8);
            const iat = try l.reserve(.idata, (count + 1) * 8, 8);
            const sect = &l.sections[@intFromEnum(Group.idata)];
            write(u32, sect.buf.items, pos, @intCast(l.addr(lookup)));
            write(u32, sect.buf.items, pos + 12, @intCast(l.addr(name)));
            write(u32, sect.buf.items, pos + 16, @intCast(l.addr(iat)));
            var j: usize = 0;
            for (l.imports.values()) |*s| {
                if (!eq(u8, s.imp.dll, dll)) continue;
                const hint = try l.reserve(.idata, 2, 2);
                _ = try l.add(.idata, s.imp.name, 1);
                _ = try l.reserve(.idata, 1, 1);
                s.iat = .{ .group = .idata, .off = iat.off + j * 8 };
                write(u64, l.bytes(lookup), j * 8, l.addr(hint));
                write(u64, l.bytes(iat), j * 8, l.addr(hint));
                j += 1;
                const stub = l.bytes(s.stub);
                if (l.x64()) {
                    @memcpy(stub[0..2], "\xff\x25");
                    try rel32(stub, 2, l.addr(s.stub) + 6, l.addr(s.iat));
                } else {
                    write(u32, stub, 0, try pageIns(0x90000010, l.addr(s.stub), l.addr(s.iat)));
                    write(u32, stub, 4, 0xf9400210 | @as(u32, @intCast((l.addr(s.iat) % page) / 8)) << 10);
                    write(u32, stub, 8, 0xd61f0200);
                }
            }
        }
    }
    fn relocate(l: *Link) !void {
        for (l.inputs.objects.items, 0..) |obj, oi| {
            if (!obj.active) continue;
            for (obj.sections) |s| {
                const g = s.group orelse continue;
                var it = std.mem.window(u8, s.relocs, 10, 10);
                while (it.next()) |r| {
                    const ty = try get(u16, r, 8);
                    if (ty == 0) continue;
                    const off = try get(u32, r, 0);
                    const abs64 = ty == if (l.x64()) @as(u16, 1) else @as(u16, 14);
                    const width: usize = if (abs64) 8 else 4;
                    if (off > s.size or width > s.size - off) return error.RelocationOutsideSection;
                    const pos = Loc{ .group = g, .off = s.offset + off };
                    const p = l.addr(pos);
                    const b = l.bytes(pos);
                    const t = l.addr(try l.symbol(oi, obj.syms[try get(u32, r, 4)]));
                    if (abs64) {
                        write(u64, b, 0, base + t +% try get(u64, b, 0));
                        try l.relocs.append(l.a, @intCast(p));
                    } else if (l.x64()) {
                        switch (ty) {
                            3 => write(u32, b, 0, @as(u32, @intCast(t)) +% try get(u32, b, 0)),
                            4...9 => try rel32(b, 0, p + 4 + ty - 4, t),
                            else => return error.UnsupportedAmd64Relocation,
                        }
                    } else {
                        const ins = try get(u32, b, 0);
                        switch (ty) {
                            2 => write(u32, b, 0, @as(u32, @intCast(t)) +% ins),
                            3 => write(u32, b, 0, try branch(ins, p, t)),
                            4 => write(u32, b, 0, try pageIns(ins, p, t)),
                            6, 7 => {
                                var scale: u5 = 0;
                                if (ty == 7) {
                                    if (ins & 0x3b000000 != 0x39000000) return error.InvalidLoadStoreRelocation;
                                    scale = @intCast(ins >> 30);
                                    if (ins & 0x04800000 == 0x04800000) scale = 4;
                                } else if (ins & 0x7fc00000 != 0x11000000) return error.InvalidPageOffsetAdd;
                                const imm: u32 = (@as(u32, @intCast(t % page)) + (((ins >> 10) & 0xfff) << scale)) % page;
                                if (imm & ((@as(u32, 1) << scale) - 1) != 0) return error.UnalignedTarget;
                                write(u32, b, 0, (ins & ~@as(u32, 0x3ffc00)) | ((imm >> scale) << 10));
                            },
                            17 => try rel32(b, 0, p + 4, t),
                            else => return error.UnsupportedArm64Relocation,
                        }
                    }
                }
            }
        }
    }
    fn finish(l: *Link) ![]u8 {
        try l.select();
        l.noop = try l.add(.text, if (l.x64()) "\xc3" else &hex("c0035fd6"), 4);
        try l.layout();
        const run_entry = !l.defs.contains("main");
        const name = if (!run_entry) "main" else if (l.defs.contains("run_main__main")) "run_main__main" else "run_program_main";
        const user = try l.definition(name);
        const ref = l.defs.get(name).?;
        const obj = l.inputs.objects.items[ref.oi];
        const sym = obj.syms[ref.sym];
        if (user.group != .text or (!l.x64() and user.off % 4 != 0) or sym.value >= obj.sections[@intCast(sym.section - 1)].size) return error.InvalidEntry;
        const startup_names = [_][]const u8{ "_configure_narrow_argv", "__p___argc", "__p___argv", "exit" };
        for (startup_names) |n| _ = try l.slot(n);
        if (run_entry and (try l.slot("run_start_program")).imp.data) return error.InvalidRuntimeEntry;
        // Windows console entry: configure unexpanded argv; main(argc,argv);
        // exit(status). Compiler-generated prologues and their unwind encodings
        // are kept together. pc-relative calls below are fixed after layout.
        const code = if (l.x64()) @as([]const u8, &hex("55564883ec28488d6c2420b901000000e80000000085c07516e8000000008b30e800000000488b1089f1e80000000089c1e800000000cc")) else &hex("f30f1ef8fdfb00a9fd2300912000805200000094e000003500000094130040b900000094010040f9e003132a0000009400000094200020d4");
        const entry = try l.add(.text, code, 4);
        const unwind = try l.add(.rdata, if (l.x64()) &hex("010b04250b03064202600150") else &hex("0e000010e20141d403e4e3e3"), 4);
        const recsize: usize = if (l.x64()) 12 else 8;
        const record = try l.reserve(.pdata, recsize, 4);
        const wrapper = if (run_entry) try l.reserve(.text, 12, 4) else user;
        var rva: usize = page;
        for (&l.sections) |*sec| {
            sec.rva = rva;
            if (eq(u8, sec.name, ".idata")) break;
            rva += std.mem.alignForward(usize, sec.buf.items.len, page);
        }
        try l.importTables();
        const targets = [_]Loc{ (try l.slot(startup_names[0])).stub, (try l.slot(startup_names[1])).stub, (try l.slot(startup_names[2])).stub, wrapper, (try l.slot("exit")).stub };
        const offsets = if (l.x64()) [5]usize{ 17, 26, 33, 43, 50 } else [5]usize{ 16, 24, 32, 44, 48 };
        for (targets, offsets) |target, off| {
            if (l.x64()) try rel32(l.bytes(entry), off, l.addr(entry) + off + 4, l.addr(target)) else write(u32, l.bytes(entry), off, try branch(0x94000000, l.addr(entry) + off, l.addr(target)));
        }
        if (run_entry) {
            const target = l.addr((try l.slot("run_start_program")).stub);
            const b = l.bytes(wrapper);
            if (l.x64()) {
                // lea r8,[rip+callback]; jmp run_start_program
                @memcpy(b[0..3], "\x4c\x8d\x05");
                try rel32(b, 3, l.addr(wrapper) + 7, l.addr(user));
                b[7] = 0xe9;
                try rel32(b, 8, l.addr(wrapper) + 12, target);
            } else {
                write(u32, b, 0, try pageIns(0x90000002, l.addr(wrapper), l.addr(user)));
                write(u32, b, 4, 0x91000042 | @as(u32, @intCast(l.addr(user) % page)) << 10);
                write(u32, b, 8, try branch(0x14000000, l.addr(wrapper) + 8, target));
            }
        }
        write(u32, l.bytes(record), 0, @intCast(l.addr(entry)));
        if (l.x64()) write(u32, l.bytes(record), 4, @intCast(l.addr(entry) + code.len));
        write(u32, l.bytes(record), recsize - 4, @intCast(l.addr(unwind)));
        try l.relocate();
        const pdata = l.sections[@intFromEnum(Group.pdata)].buf.items;
        if (l.x64()) sortPdata(12, pdata) else sortPdata(8, pdata);
        const idata = &l.sections[@intFromEnum(Group.idata)];
        l.sections[@intFromEnum(Group.reloc)].rva = std.mem.alignForward(usize, idata.rva + idata.buf.items.len, page);
        std.mem.sort(u32, l.relocs.items, {}, std.sort.asc(u32));
        var i: usize = 0;
        while (i < l.relocs.items.len) {
            const start = i;
            const block = l.relocs.items[i] & ~@as(u32, 4095);
            while (i < l.relocs.items.len and l.relocs.items[i] - block < page) : (i += 1) {}
            const p = try l.reserve(.reloc, std.mem.alignForward(usize, 8 + (i - start) * 2, 4), 4);
            const b = l.bytes(p);
            write(u32, b, 0, block);
            write(u32, b, 4, @intCast(b.len));
            for (l.relocs.items[start..i], 0..) |v, j| write(u16, b, 8 + j * 2, 0xa000 | @as(u16, @intCast(v - block)));
        }
        return l.emit(entry);
    }
    fn emit(l: *Link, entry: Loc) ![]u8 {
        var count: u16 = 0;
        var size: usize = 0;
        var end: usize = 0;
        for (l.sections) |s| {
            if (s.buf.items.len > 0) {
                count += 1;
                size += std.mem.alignForward(usize, s.buf.items.len, 512);
                end = s.rva + s.buf.items.len;
            }
        }
        const headers = std.mem.alignForward(usize, 0x80 + 24 + 240 + @as(usize, count) * 40, 512);
        if (end > coff.limit) return error.ImageTooLarge;
        const out = try l.a.alloc(u8, headers + size);
        @memset(out, 0);
        @memcpy(out[0..2], "MZ");
        write(u32, out, 60, 0x80);
        @memcpy(out[128..132], "PE\x00\x00");
        write(u16, out, 132, l.machine);
        write(u16, out, 134, count);
        write(u16, out, 148, 240);
        write(u16, out, 150, if (l.relocs.items.len == 0) 0x23 else 0x22);
        const opt = out[152..];
        write(u16, opt, 0, 0x20b);
        const text_size = std.mem.alignForward(usize, l.sections[0].buf.items.len, 512);
        write(u32, opt, 4, @intCast(text_size));
        write(u32, opt, 8, @intCast(size - text_size));
        write(u32, opt, 16, @intCast(l.addr(entry)));
        write(u32, opt, 20, page);
        write(u64, opt, 24, base);
        write(u32, opt, 32, page);
        write(u32, opt, 36, 512);
        write(u16, opt, 40, 6);
        write(u16, opt, 48, 6);
        write(u32, opt, 56, @intCast(std.mem.alignForward(usize, end, page)));
        write(u32, opt, 60, @intCast(headers));
        write(u16, opt, 68, 3);
        write(u16, opt, 70, if (l.relocs.items.len == 0) 0x100 else 0x160);
        write(u64, opt, 72, 0x100000);
        write(u64, opt, 80, page);
        write(u64, opt, 88, 0x100000);
        write(u64, opt, 96, page);
        write(u32, opt, 108, 16);
        for ([_]usize{ 1, 3, 5 }, [_]Group{ .idata, .pdata, .reloc }) |idx, g| {
            const s = l.sections[@intFromEnum(g)];
            if (s.buf.items.len == 0) continue;
            write(u32, opt, 112 + idx * 8, @intCast(s.rva));
            write(u32, opt, 116 + idx * 8, @intCast(if (idx == 1) l.dir_size else s.buf.items.len));
        }
        var pos = headers;
        var hdr: usize = 152 + 240;
        for (l.sections) |s| {
            if (s.buf.items.len == 0) continue;
            @memcpy(out[hdr..][0..s.name.len], s.name);
            const raw = std.mem.alignForward(usize, s.buf.items.len, 512);
            write(u32, out, hdr + 8, @intCast(s.buf.items.len));
            write(u32, out, hdr + 12, @intCast(s.rva));
            write(u32, out, hdr + 16, @intCast(raw));
            write(u32, out, hdr + 20, @intCast(pos));
            write(u32, out, hdr + 36, s.flags);
            @memcpy(out[pos..][0..s.buf.items.len], s.buf.items);
            pos += raw;
            hdr += 40;
        }
        return out;
    }
};
fn inList(list: []const u8, name: []const u8) bool {
    var it = std.mem.tokenizeScalar(u8, list, ' ');
    while (it.next()) |n| if (eq(u8, n, name)) return true;
    return false;
}
fn sortPdata(comptime n: usize, b: []u8) void {
    const records: [][n]u8 = @ptrCast(b);
    std.mem.sort([n]u8, records, {}, struct {
        fn less(_: void, x: [n]u8, y: [n]u8) bool {
            return std.mem.readInt(u32, x[0..4], .little) < std.mem.readInt(u32, y[0..4], .little);
        }
    }.less);
}
fn rel32(b: []u8, off: usize, next: usize, target: usize) !void {
    const d = @as(i64, @intCast(target)) - @as(i64, @intCast(next)) + try get(i32, b, off);
    write(i32, b, off, std.math.cast(i32, d) orelse return error.RelocationOverflow);
}
fn branch(ins: u32, p: usize, t: usize) !u32 {
    if (ins & 0x7c000000 != 0x14000000) return error.InvalidBranchInstruction;
    const add: i26 = @bitCast(@as(u26, @truncate(ins)));
    const d = @as(i64, @intCast(t)) - @as(i64, @intCast(p)) + @as(i64, add) * 4;
    if (@mod(d, 4) != 0) return error.UnalignedTarget;
    const value = std.math.cast(i26, @divExact(d, 4)) orelse return error.BranchOutOfRange;
    return (ins & 0xfc000000) | @as(u26, @bitCast(value));
}
fn pageIns(ins: u32, p: usize, t: usize) !u32 {
    if (ins & 0x9f000000 != 0x90000000) return error.InvalidAdrp;
    const imm: u21 = @truncate(((ins >> 5) & 0x7ffff) << 2 | ((ins >> 29) & 3));
    const add: i21 = @bitCast(imm);
    const d = @divFloor(@as(i64, @intCast(t)) + add, page) - @as(i64, @intCast(p / page));
    const v: u32 = @as(u21, @bitCast(std.math.cast(i21, d) orelse return error.RelocationOverflow));
    return (ins & 0x9f00001f) | (v & 3) << 29 | (v >> 2) << 5;
}
pub fn link(io: std.Io, a: A, output: []const u8, runtime: []const u8, inputs: []const []const u8) !void {
    return linkImpl(io, a, output, runtime, inputs, null);
}
pub fn linkArch(io: std.Io, a: A, output: []const u8, runtime: []const u8, inputs: []const []const u8, arch: std.Target.Cpu.Arch) !void {
    return linkImpl(io, a, output, runtime, inputs, switch (arch) {
        .x86_64 => coff.amd64,
        .aarch64 => coff.arm64,
        else => return error.UnsupportedCoffMachine,
    });
}
fn linkImpl(io: std.Io, allocator: A, output: []const u8, runtime: []const u8, inputs: []const []const u8, mach: ?u16) !void {
    var arena = std.heap.ArenaAllocator.init(allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cwd = std.Io.Dir.cwd();
    var files = coff.Inputs{};
    for (inputs) |path| try files.add(a, try cwd.readFileAlloc(io, path, a, .limited(coff.limit)));
    if (files.objects.items.len == 0) return error.MissingObject;
    const machine = files.objects.items[0].machine;
    if (mach != null and mach.? != machine) return error.TargetMachineMismatch;
    if (runtime.len != 0) try coff.exports(a, &files, try cwd.readFileAlloc(io, runtime, a, .limited(coff.limit)), runtime, machine);
    for (files.objects.items) |obj| if (obj.machine != machine) return error.TargetMachineMismatch;
    var imports = files.imports.valueIterator();
    while (imports.next()) |imp| if (imp.machine != machine) return error.TargetMachineMismatch;
    try @import("pe_link_crt.zig").append(a, &files, machine);
    var state = Link{ .a = a, .inputs = files, .machine = machine };
    const b = try state.finish();
    try @import("link_output.zig").write(io, a, output, b, true);
}
