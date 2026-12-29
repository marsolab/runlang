const std = @import("std");
const testing = std.testing;
const write = @import("native_object.zig").write;
const Code = @import("native_ir.zig").Code;
const Reloc = @import("native_ir.zig").Reloc;
const Target = @import("link_target.zig").Target;

// Put the public definition first in .text, the local first in the symbol
// table. This catches accidental reuse of function indices as symbol indices.
fn fixture(a: std.mem.Allocator, t: Target) ![]const u8 {
    const intel = t.arch == .x86 or t.arch == .x86_64;
    const call = if (intel) "\xe8\x00\x00\x00\x00" else if (t.arch == .arm) "\x00\x00\x00\xeb" else "\x00\x00\x00\x94";
    const jump = if (intel) "\xe9\x00\x00\x00\x00" else if (t.arch == .arm) "\x00\x00\x00\xea" else "\x00\x00\x00\x14";
    const offset: u32 = @intFromBool(intel);
    return write(a, t, &.{
        .{ .name = "main", .public = true, .bytes = call, .relocs = &.{.{ .offset = offset, .symbol = "private_helper" }} },
        .{ .name = "private_helper", .public = false, .bytes = jump, .relocs = &.{.{ .offset = offset, .symbol = "external_target" }} },
    });
}

test "read-only string descriptors are aligned and shared within a module" {
    const address = @import("native_address.zig");
    const layout = @import("native_obj_layout.zig");
    for ([_][]const u8{ "aarch64-macos", "x86_64-macos", "aarch64-linux-gnu", "x86_64-linux-gnu", "aarch64-windows-gnu", "x86_64-windows-gnu" }) |name| {
        const t = try Target.parse(name);
        const one = Reloc{ .kind = .literal, .offset = 0, .symbol = "one\x00two" };
        const two = Reloc{ .kind = .literal, .offset = 0, .symbol = "one" };
        const ins = address.literal(t.arch);
        const funcs = [_]Code{
            .{ .bytes = ins, .name = "a", .public = true, .relocs = &.{one} },
            .{ .bytes = ins, .name = "b", .public = false, .relocs = &.{two} },
            .{ .bytes = ins, .name = "c", .public = false, .relocs = &.{one} },
        };
        var arena = std.heap.ArenaAllocator.init(testing.allocator);
        defer arena.deinit();
        const plan = try layout.Layout.init(arena.allocator(), t.arch, &funcs);
        try testing.expectEqual(4, plan.locals);
        try testing.expectEqual(24, plan.symbols[1].offset);
        try testing.expectEqual(0, std.mem.readInt(u64, plan.literals[0..8], .little));
        try testing.expectEqual(7, std.mem.readInt(u64, plan.literals[8..16], .little));
        try testing.expectEqualStrings(one.symbol, plan.literals[16..23]);
        try testing.expectEqual(3, std.mem.readInt(u64, plan.literals[32..40], .little));
        try testing.expectEqualStrings(two.symbol, plan.literals[40..]);
        try testing.expectEqual(@as(usize, if (t.arch == .aarch64) 6 else 3), plan.relocs.len);
        const bytes = try write(testing.allocator, t, &funcs);
        defer testing.allocator.free(bytes);
        try testing.expectEqual(1, std.mem.count(u8, bytes, plan.literals));
    }
}

