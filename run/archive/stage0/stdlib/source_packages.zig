// Packages whose public API is compiled from the shipped Run source.
const std = @import("std");

pub const File = struct {
    path: []const u8,
    source: []const u8,
};

pub const paths = .{ "bytes", "crypto/rand", "maps", "path", "slices", "sort", "strconv", "strings", "unicode/utf8" };

pub fn lookup(path: []const u8) ?File {
    inline for (paths) |package| {
        if (std.mem.eql(u8, path, package)) {
            const file = comptime package ++ "/" ++ std.fs.path.basenamePosix(package) ++ ".run";
            return .{ .path = "stdlib/" ++ file, .source = @embedFile(file) };
        }
    }
    return null;
}
