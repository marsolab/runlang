const std = @import("std");
const ir = @import("native_ir.zig");
const Target = @import("link_target.zig").Target;

pub fn object(a: std.mem.Allocator, target: Target, source: []const u8) ![]const u8 {
    const functions = try @import("native_module.zig").parseForTarget(a, source, @import("native_leaf.zig").Machine.select(target));
    if (target.arch == .wasm32) return @import("native_wasm.zig").write(a, functions);
    const code = try a.alloc(ir.Code, functions.len);
    for (functions, code) |f, *result| {
        result.* = switch (target.arch) {
            .aarch64, .x86_64 => try @import("native_cpu64.zig").encode(a, target, f),
            .arm, .x86 => try @import("native_cpu32.zig").encode(a, target, f),
            else => return error.UnsupportedArchitecture,
        };
    }
    return @import("native_object.zig").write(a, target, code);
}
