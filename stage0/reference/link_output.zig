//! Publish linker output by replacing the destination after the write completes.
const std = @import("std");

pub fn write(io: std.Io, a: std.mem.Allocator, output: []const u8, contents: []const u8, executable: bool) !void {
    if (@import("builtin").os.tag == .windows) return writeWindowsOutput(io, a, output, contents);
    var file = try std.Io.Dir.cwd().createFileAtomic(io, output, .{
        .replace = true,
        .permissions = if (executable) .fromMode(0o755) else .default_file,
    });
    defer file.deinit(io);
    try file.file.writeStreamingAll(io, contents);
    try file.replace(io);
}

const win = std.os.windows;
extern "kernel32" fn MoveFileExW(existing: [*:0]const u16, replacement: [*:0]const u16, flags: u32) callconv(.winapi) i32;
extern "kernel32" fn DeleteFileW(path: [*:0]const u16) callconv(.winapi) i32;

// Zig 0.16's Atomic.replace uses FileRenameInformationEx. Wine 8 reports
// STATUS_NOT_IMPLEMENTED, bypassing Zig's fallback to the older rename.
// MoveFileExW supports atomic same-volume replacement on both Windows and Wine.
fn writeWindowsOutput(io: std.Io, a: std.mem.Allocator, output: []const u8, contents: []const u8) !void {
    var dest = try std.Io.Threaded.sliceToPrefixedFileW(null, output, .{ .allow_relative = false });
    // Convert the absolute NT prefix to the Win32 extended-length prefix.
    dest.data[1] = '\\';
    const dir_end = (std.mem.lastIndexOfScalar(u16, dest.span(), '\\') orelse return error.BadPathName) + 1;
    if (dir_end == dest.len) return error.BadPathName;
    var temp = try a.allocSentinel(u16, dir_end + 16, 0);
    defer a.free(temp);
    @memcpy(temp[0..dir_end], dest.data[0..dir_end]);

    // Resolve once so both paths continue to denote the same directory.
    const dest_utf8 = try std.unicode.wtf16LeToWtf8Alloc(a, dest.span());
    defer a.free(dest_utf8);
    var file = try std.Io.Dir.cwd().createFileAtomic(io, dest_utf8, .{ .replace = true });
    defer file.deinit(io);
    for (std.fmt.hex(file.file_basename_hex), temp[dir_end..]) |c, *w| w.* = c;
    // Close before moving or deleting. Wine also lacks the extended NT file
    // disposition operation used by Atomic.deinit to remove a failed output.
    defer {
        if (file.file_open) {
            file.file.close(io);
            file.file_open = false;
        }
        if (file.file_exists and DeleteFileW(temp.ptr) != 0) file.file_exists = false;
    }
    try file.file.writeStreamingAll(io, contents);
    file.file.close(io);
    file.file_open = false;
    const replace_existing = 1;
    if (MoveFileExW(temp.ptr, dest.span().ptr, replace_existing) == 0) {
        return switch (win.GetLastError()) {
            .ACCESS_DENIED, .WRITE_PROTECT => error.AccessDenied,
            .SHARING_VIOLATION, .LOCK_VIOLATION => error.FileBusy,
            .FILE_NOT_FOUND, .PATH_NOT_FOUND => error.FileNotFound,
            .DISK_FULL => error.NoSpaceLeft,
            else => |err| win.unexpectedError(err),
        };
    }
    file.file_exists = false;
}

test "replacement uses the selected creation permissions" {
    const a = std.testing.allocator;
    const io = std.testing.io;
    var tmp = std.testing.tmpDir(.{});
    defer tmp.cleanup();
    const directory = try tmp.dir.realPathFileAlloc(io, ".", a);
    defer a.free(directory);
    const path = try std.fs.path.join(a, &.{ directory, "output" });
    defer a.free(path);

    for ([_]bool{ true, false }) |executable| {
        const expected: std.Io.File.Permissions = if (executable and @import("builtin").os.tag != .windows)
            .fromMode(0o755)
        else
            .default_file;
        // Create the reference with the same process umask as the writer.
        const reference_name = if (executable) "reference-executable" else "reference-data";
        const reference = try tmp.dir.createFile(io, reference_name, .{ .permissions = expected });
        defer reference.close(io);
        const contents = if (executable) "program" else "data";
        try write(io, a, path, contents, executable);
        const actual = try tmp.dir.readFileAlloc(io, "output", a, .limited(32));
        defer a.free(actual);
        try std.testing.expectEqualStrings(contents, actual);
        const installed = try tmp.dir.statFile(io, "output", .{});
        try std.testing.expectEqual((try reference.stat(io)).permissions, installed.permissions);
    }
}
