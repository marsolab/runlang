const std = @import("std");

/// Smith.slice reads a little-endian u32 length before the bytes of each seed.
pub fn encode(comptime seeds: []const []const u8) [seeds.len][]const u8 {
    return comptime blk: {
        var encoded: [seeds.len][]const u8 = undefined;
        for (seeds, 0..) |seed, i| {
            var length: [4]u8 = undefined;
            std.mem.writeInt(u32, &length, @intCast(seed.len), .little);
            encoded[i] = length ++ seed;
        }
        break :blk encoded;
    };
}

test "Smith replays complete Run corpus seeds" {
    const seeds = &.{ "package main\n", "", "x" };
    const encoded = encode(seeds);
    inline for (seeds, encoded) |seed, bytes| {
        var smith = std.testing.Smith{ .in = bytes };
        var buffer: [64]u8 = undefined;
        const len = smith.slice(&buffer);
        try std.testing.expectEqualStrings(seed, buffer[0..len]);
    }
}
