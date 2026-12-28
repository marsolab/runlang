//! A module is one indivisible text section in each native object format.
//! Resolve function addresses from text-relative offsets, so moving the whole
//! section (including loading a shared image at a new base) needs no rebasing.
const std = @import("std");
const Arch = std.Target.Cpu.Arch;

fn words(comptime code: []const u32) [code.len * 4]u8 {
    var bytes: [code.len * 4]u8 = undefined;
    for (code, 0..) |instruction, i| std.mem.writeInt(u32, bytes[i * 4 ..][0..4], instruction, .little);
    return bytes;
}

// Data lives in a different section. Its address is resolved by the
// linker using a PC-relative displacement or a pair of page relocations.
pub fn literal(arch: Arch) []const u8 {
    return switch (arch) {
        .x86_64 => template(arch),
        .aarch64 => &comptime words(&.{
            0x90000000, // adrp x0, page
            0x91000000, // add x0,x0,offset
        }),
        else => unreachable,
    };
}

pub fn template(arch: Arch) []const u8 {
    return switch (arch) {
        .x86_64 => "\x48\x8d\x05\x00\x00\x00\x00", // lea rax,[rip+disp32]
        .x86 => "\xe8\x00\x00\x00\x00\x58\x05\x00\x00\x00\x00\x31\xd2", // call next; pop eax; add eax,disp32; xor edx,edx
        .aarch64 => &comptime words(&.{
            0x10000000, // adr x0, .
            0xd2800009, // movz x9,lo16
            0xf2a00009, // movk x9,hi16,lsl #16
            0x8b090000, // add x0,x0,x9 (sub for negative distances)
        }),
        .arm => &comptime words(&.{
            0xe3000000, // movw r0,lo16
            0xe3400000, // movt r0,hi16
            0xe08f0000, // add r0,pc,r0 (A32 PC = instruction address + 8)
            0xe3a01000, // mov r1,#0 (zero-extend to one Run word)
        }),
        else => unreachable,
    };
}

pub fn patch(arch: Arch, text: []u8, site: u32, target: u32) !void {
    const code = text[site..];
    switch (arch) {
        .x86_64 => {
            const disp = std.math.cast(i32, @as(i64, target) - site - 7) orelse return error.AddressOutOfRange;
            std.mem.writeInt(i32, code[3..7], disp, .little);
        },
        .x86 => std.mem.writeInt(u32, code[7..11], target -% site -% 5, .little),
        .aarch64 => {
            const distance: u32 = @intCast(@abs(@as(i64, target) - site));
            std.mem.writeInt(u32, code[4..8], 0xd2800009 | ((distance & 0xffff) << 5), .little);
            std.mem.writeInt(u32, code[8..12], 0xf2a00009 | ((distance >> 16) << 5), .little);
            if (target < site) std.mem.writeInt(u32, code[12..16], 0xcb090000, .little);
        },
        .arm => {
            const distance = target -% site -% 16;
            for ([_]u32{ 0xe3000000, 0xe3400000 }, 0..) |op, n| {
                const half = (distance >> @intCast(n * 16)) & 0xffff;
                std.mem.writeInt(u32, code[n * 4 ..][0..4], op | ((half & 0xf000) << 4) | (half & 0xfff), .little);
            }
        },
        else => unreachable,
    }
}

test "PC-relative function addresses encode forward and backward distances beyond one MiB" {
    const t = std.testing;
    const base = 0x1a_2100;
    const far = 0x40_8760;
    for ([_]Arch{ .x86_64, .aarch64, .x86, .arm }) |arch| {
        const text = try t.allocator.alloc(u8, far + 16);
        defer t.allocator.free(text);
        for ([_]u32{ base, far }, [_]u32{ far, base }) |site, target| {
            const code = text[site..][0..template(arch).len];
            @memcpy(code, template(arch));
            try patch(arch, text, site, target);
            const resolved: u32 = switch (arch) {
                .x86_64 => site + 7 +% std.mem.readInt(u32, code[3..7], .little),
                .x86 => site + 5 +% std.mem.readInt(u32, code[7..11], .little),
                .aarch64 => blk: {
                    const lo = std.mem.readInt(u32, code[4..8], .little) >> 5 & 0xffff;
                    const hi = std.mem.readInt(u32, code[8..12], .little) >> 5 & 0xffff;
                    const distance = (hi << 16) | lo;
                    break :blk if (code[15] == 0xcb) site - distance else site + distance;
                },
                .arm => blk: {
                    var delta: u32 = 0;
                    for (0..2) |n| {
                        const op = std.mem.readInt(u32, code[n * 4 ..][0..4], .little);
                        delta |= ((op & 0xfff) | (op >> 4 & 0xf000)) << @intCast(n * 16);
                    }
                    break :blk site + 16 +% delta;
                },
                else => unreachable,
            };
            try t.expectEqual(target, resolved);
        }
    }
    var short = template(.x86_64)[0..7].*;
    try t.expectError(error.AddressOutOfRange, patch(.x86_64, &short, 0, (1 << 31) + 7));
    try t.expectEqualSlices(u8, template(.x86_64), &short);
}
