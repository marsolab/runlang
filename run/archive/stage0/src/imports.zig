const std = @import("std");

// Installed compilers need the package names even when the source tree is absent.
const stdlib_paths = @embedFile("stdlib_packages.txt");

pub fn isKnown(path: []const u8) bool {
    // Compiler-recognized package names without a top-level stdlib directory.
    for ([_][]const u8{ "syscall", "fs", "exec", "signal" }) |builtin| {
        if (std.mem.eql(u8, path, builtin)) return true;
    }
    var packages = std.mem.tokenizeScalar(u8, stdlib_paths, '\n');
    while (packages.next()) |pkg| {
        if (std.mem.eql(u8, path, pkg)) return true;
    }
    return false;
}

test "embedded import paths match the shipped stdlib package directories" {
    const allocator = std.testing.allocator;
    const io = std.testing.io;
    var arena = std.heap.ArenaAllocator.init(allocator);
    defer arena.deinit();
    var found = std.StringHashMap(void).init(arena.allocator());

    var dir = try std.Io.Dir.cwd().openDir(io, "stdlib", .{ .iterate = true });
    defer dir.close(io);
    var walker = try dir.walk(allocator);
    defer walker.deinit();
    while (try walker.next(io)) |entry| {
        if (entry.kind != .file or !std.mem.endsWith(u8, entry.basename, ".run") or
            std.mem.endsWith(u8, entry.basename, "_test.run")) continue;
        const path = try arena.allocator().dupe(u8, std.fs.path.dirname(entry.path).?);
        std.mem.replaceScalar(u8, path, std.fs.path.sep, '/');
        try found.put(path, {});
    }

    var packages = std.mem.tokenizeScalar(u8, stdlib_paths, '\n');
    while (packages.next()) |pkg| try std.testing.expect(found.remove(pkg));
    try std.testing.expectEqual(0, found.count());
}
