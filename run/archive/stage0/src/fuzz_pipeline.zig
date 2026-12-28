const std = @import("std");
const driver = @import("driver.zig");

test "fuzz full pipeline (check mode)" {
    try std.testing.fuzz(.{}, struct {
        fn testOne(_: @TypeOf(.{}), smith: *std.testing.Smith) anyerror!void {
            var buffer: [65536]u8 = undefined;
            const input = buffer[0..smith.slice(&buffer)];
            const allocator = std.testing.allocator;

            var tmp = std.testing.tmpDir(.{});
            defer tmp.cleanup();
            try tmp.dir.writeFile(std.testing.io, .{ .sub_path = "input.run", .data = input });
            const tmp_path = try tmp.dir.realPathFileAlloc(std.testing.io, "input.run", allocator);
            defer allocator.free(tmp_path);

            // Run check mode only — must not crash regardless of input.
            driver.compile(allocator, .{
                .input_path = tmp_path,
                .command = .check,
                // The Zig test runner uses stdout for its control protocol.
                .report_check_success = false,
                .no_color = true,
            }) catch {
                return;
            };
        }
    }.testOne, .{
        .corpus = &@import("fuzz_corpus.zig").encode(&.{
            "package main\npub fun main() {\n}\n",
            "package main\nuse \"fmt\"\npub fun main() {\n    fmt.println(\"hello\")\n}\n",
            "package main\npub fun main( {\n",
        }),
    });
}