test "literal tables share descriptors and use backward offsets from one base" {
    const address = @import("native_address.zig");
    const layout = @import("native_obj_layout.zig");
    const entry = "\x03\x00\x00\x00one";
    const table = Reloc{ .kind = .literal_table, .offset = 0, .symbol = entry ++ "\x02\x00\x00\x00a\x00" ++ entry };
    const plain = Reloc{ .kind = .literal, .offset = 0, .symbol = "a\x00" };
    for ([_][]const u8{ "aarch64-macos", "x86_64-macos", "aarch64-linux-gnu", "x86_64-linux-gnu", "aarch64-windows-gnu", "x86_64-windows-gnu" }) |triple| {
        const t = try Target.parse(triple);
        const ins = address.literal(t.arch);
        const funcs = [_]Code{
            .{ .bytes = ins, .name = "a", .public = true, .relocs = &.{plain} },
            .{ .bytes = ins, .name = "b", .public = true, .relocs = &.{table} },
            .{ .bytes = ins, .name = "c", .public = true, .relocs = &.{table} },
        };
        var arena = std.heap.ArenaAllocator.init(testing.allocator);
        defer arena.deinit();
        const plan = try layout.Layout.init(arena.allocator(), t.arch, &funcs);
        try testing.expectEqual(3, plan.locals);
        try testing.expectEqualStrings("a\x00", plan.literals[16..18]);
        try testing.expectEqualStrings("one", plan.literals[40..43]);
        try testing.expectEqual(44, plan.symbols[2].offset);
        try testing.expectEqual(12, plan.symbols[2].size);
        for ([_]u32{ 20, 44, 20 }, 0..) |value, i|
            try testing.expectEqual(value, std.mem.readInt(u32, plan.literals[44 + i * 4 ..][0..4], .little));
        const bytes = try write(testing.allocator, t, &funcs);
        defer testing.allocator.free(bytes);
        try testing.expectEqual(1, std.mem.count(u8, bytes, plan.literals));
        for ([_][]const u8{ "", "\x00\x00\x00\x00", "\x01\x00", entry ++ "\x04\x00\x00\x00two" }) |invalid| {
            const bad = Reloc{ .kind = .literal_table, .offset = 0, .symbol = invalid };
            try testing.expectError(error.InvalidStringLiteral, write(testing.allocator, t, &.{
                .{ .bytes = ins, .name = "d", .public = true, .relocs = &.{bad} },
            }));
        }
    }
}

test "ELF symbol binding, A32 mapping and REL/RELA branch addends" {
    if (@import("builtin").cpu.arch.endian() != .little) return error.SkipZigTest;
    const input = @import("android_link_input.zig");
    for ([_][]const u8{ "x86-linux-android", "arm-linux-androideabi", "x86_64-linux-gnu", "aarch64-linux-android" }) |triple| {
        const t = try Target.parse(triple);
        const arm = t.arch == .arm or t.arch == .aarch64;
        const bytes = try fixture(testing.allocator, t);
        defer testing.allocator.free(bytes);
        inline for (.{ false, true }) |wide| {
            if ((t.arch == .aarch64 or t.arch == .x86_64) == wide) {
                const F = input.Format(wide);
                const obj = try F.Object.parse(bytes, false);
                const first: usize = if (arm) 2 else 1;
                if (arm) try testing.expectEqualStrings(if (wide) "$x" else "$a", try input.string(obj.strings, obj.symbols[1].st_name));
                try testing.expectEqual(first + 1, obj.sections[obj.symtab].sh_info);
                for (obj.symbols[first..], [_][]const u8{ "private_helper", "main", "external_target" }, 0..) |sym, name, i| {
                    try testing.expectEqualStrings(name, try input.string(obj.strings, sym.st_name));
                    try testing.expectEqual(@intFromBool(i != 0), sym.st_bind());
                    try testing.expectEqual(@intFromBool(i != 2), sym.st_shndx);
                    try testing.expectEqual(2, sym.st_type());
                    try testing.expectEqual(if (i == 0) @as(u8, if (arm) 4 else 5) else 0, sym.st_value);
                }
                const table = obj.sections[2];
                const rels = try input.table(F.Rel, try input.span(bytes, table.sh_offset, table.sh_size));
                const text = try input.span(bytes, obj.sections[1].sh_offset, obj.sections[1].sh_size);
                try testing.expectEqual(2, rels.len);
                for (rels, 0..) |r, i| {
                    try testing.expectEqual(first + i * 2, r.r_sym());
                    const types: [2]u32 = switch (t.arch) {
                        .arm => .{ 28, 29 },
                        .aarch64 => .{ 283, 282 },
                        .x86, .x86_64 => .{ 2, 4 },
                        else => unreachable,
                    };
                    const kind = types[i];
                    try testing.expectEqual(kind, r.r_type());
                    const addend: i64 = if (arm and wide) 0 else if (arm) -8 else -4;
                    if (wide) {
                        try testing.expectEqual(addend, r.r_addend);
                    } else {
                        try testing.expectEqual(addend, try @import("android_link_reloc.zig").addend32(obj.arch, kind, text[r.r_offset..]));
                    }
                }
            }
        }
    }
}

