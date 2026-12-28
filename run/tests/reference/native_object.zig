//! Emit relocatable machine code. The caller owns the returned byte slice.
const std = @import("std");
const Target = @import("link_target.zig").Target;
const Code = @import("native_ir.zig").Code;
const common = @import("native_obj_layout.zig");

const Format = enum { macho, coff, elf32, elf64 };

fn format(t: Target) !Format {
    const wide = t.arch == .x86_64 or t.arch == .aarch64;
    switch (t.os) {
        .macos => if (wide and t.abi == .none) return .macho,
        .ios => if ((t.abi == .simulator and wide) or (t.abi == .none and t.arch == .aarch64)) return .macho,
        .windows => if (wide and (t.abi == .none or t.abi == .gnu or t.abi == .msvc)) return .coff,
        .linux => switch (t.abi) {
            .none, .gnu, .musl, .android => {
                if (wide) return .elf64;
                if (t.arch == .x86 or t.arch == .arm) return .elf32;
            },
            .androideabi, .eabi, .gnueabi, .musleabi, .eabihf, .gnueabihf, .musleabihf => if (t.arch == .arm) return .elf32,
            else => {},
        },
        else => {},
    }
    return error.UnsupportedObjectTarget;
}

pub fn write(a: std.mem.Allocator, target: Target, functions: []const Code) ![]const u8 {
    const fmt = try format(target);
    var scratch = std.heap.ArenaAllocator.init(a);
    defer scratch.deinit();
    const plan = try common.Layout.init(scratch.allocator(), target.arch, functions);
    var out: common.Buffer = .{ .a = a };
    defer out.data.deinit(a);
    switch (fmt) {
        .elf32 => try @import("native_obj_elf.zig").emit(false, &out, target, plan),
        .elf64 => try @import("native_obj_elf.zig").emit(true, &out, target, plan),
        .macho => try @import("native_obj_macho.zig").emit(&out, target, plan),
        .coff => try @import("native_obj_coff.zig").emit(&out, target, plan),
    }
    return out.data.toOwnedSlice(a);
}

test {
    _ = @import("native_obj_test.zig");
}
