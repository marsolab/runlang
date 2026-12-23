//! Machine relocations use ELF virtual addresses. All site and range checks
//! precede writes so an invalid relocation cannot modify an adjacent section.
const std = @import("std");
pub const Machine = std.elf.EM;
pub fn put(out: []u8, off: usize, comptime T: type, v: T) void {
    std.mem.writeInt(T, out[off..][0..@sizeOf(T)], v, .little);
}
fn fit(comptime T: type, n: i128) !T {
    return std.math.cast(T, n) orelse error.RelocationOverflow;
}
fn signedBits(n: i128, bits: u7) !u32 {
    const limit = @as(i128, 1) << (bits - 1);
    if (n < -limit or n >= limit) return error.RelocationOverflow;
    return @truncate(@as(u128, @bitCast(n)));
}
pub fn needsGot(m: Machine, k: u32) bool {
    if (m == .ARM) return k == 96 or k == 26;
    if (m == .@"386") return k == 3 or k == 43;
    return if (m == .X86_64) k == 9 or k == 41 or k == 42 else k == 311 or k == 312;
}
pub fn branch(m: Machine, k: u32) bool {
    if (m == .ARM) return k == 28 or k == 29 or k == 10 or k == 30;
    if (m == .@"386") return k == 4;
    return if (m == .X86_64) k == 4 else k == 282 or k == 283;
}
pub fn absolute64(m: Machine, k: u32) bool {
    return if (m == .X86_64) k == 1 else k == 257;
}

pub fn apply(m: Machine, k: u32, bytes: []u8, place: u64, target: u64, addend: i64) !void {
    if (k == 0) return;
    const v = @as(i128, target) + addend;
    const d = v - place;
    if (absolute64(m, k) or (m == .X86_64 and k == 24) or (m == .AARCH64 and k == 260)) {
        if (bytes.len < 8) return error.InvalidRelocationOffset;
        const n: u64 = if (absolute64(m, k)) try fit(u64, v) else @bitCast(try fit(i64, d));
        put(bytes, 0, u64, n);
        return;
    }
    if (bytes.len < 4) return error.InvalidRelocationOffset;
    if (m == .X86_64) {
        switch (k) {
            2, 4, 9, 41, 42 => put(bytes, 0, i32, try fit(i32, d)),
            10 => put(bytes, 0, u32, try fit(u32, v)),
            11 => put(bytes, 0, i32, try fit(i32, v)),
            else => return error.UnsupportedX86Relocation,
        }
        return;
    }
    if (k == 258) {
        put(bytes, 0, u32, try fit(u32, v));
        return;
    }
    if (k == 261) {
        put(bytes, 0, i32, try fit(i32, d));
        return;
    }
    if (place % 4 != 0) return error.MisalignedInstruction;
    const insn = std.mem.readInt(u32, bytes[0..4], .little);
    const patched = switch (k) {
        282, 283 => blk: {
            if (@mod(d, 4) != 0) return error.MisalignedBranch;
            break :blk (insn & 0xfc000000) | ((try signedBits(d >> 2, 26)) & 0x03ffffff);
        },
        274, 275, 276, 311 => blk: {
            const delta = if (k == 274) d else (v >> 12) - (@as(i128, place) >> 12);
            const imm = try signedBits(delta, 21);
            break :blk (insn & 0x9f00001f) | ((imm & 3) << 29) | (((imm >> 2) & 0x7ffff) << 5);
        },
        277, 278, 284, 285, 286, 299, 312 => blk: {
            const shift: u5 = switch (k) {
                284 => 1,
                285 => 2,
                286, 312 => 3,
                299 => 4,
                else => 0,
            };
            const low: u32 = @intCast(@mod(v, 4096));
            if (low & ((@as(u32, 1) << shift) - 1) != 0) return error.MisalignedReference;
            break :blk (insn & ~@as(u32, 0x003ffc00)) | ((low >> shift) << 10);
        },
        else => return error.UnsupportedArmRelocation,
    };
    put(bytes, 0, u32, patched);
}

