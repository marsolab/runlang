//! Host-side adapter. The launcher passes the exact compiler it was invoked as.
const std = @import("std");

pub var host_io: std.Io = undefined;

pub fn hostIo() std.Io {
    return if (@import("builtin").is_test) std.testing.io else host_io;
}

pub var compiler: []const u8 = "zig-out/bin/run";
pub var temporary_directory: []const u8 = "/tmp";

pub fn snapshot(allocator: std.mem.Allocator, source: []const u8) ![]u8 {
    return requestSnapshot(allocator, source, false);
}

pub fn requestSnapshot(allocator: std.mem.Allocator, source: []const u8, tokens_only: bool) ![]u8 {
    const io = hostIo();
    var nonce: [16]u8 = undefined;
    io.random(&nonce);
    var test_env = if (@import("builtin").is_test) try std.testing.environ.createMap(allocator) else {};
    defer if (@import("builtin").is_test) test_env.deinit();
    const executable = if (@import("builtin").is_test) test_env.get("RUN_TOOLS_TEST_COMPILER") orelse compiler else compiler;
    const document_dir = if (@import("builtin").is_test) test_env.get("TMPDIR") orelse test_env.get("TEMP") orelse temporary_directory else temporary_directory;
    const path = try std.fmt.allocPrint(allocator, "{s}/run-document-{x}.run", .{ document_dir, &nonce });
    defer allocator.free(path);
    const cwd = std.Io.Dir.cwd();
    const file = try cwd.createFile(io, path, .{
        .exclusive = true,
        .permissions = if (@import("builtin").os.tag == .windows) .default_file else .fromMode(0o600),
    });
    defer cwd.deleteFile(io, path) catch {};
    {
        defer file.close(io);
        try file.writeStreamingAll(io, source);
    }
    const result = try std.process.run(allocator, io, .{ .expand_arg0 = .expand, .argv = if (tokens_only) &.{ executable, "tool-snapshot", path, "--tokens-only" } else &.{ executable, "tool-snapshot", path } });
    defer allocator.free(result.stderr);
    errdefer allocator.free(result.stdout);
    if (result.term != .exited or result.term.exited != 0) return error.FrontendFailed;
    return result.stdout;
}

pub fn buildDebug(allocator: std.mem.Allocator, source: []const u8, binary: []const u8) !void {
    const result = try std.process.run(allocator, hostIo(), .{ .expand_arg0 = .expand, .argv = &.{ compiler, "build", "-g", "-o", binary, source } });
    defer allocator.free(result.stdout);
    defer allocator.free(result.stderr);
    if (result.term != .exited or result.term.exited != 0) return error.CompilationFailed;
}
