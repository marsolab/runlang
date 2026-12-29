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
    return if (m == .X86_64) k == 9 or k == 41 or k == 42 else k == 311 or k == 312;
}
pub fn branch(m: Machine, k: u32) bool {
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
    if (m == .X86_64) {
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

// Linux ELF process entry adapts the initial stack and rtld_fini register
// to __libc_start_main. libc runs constructors and handles return from main.
pub fn startup(m: Machine, out: []u8, pc: u64, main_addr: u64, libc_start: u64) !void {
    if (m == .X86_64) {
        const code = "\x49\x89\xd1\x5e\x48\x89\xe2\x48\x83\xe4\xf0\x50\x54\x31\xc9\x45\x31\xc0\xbf";
        @memcpy(out[0..code.len], code);
        put(out, code.len, u32, try fit(u32, main_addr));
        out[code.len + 4] = 0xe8;
        try apply(m, 2, out[code.len + 5 ..], pc + code.len + 5, libc_start, -4);
        out[code.len + 9] = 0xf4;
    } else {
        const insns = [_]u32{ 0xaa0003e5, 0xf94003e1, 0x910023e2, 0xaa1f03e3, 0xaa1f03e4, 0x910003e6, 0x58000080, 0x94000000, 0xd4200000, 0xd503201f };
        for (insns, 0..) |v, i| put(out, i * 4, u32, v);
        try apply(m, 283, out[28..], pc + 28, libc_start, 0);
        put(out, 40, u64, main_addr);
    }
}
pub fn wrapper(m: Machine, out: []u8, pc: u64, entry: u64, start: u64) !void {
    if (m == .X86_64) {
        out[0] = 0xba;
        put(out, 1, u32, try fit(u32, entry)); // mov edx, callback
        out[5] = 0xe9;
        try apply(m, 2, out[6..], pc + 6, start, -4);
    } else {
        put(out, 0, u32, 0x58000042); // ldr x2, literal
        put(out, 4, u32, 0x14000000);
        try apply(m, 282, out[4..], pc + 4, start, 0);
        put(out, 8, u64, entry);
    }
}