pub fn stub(m: Machine, out: []u8, pc: u64, slot: u64) !void {
    if (m == .ARM) {
        // Thumb callers enter at +1, switching to ARM at +4.
        put(out, 0, u32, 0xbf004778);
        put(out, 4, u32, 0xe59fc000); // ldr ip, [pc]
        put(out, 8, u32, 0xe79ff00c); // ldr pc, [pc, ip]
        put(out, 12, i32, try fit(i32, @as(i128, slot) - pc - 16));
    } else if (m == .@"386") {
        // PIC call/pop; no assumptions about the calling function's GOT base.
        @memcpy(out[0..8], "\xe8\x00\x00\x00\x00\x58\xff\xa0");
        put(out, 8, i32, try fit(i32, @as(i128, slot) - pc - 5));
    } else if (m == .X86_64) {
        @memcpy(out[0..2], "\xff\x25");
        try apply(m, 2, out[2..], pc + 2, slot, -4);
    } else {
        put(out, 0, u32, 0x90000010); // adrp x16, GOT page
        put(out, 4, u32, 0xf9400210); // ldr x16, [x16, slot]
        put(out, 8, u32, 0xd61f0200); // br x16
        try apply(m, 311, out, pc, slot, 0);
        try apply(m, 312, out[4..], pc + 4, slot, 0);
    }
}

pub fn addend32(m: Machine, k: u32, b: []const u8) !i64 {
    const word = std.mem.readInt(u32, b[0..4], .little);
    if (m == .ARM) switch (k) {
        28, 29 => return @as(i64, @as(i24, @bitCast(@as(u24, @truncate(word))))) * 4,
        42 => return @as(i31, @bitCast(@as(u31, @truncate(word)))),
        10, 30 => {
            const hi: u16 = @truncate(word);
            const lo: u16 = @truncate(word >> 16);
            const s: u32 = (hi >> 10) & 1;
            const imm1 = (~((lo >> 13) ^ s)) & 1;
            const imm2 = (~((lo >> 11) ^ s)) & 1;
            const imm: u25 = @truncate((s << 24) | (imm1 << 23) | (imm2 << 22) | (@as(u32, hi & 1023) << 12) | (@as(u32, lo & 2047) << 1));
            return @as(i25, @bitCast(imm));
        },
        else => {},
    };
    return @as(i32, @bitCast(word));
}
pub fn apply32(m: Machine, k: u32, b: []u8, pc: u64, v: u64, a: i64, got: u64) !void {
    const value = @as(i128, v) + a;
    const d = value - pc;
    if (m == .@"386") {
        put(b, 0, i32, try fit(i32, switch (k) {
            2, 4, 10 => d,
            3, 9, 43 => value - got,
            else => return error.UnsupportedX86Relocation,
        }));
        return;
    }
    const insn = std.mem.readInt(u32, b[0..4], .little);
    switch (k) {
        3, 96 => put(b, 0, i32, try fit(i32, d)),
        26 => put(b, 0, i32, try fit(i32, value - got)),
        42 => put(b, 0, u32, (insn & 0x80000000) | ((try signedBits(d, 31)) & 0x7fffffff)),
        28, 29 => {
            const thumb = v & 1 != 0;
            const delta = (@as(i128, v & ~@as(u64, 1)) + a) - pc;
            if (pc % 4 != 0 or @mod(delta, if (thumb) @as(i128, 2) else 4) != 0) return error.MisalignedBranch;
            if (thumb and (k != 28 or insn >> 28 != 14)) return error.UnsupportedInterworkingJump;
            const bits = try signedBits(delta, 26);
            const op = if (thumb) 0xfa000000 | ((bits & 2) << 23) else insn & 0xff000000;
            put(b, 0, u32, op | ((bits >> 2) & 0xffffff));
        },
        10, 30 => {
            const arm = v & 1 == 0;
            if (arm and k == 30) return error.UnsupportedInterworkingJump;
            const base = if (arm) pc & ~@as(u64, 3) else pc;
            const delta = @as(i128, v & ~@as(u64, 1)) + a - base;
            if (@mod(delta, if (arm) @as(i128, 4) else 2) != 0) return error.MisalignedBranch;
            const bits = try signedBits(delta, 25);
            const sign = (bits >> 24) & 1;
            const j1 = (~((bits >> 23) ^ sign)) & 1;
            const j2 = (~((bits >> 22) ^ sign)) & 1;
            put(b, 0, u16, @intCast(0xf000 | (sign << 10) | ((bits >> 12) & 1023)));
            const op: u32 = if (k == 30) 0x9000 else if (arm) 0xc000 else 0xd000;
            put(b, 2, u16, @intCast(op | (j1 << 13) | (j2 << 11) | ((bits >> 1) & 2047)));
        },
        else => return error.UnsupportedArmRelocation,
    }
}
