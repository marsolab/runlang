const std = @import("std");

const Allocator = std.mem.Allocator;
const Dir = std.Io.Dir;
const File = std.Io.File;

const Expectations = struct {
    expected_stdout: std.ArrayList(u8),
    expected_stderr: std.ArrayList(u8),
    expected_exit_code: u8,
    expected_signal: ?[]const u8,
    is_compile_error_test: bool,
    compile_error_text: ?[]const u8,

    fn deinit(self: *Expectations, allocator: Allocator) void {
        self.expected_stdout.deinit(allocator);
        self.expected_stderr.deinit(allocator);
    }
};

pub fn main(init: std.process.Init) !void {
    const allocator = init.gpa;
    const io = init.io;
    var stdout_file = File.stdout().writerStreaming(io, &.{});
    const stdout = &stdout_file.interface;

    // Parse --filter arg
    var filter: ?[]u8 = null;
    defer if (filter) |f| allocator.free(f);
    var arg_iter = try std.process.Args.Iterator.initAllocator(init.minimal.args, allocator);
    defer arg_iter.deinit();
    _ = arg_iter.next();
    while (arg_iter.next()) |arg| {
        if (std.mem.eql(u8, arg, "--filter")) {
            const value = arg_iter.next() orelse break;
            if (filter) |previous| allocator.free(previous);
            filter = try allocator.dupe(u8, value);
        }
    }

    const compiler_path = init.environ_map.get("RUN_COMPILER") orelse "zig-out/bin/run";

    // Discover test files
    var test_files: std.ArrayList([]const u8) = .empty;
    defer {
        for (test_files.items) |f| allocator.free(f);
        test_files.deinit(allocator);
    }

    var cases_dir = findCasesDir(io) catch {
        try stdout.writeAll("error: could not find tests/e2e/cases/ directory\n");
        std.process.exit(1);
    };
    defer cases_dir.close(io);

    var iter = cases_dir.iterate();
    while (try iter.next(io)) |entry| {
        if (entry.kind != .file) continue;
        if (!std.mem.endsWith(u8, entry.name, ".run")) continue;
        if (filter) |f| {
            if (std.mem.indexOf(u8, entry.name, f) == null) continue;
        }
        try test_files.append(allocator, try allocator.dupe(u8, entry.name));
    }

    // Sort for deterministic ordering
    std.mem.sort([]const u8, test_files.items, {}, struct {
        fn lessThan(_: void, a: []const u8, b: []const u8) bool {
            return std.mem.order(u8, a, b) == .lt;
        }
    }.lessThan);

    if (test_files.items.len == 0) {
        try stdout.writeAll("No test files found.\n");
        std.process.exit(1);
    }

    const start_ns = std.Io.Clock.awake.now(io).nanoseconds;

    var passed: usize = 0;
    var failed: usize = 0;

    for (test_files.items) |test_file| {
        const test_path = try std.fmt.allocPrint(allocator, "tests/e2e/cases/{s}", .{test_file});
        defer allocator.free(test_path);

        const source = try Dir.cwd().readFileAlloc(io, test_path, allocator, .limited(10 * 1024 * 1024));
        defer allocator.free(source);

        var expect = try parseExpectations(allocator, source);
        defer expect.deinit(allocator);

        const result = runTest(io, allocator, compiler_path, test_path, &expect) catch |err| {
            try stdout.print("FAIL {s}: runner error: {s}\n", .{ test_file, @errorName(err) });
            failed += 1;
            continue;
        };
        defer allocator.free(result.message);

        if (result.passed) {
            try stdout.print("PASS {s}\n", .{test_file});
            passed += 1;
        } else {
            try stdout.print("FAIL {s}: {s}\n", .{ test_file, result.message });
            failed += 1;
        }
    }

    const elapsed_ms = @as(u64, @intCast(std.Io.Clock.awake.now(io).nanoseconds - start_ns)) / std.time.ns_per_ms;
    try stdout.print("\n{d} passed, {d} failed, {d} total ({d}ms)\n", .{
        passed,
        failed,
        passed + failed,
        elapsed_ms,
    });

    if (failed > 0) {
        std.process.exit(1);
    }
}

fn parseExpectations(allocator: Allocator, source: []const u8) !Expectations {
    var expect = Expectations{
        .expected_stdout = .empty,
        .expected_stderr = .empty,
        .expected_exit_code = 0,
        .expected_signal = null,
        .is_compile_error_test = false,
        .compile_error_text = null,
    };

    errdefer expect.deinit(allocator);
    var line_iter = std.mem.splitScalar(u8, source, '\n');
    while (line_iter.next()) |line| {
        const trimmed = std.mem.trim(u8, line, " \t\r");

        if (std.mem.cutPrefix(u8, trimmed, "// expect:")) |value| {
            try expect.expected_stdout.appendSlice(allocator, std.mem.cutPrefix(u8, value, " ") orelse value);
            try expect.expected_stdout.append(allocator, '\n');
        } else if (std.mem.cutPrefix(u8, trimmed, "// expect-stderr:")) |value| {
            try expect.expected_stderr.appendSlice(allocator, std.mem.cutPrefix(u8, value, " ") orelse value);
            try expect.expected_stderr.append(allocator, '\n');
        } else if (std.mem.cutPrefix(u8, trimmed, "// expect-signal: ")) |name| {
            expect.expected_signal = name;
        } else if (std.mem.startsWith(u8, trimmed, "// expect-exit: ")) {
            const code_str = trimmed["// expect-exit: ".len..];
            expect.expected_exit_code = try std.fmt.parseInt(u8, code_str, 10);
        } else if (std.mem.startsWith(u8, trimmed, "// compile-error: ")) {
            expect.is_compile_error_test = true;
            expect.compile_error_text = trimmed["// compile-error: ".len..];
        } else if (std.mem.eql(u8, trimmed, "// compile-error")) {
            expect.is_compile_error_test = true;
        }
    }

    return expect;
}

