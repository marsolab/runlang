//! ARMv7-A A32, little-endian AAPCS32. r0:r1 and r2:r3 pass two i64s.
//! Additional pairs start at the caller's SP. r12 is call-clobbered scratch.
const std = @import("std");
const ir = @import("native_ir.zig");
const Emitter = @import("native_cpu32.zig").Emitter;

const probe_interval = @import("native_cpu32.zig").probe_interval;

pub fn frameSize(slots: u32, args: u32) !u32 {
    const bytes = 8 * (@as(u64, slots) + (args -| 2));
    if (bytes > std.math.maxInt(i32)) return error.FrameTooLarge;
    return @intCast(bytes);
}

fn movHalf(e: *Emitter, base: u32, rd: u4, half: u32) !void {
    try e.word(base | (@as(u32, rd) << 12) | ((half & 0xf000) << 4) | (half & 0xfff));
}

fn movImmediate(e: *Emitter, rd: u4, bits: u32) !void {
    try movHalf(e, 0xe3000000, rd, bits);
    if (bits >> 16 != 0) try movHalf(e, 0xe3400000, rd, bits >> 16);
}

fn memory(e: *Emitter, load: bool, reg: u4, base: u4, disp: i32) !void {
    const magnitude = @abs(disp);
    if (magnitude > 4095) return error.OffsetOutOfRange;
    try e.word(0xe5000000 | (@as(u32, @intFromBool(disp >= 0)) << 23) |
        (@as(u32, @intFromBool(load)) << 20) | (@as(u32, base) << 16) |
        (@as(u32, reg) << 12) | magnitude);
}

fn pair(e: *Emitter, load: bool, first: u4, base: u4, disp: i32) !void {
    if (disp >= -4095 and disp <= 4095 - 4) {
        try memory(e, load, first, base, disp);
        try memory(e, load, first + 1, base, disp + 4);
    } else {
        // Both words share the address in IP. Data registers remain available
        // for the other operand or the first two AAPCS argument pairs.
        try movImmediate(e, 12, @abs(disp));
        const op: u32 = if (disp < 0) 0xe040c00c else 0xe080c00c;
        try e.word(op | (@as(u32, base) << 16)); // sub/add ip,base,ip
        try memory(e, load, first, 12, 0);
        try memory(e, load, first + 1, 12, 4);
    }
}

fn slotPair(e: *Emitter, load: bool, first: u4, slot: u32) !void {
    try pair(e, load, first, 11, -@as(i32, @intCast((slot + 1) * 8)));
}

pub fn prologue(e: *Emitter, frame: u32, params: u32) !void {
    try e.word(0xe92d4800); // push {fp,lr}
    try e.word(0xe1a0b00d); // mov fp,sp
    var tail = frame;
    if (frame > probe_interval) {
        // Only IP is scratch until all incoming arguments have been saved.
        try movImmediate(e, 12, frame / probe_interval);
        try e.word(0xe24dda01); // sub sp,sp,#4096
        try memory(e, false, 12, 13, 0); // str ip,[sp]
        try e.word(0xe25cc001); // subs ip,ip,#1
        try e.word(0x1afffffb); // bne back to sub sp
        tail = frame % probe_interval;
    }
    if (tail != 0) {
        try movHalf(e, 0xe3000000, 12, tail);
        try e.word(0xe04dd00c); // sub sp,sp,ip
        try memory(e, false, 12, 13, 0);
    }
    for (0..params) |index| {
        const n: u32 = @intCast(index);
        const reg: u4 = if (n == 1) 2 else 0;
        if (n >= 2) try pair(e, true, reg, 11, @intCast(8 + (n - 2) * 8));
        try slotPair(e, false, reg, n);
    }
}

