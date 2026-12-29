const std = @import("std");
const linker = @import("link_target.zig");
const client = @import("tool_client.zig");
const rasm = @import("rasm.zig");
const Dir = std.Io.Dir;

pub fn main(init: std.process.Init) !void {
    const a = init.arena.allocator();
    const args = try init.minimal.args.toSlice(a);
    if (args.len < 3) return error.MissingCommand;
    client.host_io = init.io;
    client.compiler = args[1];
    client.temporary_directory = init.environ_map.get("TMPDIR") orelse init.environ_map.get("TEMP") orelse "/tmp";
    const cmd = args[2];
    if (std.mem.eql(u8, cmd, "native-object")) {
        if (args.len != 6) return error.InvalidNativeObjectArguments;
        const target = try linker.Target.parse(args[3]);
        const source = try readFile(init.io, a, args[4]);
        const object = @import("native_codegen.zig").object(a, target, source) catch |err| {
            std.log.err("Run codegen ({s} {s}): {s}", .{ @tagName(target.os), @tagName(target.arch), @errorName(err) });
            std.process.exit(1);
        };
        try @import("link_output.zig").write(init.io, a, args[5], object, false);
        return;
    }
    const shared = std.mem.eql(u8, cmd, "link-shared");
    if (shared or std.mem.eql(u8, cmd, "link-objects")) {
        if (args.len < 7) return error.MissingLinkInput;
        const target = try linker.Target.parse(args[3]);
        linker.link(init.io, a, target, shared, args[4], args[5], args[6..]) catch |err| {
            std.log.err("Run linker ({s} {s}): {s}", .{ @tagName(target.os), @tagName(target.arch), @errorName(err) });
            std.process.exit(1);
        };
        return;
    }
    if ((args.len == 5 or args.len == 6) and std.mem.eql(u8, cmd, "rasm")) {
        const source = try readFile(init.io, a, args[3]);
        var parsed = try rasm.parseRasmFile(a, source);
        const arch: rasm.Arch = if (args.len == 5) .fromBuiltin() else switch ((try linker.Target.parse(args[5])).arch) {
            .x86_64 => .x86_64,
            .aarch64 => .arm64,
            else => return error.UnsupportedAssemblyTarget,
        };
        const output = try rasm.generateGasFile(a, &parsed, arch);
        return Dir.cwd().writeFile(init.io, .{ .sub_path = args[4], .data = output });
    }
    return error.UnknownCommand;
}

fn readFile(io: std.Io, allocator: std.mem.Allocator, path: []const u8) ![]const u8 {
    return Dir.cwd().readFileAlloc(io, path, allocator, .limited(10 * 1024 * 1024));
}

test {
    _ = @import("native_module.zig");
    _ = @import("native_object.zig");
    _ = @import("native_cpu32.zig");
    _ = @import("native_cpu64.zig");
    _ = @import("native_wasm.zig");
    _ = @import("rasm.zig");
}