test "COFF reader resolves long symbol names, local calls and external branches" {
    const coff = @import("pe_link_coff.zig");
    for ([_][]const u8{ "aarch64-windows-msvc", "x86_64-windows-gnu" }) |triple| {
        var arena = std.heap.ArenaAllocator.init(testing.allocator);
        defer arena.deinit();
        const t = try Target.parse(triple);
        const bytes = try fixture(arena.allocator(), t);
        const obj = try coff.object(arena.allocator(), bytes, true);
        try testing.expectEqualStrings("main", obj.syms[1].name);
        try testing.expectEqual(@as(u8, 2), obj.syms[1].storage);
        const rels = obj.sections[0].relocs;
        for ([_][]const u8{ "private_helper", "external_target" }, 0..) |name, i| {
            const symbol = obj.syms[try coff.get(u32, rels, 10 * i + 4)];
            try testing.expectEqualStrings(name, symbol.name);
            try testing.expectEqual(if (i == 0) @as(u8, 3) else 2, symbol.storage);
            try testing.expectEqual(@intFromBool(i == 0), symbol.section);
            try testing.expectEqual(if (t.arch == .aarch64) @as(u16, 3) else 4, try coff.get(u16, rels, 10 * i + 8));
        }
    }
}

test "Mach-O platform commands distinguish macOS, device and simulator" {
    const m = std.macho;
    for ([_][]const u8{ "x86_64-macos", "aarch64-macos", "aarch64-ios", "aarch64-ios-simulator", "x86_64-ios-simulator" }) |triple| {
        const t = try Target.parse(triple);
        const bytes = try fixture(testing.allocator, t);
        defer testing.allocator.free(bytes);
        var r = std.Io.Reader.fixed(bytes);
        const hdr = try r.takeStruct(m.mach_header_64, .little);
        try testing.expectEqual(m.MH_OBJECT, hdr.filetype);
        var cmds: m.LoadCommandIterator = .{ .r = r, .ncmds = hdr.ncmds, .next_index = 0 };
        var platform: ?m.PLATFORM = null;
        var bindings: ?m.dysymtab_command = null;
        while (try cmds.next()) |cmd| switch (cmd.hdr.cmd) {
            .BUILD_VERSION => platform = cmd.cast(m.build_version_command).?.platform,
            .DYSYMTAB => bindings = cmd.cast(m.dysymtab_command),
            else => {},
        };
        try testing.expectEqual(if (t.os == .macos) m.PLATFORM.MACOS else if (t.abi == .simulator) m.PLATFORM.IOSSIMULATOR else m.PLATFORM.IOS, platform.?);
        try testing.expectEqual(1, bindings.?.nlocalsym);
        try testing.expectEqual(1, bindings.?.nextdefsym);
        try testing.expectEqual(1, bindings.?.nundefsym);
    }
}

test "reject invalid names, out-of-bounds or overlapping relocations and nonzero immediates" {
    const t = try Target.parse("x86_64-linux-gnu");
    const a = testing.allocator;
    const reloc: Reloc = .{ .symbol = "f", .offset = 1 };
    var f: Code = .{ .public = false, .name = "f", .bytes = "\xe8\x00\x00\x00\x00", .relocs = &.{reloc} };
    try testing.expectError(error.DuplicateSymbol, write(a, t, &.{ f, f }));
    f.relocs = &.{ reloc, reloc };
    try testing.expectError(error.OverlappingRelocations, write(a, t, &.{f}));
    f.relocs = &.{.{ .symbol = "", .offset = 1 }};
    try testing.expectError(error.InvalidSymbolName, write(a, t, &.{f}));
    f.relocs = &.{.{ .symbol = "f", .offset = 2 }};
    try testing.expectError(error.InvalidRelocationOffset, write(a, t, &.{f}));
    f.relocs = &.{reloc};
    f.bytes = "\xe8\x01\x00\x00\x00";
    try testing.expectError(error.InvalidBranchEncoding, write(a, t, &.{f}));
    f.name = "a\x00b";
    try testing.expectError(error.InvalidSymbolName, write(a, t, &.{f}));
    f.name = "f";
    const arm = try Target.parse("arm-linux-androideabi");
    try testing.expectError(error.InvalidFunctionSize, write(a, arm, &.{f}));
    f.bytes = "\x00\x00\x00\xeb" ** 2;
    try testing.expectError(error.InvalidRelocationOffset, write(a, arm, &.{f}));
    f.relocs = &.{.{ .offset = 0, .symbol = "f" }};
    f.bytes = "\x00\x00\x00\xfa"; // BLX is not a zero-immediate A32 BL.
    try testing.expectError(error.InvalidBranchEncoding, write(a, arm, &.{f}));
    for ([_][]const u8{ "x86_64-linux-gnux32", "x86_64-ios", "thumb-linux-androideabi", "wasm32-wasi" }) |triple| {
        try testing.expectError(error.UnsupportedObjectTarget, write(a, try Target.parse(triple), &.{}));
    }
}