fn runTest(
    io: std.Io,
    allocator: Allocator,
    compiler_path: []const u8,
    test_path: []const u8,
    expect: *const Expectations,
) !struct { passed: bool, message: []const u8 } {
    var nonce: [16]u8 = undefined;
    io.random(&nonce);
    const directory = try std.fmt.allocPrint(allocator, ".zig-cache/e2e-{x}", .{&nonce});
    defer allocator.free(directory);
    try Dir.cwd().createDirPath(io, directory);
    defer Dir.cwd().deleteTree(io, directory) catch {};
    const out_path = try std.fs.path.join(allocator, &.{ directory, std.fs.path.stem(test_path) });
    defer allocator.free(out_path);

    // Compile the test file
    const compile_result = try runProcess(io, allocator, &.{
        compiler_path, "build", "-o", out_path, "--no-color", test_path,
    });
    defer {
        allocator.free(compile_result.stdout);
        allocator.free(compile_result.stderr);
    }

    if (expect.is_compile_error_test) {
        // Expect compilation to fail
        if (compile_result.term != .exited or compile_result.exit_code != 1) {
            return .{ .passed = false, .message = try std.fmt.allocPrint(allocator, "expected diagnostic exit 1, got {d}", .{compile_result.exit_code}) };
        }
        if (expect.compile_error_text) |expected_text| {
            if (std.mem.indexOf(u8, compile_result.stderr, expected_text) == null) {
                return .{
                    .passed = false,
                    .message = try std.fmt.allocPrint(allocator, "expected stderr to contain \"{s}\", got: \"{s}\"", .{
                        expected_text,
                        if (compile_result.stderr.len > 200) compile_result.stderr[0..200] else compile_result.stderr,
                    }),
                };
            }
        }
        return .{ .passed = true, .message = try allocator.dupe(u8, "") };
    }

    // Expect compilation to succeed
    if (compile_result.exit_code != 0) {
        return .{
            .passed = false,
            .message = try std.fmt.allocPrint(allocator, "compilation failed (exit {d}): {s}", .{
                compile_result.exit_code,
                if (compile_result.stderr.len > 300) compile_result.stderr[0..300] else compile_result.stderr,
            }),
        };
    }

    // Run the compiled binary
    const run_result = try runProcess(io, allocator, &.{out_path});
    defer {
        allocator.free(run_result.stdout);
        allocator.free(run_result.stderr);
    }

    if (expect.expected_signal) |name| {
        if (run_result.term != .signal or !std.mem.eql(u8, @tagName(run_result.term.signal), name)) {
            return .{ .passed = false, .message = try std.fmt.allocPrint(allocator, "expected signal {s}, got {any}", .{ name, run_result.term }) };
        }
    } else if (run_result.term != .exited) {
        return .{ .passed = false, .message = try std.fmt.allocPrint(allocator, "unexpected termination {any}", .{run_result.term}) };
    }
    if (run_result.exit_code != expect.expected_exit_code) {
        return .{
            .passed = false,
            .message = try std.fmt.allocPrint(allocator, "expected exit code {d}, got {d}", .{
                expect.expected_exit_code,
                run_result.exit_code,
            }),
        };
    }

    for ([_][]const u8{ "stdout", "stderr" }, [_][]const u8{ expect.expected_stdout.items, expect.expected_stderr.items }, [_][]const u8{ run_result.stdout, run_result.stderr }) |name, expected, observed| {
        if (!std.mem.eql(u8, expected, observed)) {
            return .{
                .passed = false,
                .message = try std.fmt.allocPrint(allocator, "{s}: expected {any}, got {any}", .{ name, expected, observed }),
            };
        }
    }

    return .{ .passed = true, .message = try allocator.dupe(u8, "") };
}

const ProcessResult = struct {
    stdout: []u8,
    stderr: []u8,
    exit_code: u8,
    term: std.process.Child.Term,
};

fn runProcess(io: std.Io, allocator: Allocator, argv: []const []const u8) !ProcessResult {
    const result = try std.process.run(allocator, io, .{
        .argv = argv,
        .stdout_limit = .limited(10 * 1024 * 1024),
        .stderr_limit = .limited(10 * 1024 * 1024),
    });

    return .{
        .stdout = result.stdout,
        .stderr = result.stderr,
        .exit_code = childExitCode(result.term),
        .term = result.term,
    };
}

fn childExitCode(term: std.process.Child.Term) u8 {
    return switch (term) {
        .exited => |code| code,
        .signal => |sig| if (@intFromEnum(sig) + 128 <= std.math.maxInt(u8)) @as(u8, @intCast(@intFromEnum(sig) + 128)) else std.math.maxInt(u8),
        .stopped, .unknown => 1,
    };
}

fn findCasesDir(io: std.Io) !Dir {
    return Dir.cwd().openDir(io, "tests/e2e/cases", .{ .iterate = true });
}