fn binary(e: *Emitter, i: ir.Inst) !void {
    try slotPair(e, true, 0, i.a);
    try slotPair(e, true, 2, i.b);
    switch (i.op) {
        .add => {
            try e.word(0xe0900002); // adds r0,r0,r2
            try e.word(0xe0a11003); // adc r1,r1,r3
        },
        .sub => {
            try e.word(0xe0500002);
            try e.word(0xe0c11003);
        },
        .mul => {
            try e.word(0xe0010192); // mul r1,r2,r1
            try e.word(0xe0211390); // mla r1,r0,r3,r1
            try e.word(0xe0830290); // umull r0,r3,r0,r2
            try e.word(0xe0811003); // add r1,r1,r3
        },
        .word_shl, .word_shr => {
            // ARM register shifts by 32 or more produce zero, so exactly
            // one of the two cross-word contributions can be nonzero.
            const left = i.op == .word_shl;
            try e.word(0xe202203f); // and r2,r2,#63
            try e.word(0xe2623020); // rsb r3,r2,#32
            try e.word(if (left) 0xe1a01211 else 0xe1a00230); // lsl high or lsr low
            try e.word(if (left) 0xe1811330 else 0xe1800311);
            try e.word(0xe2423020); // sub r3,r2,#32
            try e.word(if (left) 0xe1811310 else 0xe1800331);
            try e.word(if (left) 0xe1a00210 else 0xe1a01231); // lsl low or lsr high
        },
        .bit_and, .bit_or, .bit_xor => {
            const op: u32 = switch (i.op) {
                .bit_and => 0xe0000000,
                .bit_or => 0xe1800000,
                else => 0xe0200000,
            };
            try e.word(op | 0x00002);
            try e.word(op | 0x11003);
        },
        .eq, .ne, .ult, .uge, .lt, .le, .gt, .ge => {
            // cmp/cmp(eq) for equality, or low unsigned borrow into a signed
            // high-word subtraction. Use LT/GE on the resulting N,V flags.
            if (i.op == .eq or i.op == .ne) {
                try e.word(0xe1510003); // cmp r1,r3
                try e.word(0x01500002); // cmpeq r0,r2
            } else if (i.op == .gt or i.op == .le) {
                try e.word(0xe1520000); // cmp r2,r0
                try e.word(0xe0d3c001); // sbcs ip,r3,r1
            } else {
                try e.word(0xe1500002); // cmp r0,r2
                try e.word(0xe0d1c003); // sbcs ip,r1,r3
            }
            const cond: u32 = switch (i.op) {
                .eq => 0,
                .ne => 1,
                .ult => 3,
                .uge => 2,
                .lt, .gt => 11,
                else => 10,
            };
            try e.word(0xe3a00000); // mov r0,#0
            try e.word(0xe3a01000); // mov r1,#0
            try e.word((cond << 28) | 0x03a00001);
        },
        else => unreachable,
    }
    try slotPair(e, false, 0, i.dst);
}

// The Android softfp ABI carries values in general registers. VFP arithmetic
// uses d0 and d1, whose low halves are s0 and s2 in the single precision form.
fn floating(e: *Emitter, i: ir.Inst, fp: ir.FloatOp) !void {
    e.arm_vfp = true;
    try slotPair(e, true, 0, i.a);
    try e.word(0xec410b10); // vmov d0,r0,r1
    if (fp.kind == .convert) {
        try e.word(if (fp.single) 0xeeb70ac0 else 0xeeb70bc0); // vcvt d0,s0 or s0,d0
    } else {
        try slotPair(e, true, 2, i.b);
        try e.word(0xec432b11); // vmov d1,r2,r3
        const precision: u32 = if (fp.single) 0 else 0x100;
        const opcode: u32 = switch (fp.kind) {
            .add => 0xee300a01,
            .sub => 0xee300a41,
            .mul => 0xee200a01,
            .div => 0xee800a01,
            else => {
                try e.word(0xeeb40a41 | precision); // vcmp s0,s2 or d0,d1
                try e.word(0xeef1fa10); // vmrs APSR_nzcv,fpscr
                try e.word(0xe3a00000); // mov r0,#0
                try e.word(0xe3a01000); // mov r1,#0
                try e.word((fp.armCondition() << 28) | 0x03a00001); // movcc r0,#1
                return slotPair(e, false, 0, i.dst);
            },
        };
        try e.word(opcode | precision);
    }
    if (fp.singleResult()) {
        try e.word(0xee100a10); // vmov r0,s0
        try e.word(0xe3a01000); // mov r1,#0
    } else try e.word(0xec510b10); // vmov r0,r1,d0
    try slotPair(e, false, 0, i.dst);
}

