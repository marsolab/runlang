//! Target selection for the installed object linker and assembly translator.
const std = @import("std");
const builtin = @import("builtin");

pub const Target = struct {
    arch: std.Target.Cpu.Arch,
    os: std.Target.Os.Tag,
    abi: std.Target.Abi,

    pub fn parse(triple: []const u8) !Target {
        if (std.mem.eql(u8, triple, "native")) return .{ .arch = builtin.cpu.arch, .os = builtin.os.tag, .abi = builtin.abi };
        const query = try std.Target.Query.parse(.{ .arch_os_abi = triple });
        return .{ .arch = query.cpu_arch orelse return error.MissingArchitecture, .os = query.os_tag orelse return error.MissingOperatingSystem, .abi = query.abi orelse .none };
    }
};

pub fn link(io: std.Io, a: std.mem.Allocator, target: Target, shared: bool, output: []const u8, runtime: []const u8, inputs: []const []const u8) !void {
    if (target.os == .ios) {
        return @import("macho_link.zig").linkApple(io, a, output, runtime, inputs, target.arch, if (target.abi == .simulator) .IOSSIMULATOR else .IOS, shared);
    }
    if (target.os == .linux and target.abi.isAndroid()) {
        if (!shared) return error.AndroidRequiresSharedLibrary;
        return @import("android_link.zig").linkArch(io, a, output, runtime, inputs, target.arch);
    }
    if (shared) return error.UnsupportedSharedLibraryTarget;
    switch (target.os) {
        .wasi, .freestanding => if (target.arch == .wasm32) return @import("wasm_link.zig").linkModule(io, a, output, runtime, inputs, target.os == .freestanding),
        .linux => return @import("elf_link.zig").linkArch(io, a, output, runtime, inputs, target.arch),
        .windows => return @import("pe_link.zig").linkArch(io, a, output, runtime, inputs, target.arch),
        .macos => return @import("macho_link.zig").linkArch(io, a, output, runtime, inputs, target.arch),
        else => {},
    }
    return error.UnsupportedLinkTarget;
}
