const std = @import("std");
const Dir = std.Io.Dir;
const File = std.Io.File;

const WARMUP = 3;
const ITERS = 10;

pub fn main(init: std.process.Init) !void {
    const allocator = init.gpa;
    const io = init.io;
    var stdout_file = File.stdout().writerStreaming(io, &.{});
    const stdout = &stdout_file.interface;

    try stdout.writeAll("Run Compiler Benchmarks\n");
    try stdout.writeAll("=======================\n\n");

    const sizes = [_]struct { name: []const u8, num_fns: usize }{
        .{ .name = "small", .num_fns = 10 },
        .{ .name = "medium", .num_fns = 100 },
        .{ .name = "large", .num_fns = 1000 },
    };

    const compiler = init.environ_map.get("RUN_COMPILER") orelse "zig-out/bin/run";
    var nonce: [16]u8 = undefined;
    io.random(&nonce);
    const directory = try std.fmt.allocPrint(allocator, ".zig-cache/bench-{x}", .{&nonce});
    defer allocator.free(directory);
    try Dir.cwd().createDirPath(io, directory);
    defer Dir.cwd().deleteTree(io, directory) catch {};

    // Prepare identical inputs for all three commands, outside the measured interval.
    var lengths: [sizes.len]usize = undefined;
    for (sizes, 0..) |size, i| {
        const source = try generateSource(allocator, size.num_fns);
        defer allocator.free(source);
        lengths[i] = source.len;
        const path = try std.fmt.allocPrint(allocator, "{s}/{s}.run", .{ directory, size.name });
        defer allocator.free(path);
        try Dir.cwd().writeFile(io, .{ .sub_path = path, .data = source });
    }
    try stdout.writeAll("Wall time includes compiler startup, file I/O and output formatting.\n\n");
    const modes = [_]struct { category: []const u8, command: []const u8 }{
        .{ .category = "lexer", .command = "tokens" },
        .{ .category = "parser", .command = "ast" },
        .{ .category = "pipeline", .command = "check" },
    };
    for (modes) |mode| {
        try stdout.print("CLI {s}\n", .{mode.command});
        for (sizes, lengths) |size, len| {
            const path = try std.fmt.allocPrint(allocator, "{s}/{s}.run", .{ directory, size.name });
            defer allocator.free(path);
            var timings: [ITERS]u64 = undefined;
            for (0..WARMUP + ITERS) |iteration| {
                const start = std.Io.Clock.awake.now(io).nanoseconds;
                const argv: []const []const u8 = if (std.mem.eql(u8, mode.command, "check"))
                    &.{ compiler, mode.command, "--no-color", path }
                else
                    &.{ compiler, mode.command, path };
                var child = try std.process.spawn(io, .{ .argv = argv, .stdout = .ignore, .stderr = .inherit });
                const term = try child.wait(io);
                if (term != .exited or term.exited != 0) return error.BenchmarkCommandFailed;
                if (iteration >= WARMUP) {
                    timings[iteration - WARMUP] = @intCast(std.Io.Clock.awake.now(io).nanoseconds - start);
                }
            }
            try printResult(stdout, mode.category, size.name, len, computeStats(&timings));
        }
        try stdout.writeAll("\n");
    }
}

const Stats = struct {
    median_ns: u64,
    min_ns: u64,
    max_ns: u64,
};

fn computeStats(timings: []u64) Stats {
    std.mem.sort(u64, timings, {}, std.sort.asc(u64));
    return .{
        .median_ns = timings[timings.len / 2],
        .min_ns = timings[0],
        .max_ns = timings[timings.len - 1],
    };
}

fn printResult(writer: anytype, category: []const u8, size: []const u8, bytes: usize, stats: Stats) !void {
    const kb = @as(f64, @floatFromInt(bytes)) / 1024.0;
    const mbs = if (stats.median_ns > 0)
        @as(f64, @floatFromInt(bytes)) / (@as(f64, @floatFromInt(stats.median_ns)) / 1_000_000_000.0) / (1024.0 * 1024.0)
    else
        0.0;

    try writer.print("  bench  {s}/{s}  {d:>7.1}KB  {d:>7.1} MB/s  med={s}  min={s}  max={s}\n", .{
        category,
        size,
        kb,
        mbs,
        formatDuration(stats.median_ns),
        formatDuration(stats.min_ns),
        formatDuration(stats.max_ns),
    });
}

fn formatDuration(ns: u64) [12]u8 {
    var buf: [12]u8 = .{' '} ** 12;
    if (ns < 1_000) {
        _ = std.fmt.bufPrint(&buf, "{d:>8}ns", .{ns}) catch {};
    } else if (ns < 1_000_000) {
        const us = @as(f64, @floatFromInt(ns)) / 1_000.0;
        _ = std.fmt.bufPrint(&buf, "{d:>7.1}us", .{us}) catch {};
    } else if (ns < 1_000_000_000) {
        const ms = @as(f64, @floatFromInt(ns)) / 1_000_000.0;
        _ = std.fmt.bufPrint(&buf, "{d:>7.1}ms", .{ms}) catch {};
    } else {
        const s = @as(f64, @floatFromInt(ns)) / 1_000_000_000.0;
        _ = std.fmt.bufPrint(&buf, "{d:>7.2}s ", .{s}) catch {};
    }
    return buf;
}

fn generateSource(allocator: std.mem.Allocator, num_fns: usize) ![]const u8 {
    var buf: std.ArrayList(u8) = .empty;
    try buf.appendSlice(allocator, "package main\n\nuse \"fmt\"\n\n");

    for (0..num_fns) |i| {
        try buf.print(allocator, "fun func_{d}() {{\n", .{i});
        try buf.appendSlice(allocator, "    let x = 42\n");
        try buf.appendSlice(allocator, "    var y = 10\n");
        try buf.appendSlice(allocator, "    y = y + x\n");
        try buf.appendSlice(allocator, "    if y > 50 {\n");
        try buf.appendSlice(allocator, "        fmt.println(\"big\")\n");
        try buf.appendSlice(allocator, "    } else {\n");
        try buf.appendSlice(allocator, "        fmt.println(\"small\")\n");
        try buf.appendSlice(allocator, "    }\n");
        try buf.appendSlice(allocator, "    var i = 0\n");
        try buf.appendSlice(allocator, "    for i < 3 {\n");
        try buf.appendSlice(allocator, "        i = i + 1\n");
        try buf.appendSlice(allocator, "    }\n");
        try buf.appendSlice(allocator, "    fmt.println(y)\n");
        try buf.appendSlice(allocator, "}\n\n");
    }

    try buf.appendSlice(allocator, "pub fun main() {\n");
    try buf.appendSlice(allocator, "    func_0()\n");
    try buf.appendSlice(allocator, "}\n");

    return buf.toOwnedSlice(allocator);
}
