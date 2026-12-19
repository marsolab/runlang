const std = @import("std");
const linker = @import("link_target.zig");
const formatter = @import("formatter.zig");
const client = @import("tool_client.zig");
const rasm = @import("rasm.zig");
const File = std.Io.File;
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
    if (std.mem.eql(u8, cmd, "fmt")) return cmdFmt(init.io, init.gpa, args[3..]);
    if (std.mem.eql(u8, cmd, "lsp")) return @import("lsp.zig").serve(init.gpa);
    if (std.mem.eql(u8, cmd, "dap") or std.mem.eql(u8, cmd, "debug")) return @import("dap.zig").serve(init.gpa);
    return error.UnknownCommand;
}

fn readFile(io: std.Io, allocator: std.mem.Allocator, path: []const u8) ![]const u8 {
    return Dir.cwd().readFileAlloc(io, path, allocator, .limited(10 * 1024 * 1024));
}

fn cmdFmt(io: std.Io, allocator: std.mem.Allocator, remaining_args: []const []const u8) !void {
    var check_mode = false;
    var paths: std.ArrayList([]const u8) = .empty;
    defer paths.deinit(allocator);

    for (remaining_args) |arg| {
        if (std.mem.eql(u8, arg, "--check")) {
            check_mode = true;
        } else {
            try paths.append(allocator, arg);
        }
    }

    if (paths.items.len == 0) {
        var stderr_file = File.stderr().writer(io, &.{});
        try stderr_file.interface.writeAll("Error: no input file or directory\n");
        std.process.exit(1);
    }

    var stderr_file = File.stderr().writer(io, &.{});
    const stderr = &stderr_file.interface;
    var stdout_file = File.stdout().writer(io, &.{});
    const stdout = &stdout_file.interface;
    var failed = false;
    const cwd = Dir.cwd();

    for (paths.items) |path| {
        const stat = cwd.statFile(io, path, .{}) catch |err| {
            try stderr.print("error: could not read '{s}': {s}\n", .{ path, @errorName(err) });
            failed = true;
            continue;
        };
        if (stat.kind == .directory) {
            formatDirectory(io, allocator, path, check_mode, &failed, stderr, stdout) catch |err| {
                try stderr.print("error: could not process '{s}': {s}\n", .{ path, @errorName(err) });
                failed = true;
            };
        } else {
            try formatSingleFile(io, allocator, path, check_mode, &failed, stderr, stdout);
        }
    }

    if (failed) {
        std.process.exit(1);
    }
}

fn formatSingleFile(
    io: std.Io,
    allocator: std.mem.Allocator,
    path: []const u8,
    check_mode: bool,
    failed: *bool,
    stderr: anytype,
    stdout: anytype,
) !void {
    const source = readFile(io, allocator, path) catch {
        failed.* = true;
        try stderr.print("error: could not read '{s}'\n", .{path});
        return;
    };
    defer allocator.free(source);

    const formatted = formatter.formatSource(allocator, source) catch {
        failed.* = true;
        try stderr.print("error: could not parse '{s}'\n", .{path});
        return;
    };
    defer allocator.free(formatted);

    if (std.mem.eql(u8, source, formatted)) return;
    if (check_mode) {
        try stdout.print("{s}\n", .{path});
        failed.* = true;
        return;
    }
    Dir.cwd().writeFile(io, .{ .sub_path = path, .data = formatted }) catch |err| {
        try stderr.print("error: could not write '{s}': {s}\n", .{ path, @errorName(err) });
        failed.* = true;
        return;
    };
    try stdout.print("formatted: {s}\n", .{path});
}

fn formatDirectory(
    io: std.Io,
    allocator: std.mem.Allocator,
    dir_path: []const u8,
    check_mode: bool,
    failed: *bool,
    stderr: anytype,
    stdout: anytype,
) !void {
    var dir = try Dir.cwd().openDir(io, dir_path, .{ .iterate = true });
    defer dir.close(io);

    var walker = try dir.walk(allocator);
    defer walker.deinit();

    while (try walker.next(io)) |entry| {
        if (entry.kind != .file) continue;
        if (!std.mem.endsWith(u8, entry.basename, ".run")) continue;

        const full_path = try std.fs.path.join(allocator, &.{ dir_path, entry.path });
        defer allocator.free(full_path);
        try formatSingleFile(io, allocator, full_path, check_mode, failed, stderr, stdout);
    }
}

test {
    _ = @import("native_module.zig");
    _ = @import("native_object.zig");
    _ = @import("native_cpu32.zig");
    _ = @import("native_cpu64.zig");
    _ = @import("native_wasm.zig");
    _ = @import("formatter.zig");
    _ = @import("lsp.zig");
    _ = @import("dap.zig");
    _ = @import("debug_engine.zig");
    _ = @import("gdb_mi.zig");
    _ = @import("rasm.zig");
}