fn allocationProbe(a: std.mem.Allocator, target: Target) !void {
    const bytes = try fixture(a, target);
    a.free(bytes);
}

test "allocation failures release both output and scratch storage" {
    for ([_][]const u8{ "aarch64-macos", "aarch64-windows-gnu", "x86_64-linux-gnu", "arm-linux-androideabi" }) |triple| {
        try testing.checkAllAllocationFailures(testing.allocator, allocationProbe, .{try Target.parse(triple)});
    }
}

test "COFF relocation count overflow is diagnosed" {
    const a = testing.allocator;
    const count = 1 << 16;
    const sites = try a.alloc(Reloc, count);
    defer a.free(sites);
    const code = try a.alloc(u8, count * 4);
    defer a.free(code);
    for (sites, 0..) |*r, i| {
        const offset = i * 4;
        r.* = .{ .offset = @intCast(offset), .symbol = "external" };
        std.mem.writeInt(u32, code[offset..][0..4], 0x94000000, .little);
    }
    const t = try Target.parse("aarch64-windows-msvc");
    try testing.expectError(error.TooManyCoffRelocations, write(a, t, &.{.{ .name = "f", .public = true, .bytes = code, .relocs = sites }}));
}

test "local address patches validate the whole instruction sequence before object publication" {
    const a = testing.allocator;
    const address = @import("native_address.zig");
    for ([_][]const u8{ "x86_64-macos", "aarch64-windows-gnu", "arm-linux-androideabi", "x86-linux-android" }) |triple| {
        const target = try Target.parse(triple);
        const site: Reloc = .{ .kind = .address, .offset = 0, .symbol = "helper" };
        var f: Code = .{ .name = "helper", .public = false, .bytes = address.template(target.arch), .relocs = &.{site} };
        const obj = try write(a, target, &.{f});
        a.free(obj);
        f.relocs = &.{ site, site };
        try testing.expectError(error.OverlappingRelocations, write(a, target, &.{f}));
        f.relocs = &.{.{ .kind = .address, .offset = 0, .symbol = "external" }};
        try testing.expectError(error.UndefinedFunctionAddress, write(a, target, &.{f}));
        f.relocs = &.{.{ .kind = .address, .offset = @intCast(f.bytes.len), .symbol = "helper" }};
        try testing.expectError(error.InvalidRelocationOffset, write(a, target, &.{f}));
        f.relocs = &.{site};
        f.bytes = "\x00" ** 16;
        try testing.expectError(error.InvalidAddressEncoding, write(a, target, &.{f}));
    }
}

test "ARM objects advertise VFP instructions without changing the word calling convention" {
    if (@import("builtin").cpu.arch.endian() != .little) return error.SkipZigTest;
    const input = @import("android_link_input.zig");
    const target = try Target.parse("arm-linux-androideabi");
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    for ([_][]const u8{ "add", "fadd", "sdiv" }, 0..) |op, i| {
        const source = try std.fmt.allocPrint(a, "run-native 1\nfn f 1 2 1 2\n{s} 0 0 1\nret 1 0\nend\n", .{op});
        const bytes = try @import("native_codegen.zig").object(a, target, source);
        const obj = try input.Format(false).Object.parse(bytes, false);
        const section = obj.sections[obj.sections.len - 1];
        try testing.expectEqual(0x70000003, section.sh_type);
        const attrs = try input.span(bytes, section.sh_offset, section.sh_size);
        try testing.expectEqual(i != 0, std.mem.indexOf(u8, attrs, "\x0a\x04") != null);
        try testing.expect(std.mem.endsWith(u8, attrs, "\x1c\x00"));
    }
}
