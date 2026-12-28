//! Two small MinGW legacy stdio definitions. UCRT supplies the common
//! formatter but not the public variadic entry points. Passing a UCRT FILE*
//! to msvcrt's fprintf would cross two different FILE layouts.
//!
//! These COFF contributions are encoded from the following C with zig cc
//! -target {x86_64,aarch64}-windows-gnu -Oz -fomit-frame-pointer -fno-builtin.
//! Only the text, unwind info, and live relocations are needed. Place them
//! after user archives so an explicit provider wins.
//!
//! int fprintf(FILE *f, const char *fmt, ...) {
//!     va_list v; va_start(v, fmt);
//!     int n = __stdio_common_vfprintf(0, f, fmt, NULL, v);
//!     va_end(v); return n;
//! }
//! int printf(const char *fmt, ...) {
//!     va_list v; va_start(v, fmt);
//!     int n = __stdio_common_vfprintf(0, __acrt_iob_func(1), fmt, NULL, v);
//!     va_end(v); return n;
//! }
const std = @import("std");
const coff = @import("pe_link_coff.zig");
const A = std.mem.Allocator;

fn hex(comptime s: []const u8) [s.len / 2]u8 {
    var bytes: [s.len / 2]u8 = undefined;
    _ = std.fmt.hexToBytes(&bytes, s) catch unreachable;
    return bytes;
}

fn rel(offset: u32, symbol: u32, kind: u16) [10]u8 {
    var b: [10]u8 = undefined;
    std.mem.writeInt(u32, b[0..4], offset, .little);
    std.mem.writeInt(u32, b[4..8], symbol, .little);
    std.mem.writeInt(u16, b[8..10], kind, .little);
    return b;
}

fn add(a: A, f: *coff.Inputs, machine: u16, name: []const u8, text: []const u8, unwind: []const u8, calls: []const u8) !void {
    if (f.imports.contains(name)) return;
    const x64 = machine == coff.amd64;
    const entry = try a.alloc(u8, if (x64) 12 else 8);
    @memset(entry, 0);
    if (x64) std.mem.writeInt(u32, entry[4..8], @intCast(text.len), .little);
    const sections = try a.dupe(coff.Section, &.{
        .{ .name = ".text", .bytes = text, .size = text.len, .flags = 0x60300020, .relocs = calls },
        .{ .name = ".xdata", .bytes = unwind, .size = unwind.len, .flags = 0x40300040, .relocs = "" },
        .{ .name = ".pdata", .bytes = entry, .size = entry.len, .flags = 0x40300040, .relocs = if (x64)
            &(rel(0, 0, 3) ++ rel(4, 0, 3) ++ rel(8, 1, 3))
        else
            &(rel(0, 0, 2) ++ rel(4, 1, 2)) },
    });
    for (sections) |*sec| {
        sec.bytes = try a.dupe(u8, sec.bytes);
        sec.relocs = try a.dupe(u8, sec.relocs);
    }
    const symbols = try a.dupe(coff.Symbol, &.{
        .{ .name = name, .section = 1, .storage = 2, .aux = false },
        .{ .name = ".xdata", .section = 2, .storage = 3, .aux = false },
        .{ .name = "__stdio_common_vfprintf", .storage = 2, .aux = false },
        .{ .name = "__acrt_iob_func", .storage = 2, .aux = false },
    });
    try f.objects.append(a, .{ .active = false, .machine = machine, .syms = symbols, .sections = sections });
}
pub fn append(a: A, f: *coff.Inputs, machine: u16) !void {
    if (machine == coff.amd64) {
        try add(a, f, machine, "fprintf", &hex("4883ec384889d04889ca488d4c24504c89014c89490848894c243048894c242031c94989c04531c9e800000000904883c438c3"), &hex("0104010004620000"), &rel(0x29, 2, 4));
        try add(a, f, machine, "printf", &hex("564883ec304889ce488d4424484889104c8940084c8948104889442428b901000000e800000000488b4c242848894c242031c94889c24989f04531c9e800000000904883c4305ec3"), &hex("0105020005520160"), &(rel(0x23, 3, 4) ++ rel(0x3d, 2, 4)));
    } else {
        try add(a, f, machine, "fprintf", &hex("fe0f1cf8e80301aae10300aae20f01a9e41702a9e9430091e4430091e0031faae20308aae3031faae61f03a9e90700f900000094fe0744f8c0035fd6"), &hex("0f002008d567e4e3"), &rel(0x30, 2, 3));
        try add(a, f, machine, "printf", &hex("f30f1bf8fe0700f9ff4300d1f30300aae8a3009120008052e18b02a9e39303a9e59b04a9e72f00f9e80700f900000094e40740f9e10300aae0031faae20313aae3031faa00000094ff430091fe0740f9f30745f8c0035fd6"), &hex("1600201001d2c1d409e4e3e3"), &(rel(0x2c, 3, 3) ++ rel(0x44, 2, 3)));
    }
}