pub fn instruction(e: *Emitter, i: ir.Inst) !void {
    switch (i.op) {
        .imm => {
            const value: u64 = @bitCast(i.value);
            for (0..2) |half| {
                const bits: u32 = @truncate(value >> @intCast(half * 32));
                try movImmediate(e, @intCast(half), bits);
            }
            try slotPair(e, false, 0, i.dst);
        },
        .can_zero_block => {
            try movImmediate(e, 0, 0);
            try movImmediate(e, 1, 0);
            try slotPair(e, false, 0, i.dst);
        },
        .zero_block => try e.word(0xe7f000f0), // udf
        .clz, .ctz => {
            try slotPair(e, true, 0, i.a);
            if (i.op == .ctz) {
                try e.word(0xe6ff2f30); // rbit r2,r0
                try e.word(0xe6ff3f31); // rbit r3,r1
                try e.word(0xe16f2f12); // clz r2,r2
                try e.word(0xe16f3f13); // clz r3,r3
            } else {
                try e.word(0xe16f2f11); // clz r2,r1
                try e.word(0xe16f3f10); // clz r3,r0
            }
            try e.word(0xe2833020); // add r3,r3,#32
            try e.word(if (i.op == .ctz) 0xe3500000 else 0xe3510000);
            try e.word(0x01a00003); // moveq r0,r3
            try e.word(0x11a00002); // movne r0,r2
            try e.word(0xe3a01000);
            try slotPair(e, false, 0, i.dst);
        },
        // Use single-register accesses for unaligned ARMv7 Android data.
        // LDRD/STRD would require alignment to a four-byte boundary.
        .load16, .store16, .load32, .store32 => {
            try slotPair(e, true, 0, i.a);
            if (i.op.unary()) {
                try e.word(if (i.op == .load16) 0xe1d000b0 else 0xe5900000); // ldrh/ldr r0,[r0]
            } else {
                try slotPair(e, true, 2, i.b);
                try e.word(if (i.op == .store16) 0xe1c020b0 else 0xe5802000); // strh/str r2,[r0]
                try e.word(0xe3a00000);
            }
            try e.word(0xe3a01000);
            try slotPair(e, false, 0, i.dst);
        },
        .move_block32, .move_block, .stream_block, .fill_block16, .fill_block32, .fill_block, .stream_fill_block, .equal_block, .equal16, .first_different_word => {
            try slotPair(e, true, 0, i.a);
            try slotPair(e, true, 2, i.b);
            // ARMv7-A with VFP need not have NEON. Use unaligned word
            // accesses and snapshot on the stack for overlapping moves.
            const size = i.op.blockBytes();
            if (i.op == .move_block32 or i.op == .move_block or i.op == .stream_block) {
                try e.word(0xe24dd000 | size); // sub sp,sp,#size
                for (0..size / 4) |n| {
                    const off: u32 = @intCast(4 * n);
                    try e.word(0xe5923000 | off); // ldr r3,[r2,#off]
                    try e.word(0xe58d3000 | off); // str r3,[sp,#off]
                }
                for (0..size / 4) |n| {
                    const off: u32 = @intCast(4 * n);
                    try e.word(0xe59d3000 | off); // ldr r3,[sp,#off]
                    try e.word(0xe5803000 | off); // str r3,[r0,#off]
                }
                try e.word(0xe28dd000 | size); // add sp,sp,#size
                try e.word(0xe3a00000);
            } else if (i.op == .first_different_word) {
                // Only the low address in each register pair is needed
                // here. Visit high words first so the first difference wins.
                try e.word(0xe3a01040); // mov r1,#64
                for (0..16) |n| {
                    const off: u32 = @intCast(60 - 4 * n);
                    try e.word(0xe5903000 | off); // ldr r3,[r0,#off]
                    try e.word(0xe592c000 | off); // ldr ip,[r2,#off]
                    try e.word(0xe153000c); // cmp r3,ip
                    try e.word(0x13a01000 | (off & 56)); // movne r1,#lane
                }
                try e.word(0xe1a00001); // mov r0,r1
            } else if (i.op.isFill()) {
                try e.word(0xe6ef2072); // uxtb r2,r2
                try e.word(0xe1822402); // orr r2,r2,r2,lsl #8
                try e.word(0xe1822802); // orr r2,r2,r2,lsl #16
                for (0..size / 4) |n| try e.word(0xe5802000 | @as(u32, @intCast(4 * n)));
                try e.word(0xe3a00000);
            } else {
                try e.word(0xe3a01000); // mov r1,#0
                const words = size / 4;
                for (0..words) |n| {
                    const off: u32 = @intCast(4 * n);
                    try e.word(0xe5903000 | off); // ldr r3,[r0,#off]
                    try e.word(0xe592c000 | off); // ldr ip,[r2,#off]
                    try e.word(0xe023300c); // eor r3,r3,ip
                    try e.word(0xe1811003); // orr r1,r1,r3
                }
                try e.word(0xe3510000); // cmp r1,#0
                try e.word(0x03a00001); // moveq r0,#1
                try e.word(0x13a00000); // movne r0,#0
            }
            try e.word(0xe3a01000);
            try slotPair(e, false, 0, i.dst);
        },
        .load_word => {
            try slotPair(e, true, 0, i.a);
            try e.word(0xe5901004); // ldr r1,[r0,#4]
            try e.word(0xe5900000); // ldr r0,[r0]
            try slotPair(e, false, 0, i.dst);
        },
        .store_word => {
            try slotPair(e, true, 0, i.a);
            try slotPair(e, true, 2, i.b);
            try e.word(0xe5802000); // str r2,[r0]
            try e.word(0xe5803004); // str r3,[r0,#4]
            try e.word(0xe3a00000);
            try e.word(0xe3a01000);
            try slotPair(e, false, 0, i.dst);
        },
        .load_byte, .store_byte => {
            try slotPair(e, true, 0, i.a);
            if (i.op == .load_byte) {
                try e.word(0xe5d00000); // ldrb r0,[r0]
            } else {
                try slotPair(e, true, 2, i.b);
                try e.word(0xe5c02000); // strb r2,[r0]
                try e.word(0xe3a00000);
            }
            try e.word(0xe3a01000);
            try slotPair(e, false, 0, i.dst);
        },
        .copy => {
            try slotPair(e, true, 0, i.a);
            try slotPair(e, false, 0, i.dst);
        },
        .jump, .jump_zero => {
            if (i.op == .jump_zero) {
                try slotPair(e, true, 0, i.a);
                try e.word(0xe190c001); // orrs ip,r0,r1
            }
            try e.branch(i.target);
            try e.word(if (i.op == .jump) 0xea000000 else 0x0a000000);
        },
        .literal, .literal_table => return error.UnsupportedLiteralTarget,
        .atomic => return error.UnsupportedAtomicTarget,
        .addr => {
            try e.address(.arm, i.symbol);
            try slotPair(e, false, 0, i.dst);
        },
        .call, .indirect => {
            // Populate stack arguments first, leaving both register pairs free.
            for (2..@max(2, i.args.len)) |n| {
                try slotPair(e, true, 0, i.args[n]);
                try pair(e, false, 0, 13, @intCast((n - 2) * 8));
            }
            if (i.args.len >= 1) try slotPair(e, true, 0, i.args[0]);
            if (i.args.len >= 2) try slotPair(e, true, 2, i.args[1]);
            if (i.op == .indirect) {
                // Only IP is free after loading the two register arguments.
                const disp = (i.a + 1) * 8;
                if (disp <= 4095) {
                    try memory(e, true, 12, 11, -@as(i32, @intCast(disp)));
                } else {
                    try movImmediate(e, 12, disp);
                    try e.word(0xe71bc00c); // ldr ip,[fp,-ip]
                }
                try e.word(0xe12fff3c); // blx ip
            } else {
                try e.call(i.symbol);
                try e.word(0xeb000000); // BL immediate zero, object writer supplies addend.
            }
            if (i.has_value) try slotPair(e, false, 0, i.dst);
        },
        .ret => {
            if (i.has_value) try slotPair(e, true, 0, i.a);
            try e.word(0xe1a0d00b); // mov sp,fp
            try e.word(0xe8bd8800); // pop {fp,pc}, interworking return
        },
        else => if (i.op.floating()) |fp| try floating(e, i, fp) else try binary(e, i),
    }
}

pub fn patch(code: []u8, offset: u32, target: u32) !void {
    const delta = @as(i64, target) - offset - 8;
    const words = @divExact(delta, 4);
    const rel = std.math.cast(i24, words) orelse return error.BranchOutOfRange;
    std.mem.writeInt(u24, code[offset..][0..3], @bitCast(rel), .little);
}
