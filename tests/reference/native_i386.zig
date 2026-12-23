//! Android i386 SysV cdecl. Arguments are consecutive 8-byte stack values,
//! SP is 16-byte aligned before a call, and EDX:EAX carries the result.
//! Imported calls in a DSO rely on android_link_reloc's PC-relative PLT stub.
//! A conventional i386 PIC PLT would also need a GOTPC relocation to set EBX.
const std = @import("std");
const ir = @import("native_ir.zig");
const Emitter = @import("native_cpu32.zig").Emitter;

const probe_interval = @import("native_cpu32.zig").probe_interval;

pub fn frameSize(slots: u32, args: u32) !u32 {
    // Entry SP + 4 is aligned. The saved EBP consumes a second word.
    const bytes = 8 * (@as(u64, slots) + args);
    const aligned = std.mem.alignForward(u64, bytes + 8, 16) - 8;
    if (aligned > std.math.maxInt(i32)) return error.FrameTooLarge;
    return @intCast(aligned);
}

fn local(slot: u32) i32 {
    return -@as(i32, @intCast((slot + 1) * 8));
}

const Reg = enum(u3) { eax, ecx, edx, mul_unsigned = 4 };

// ModR/M with EBP + disp32. The reg field can be a register or an opcode extension.
fn mem(e: *Emitter, opcode: []const u8, reg: Reg, disp: i32) !void {
    try e.emit(opcode);
    try e.emit(&.{0x85 | (@as(u8, @intFromEnum(reg)) << 3)});
    try e.word(@bitCast(disp));
}

fn load(e: *Emitter, disp: i32) !void {
    try mem(e, &.{0x8b}, .eax, disp);
    try mem(e, &.{0x8b}, .edx, disp + 4);
}

fn store(e: *Emitter, slot: u32) !void {
    try mem(e, &.{0x89}, .eax, local(slot));
    try mem(e, &.{0x89}, .edx, local(slot) + 4);
}

fn probe(e: *Emitter, bytes: u32) !void {
    try e.emit(&.{ 0x81, 0xec }); // sub esp,bytes
    try e.word(bytes);
    try e.emit(&.{ 0x89, 0x0c, 0x24 }); // mov [esp],ecx
}

pub fn prologue(e: *Emitter, frame: u32, params: u32) !void {
    try e.emit(&.{ 0x55, 0x89, 0xe5 }); // push ebp; mov ebp,esp
    var tail = frame;
    if (frame > probe_interval) {
        try e.emit(&.{0xb9}); // mov ecx,pages
        try e.word(frame / probe_interval);
        try probe(e, probe_interval);
        try e.emit(&.{ 0x49, 0x75, 0xf4 }); // dec ecx; jnz back to sub esp
        tail = frame % probe_interval;
    }
    if (tail != 0) try probe(e, tail);
    for (0..params) |n| {
        try load(e, @intCast(8 + n * 8));
        try store(e, @intCast(n));
    }
}

fn binary(e: *Emitter, i: ir.Inst) !void {
    const reverse = i.op == .gt or i.op == .le;
    try load(e, local(if (reverse) i.b else i.a));
    const rhs = local(if (reverse) i.a else i.b);
    switch (i.op) {
        .word_shl, .word_shr => {
            try mem(e, &.{0x8b}, .ecx, rhs);
            if (i.op == .word_shl) {
                try e.emit(&.{ 0x0f, 0xa5, 0xc2, 0xd3, 0xe0 }); // shld edx,eax,cl; shl eax,cl
                try e.emit(&.{ 0xf6, 0xc1, 0x20, 0x74, 0x04, 0x89, 0xc2, 0x31, 0xc0 });
            } else {
                try e.emit(&.{ 0x0f, 0xad, 0xd0, 0xd3, 0xea }); // shrd eax,edx,cl; shr edx,cl
                try e.emit(&.{ 0xf6, 0xc1, 0x20, 0x74, 0x04, 0x89, 0xd0, 0x31, 0xd2 });
            }
        },
        .mul => {
            // aHi*bLo + aLo*bHi supplies the high-word correction to MUL.
            try mem(e, &.{ 0x0f, 0xaf }, .edx, rhs);
            try mem(e, &.{0x8b}, .ecx, rhs + 4);
            try e.emit(&.{ 0x0f, 0xaf, 0xc8, 0x01, 0xd1 }); // imul ecx,eax; add ecx,edx
            try mem(e, &.{0xf7}, .mul_unsigned, rhs);
            try e.emit(&.{ 0x01, 0xca }); // add edx,ecx
        },
        .lt, .ge, .gt, .le, .eq, .ne, .ult, .uge => {
            if (i.op == .eq or i.op == .ne) {
                try mem(e, &.{0x33}, .eax, rhs);
                try mem(e, &.{0x33}, .edx, rhs + 4);
                try e.emit(&.{ 0x09, 0xd0 }); // or eax,edx
            } else {
                try mem(e, &.{0x3b}, .eax, rhs); // cmp
                try mem(e, &.{0x1b}, .edx, rhs + 4); // sbb
            }
            const cc: u8 = switch (i.op) {
                .eq => 0x94,
                .ne => 0x95,
                .ult => 0x92,
                .uge => 0x93,
                .lt, .gt => 0x9c,
                else => 0x9d,
            };
            try e.emit(&.{ 0x0f, cc, 0xc0, 0x0f, 0xb6, 0xc0, 0x31, 0xd2 }); // setcc al; movzx eax,al; xor edx,edx
        },
        .add, .sub, .bit_and, .bit_or, .bit_xor => {
            const op: [2]u8 = switch (i.op) {
                .add => .{ 0x03, 0x13 }, // add / adc
                .sub => .{ 0x2b, 0x1b }, // sub / sbb
                .bit_and => .{ 0x23, 0x23 },
                .bit_or => .{ 0x0b, 0x0b },
                .bit_xor => .{ 0x33, 0x33 },
                else => unreachable,
            };
            try mem(e, &.{op[0]}, .eax, rhs);
            try mem(e, &.{op[1]}, .edx, rhs + 4);
        },
        else => unreachable,
    }
    try store(e, i.dst);
}

fn floating(e: *Emitter, i: ir.Inst, fp: ir.FloatOp) !void {
    // MOVQ uses the same ModR/M indices for xmm0/xmm1 as eax/ecx.
    try mem(e, &.{ 0xf3, 0x0f, 0x7e }, .eax, local(i.a));
    if (fp.kind != .convert) try mem(e, &.{ 0xf3, 0x0f, 0x7e }, .ecx, local(i.b));
    switch (try @import("native_sse.zig").scalar(e, fp)) {
        .xmm0 => try mem(e, &.{ 0x66, 0x0f, 0xd6 }, .eax, local(i.dst)), // movq [dst],xmm0
        .eax => {
            try e.emit(&.{ 0x31, 0xd2 }); // xor edx,edx
            try store(e, i.dst);
        },
    }
}

pub fn instruction(e: *Emitter, i: ir.Inst) !void {
    switch (i.op) {
        .can_zero_block => {
            try e.emit(&.{ 0x31, 0xc0, 0x31, 0xd2 });
            try store(e, i.dst);
        },
        .zero_block => try e.emit(&.{ 0x0f, 0x0b }),
        .imm => {
            const value: u64 = @bitCast(i.value);
            try e.emit(&.{0xb8});
            try e.word(@truncate(value));
            try e.emit(&.{0xba});
            try e.word(@truncate(value >> 32));
            try store(e, i.dst);
        },
        .move_block32, .move_block, .stream_block, .fill_block16, .fill_block32, .fill_block, .stream_fill_block, .equal_block, .equal16, .first_different_word => {
            try mem(e, &.{0x8b}, .eax, local(i.a));
            try mem(e, &.{0x8b}, .ecx, local(i.b));
            try @import("native_x86_block.zig").emit(e, i.op);
            try e.emit(&.{ 0x31, 0xd2 });
            try store(e, i.dst);
        },
        .clz => {
            try load(e, local(i.a));
            try e.emit(&.{ 0xb9, 0x7f, 0, 0, 0 }); // mov ecx,127
            try e.emit(&.{ 0x0f, 0xbd, 0xc0, 0x0f, 0x44, 0xc1 }); // bsr eax,eax; cmovz eax,ecx
            try e.emit(&.{ 0x0f, 0xbd, 0xd2, 0x8d, 0x52, 0x20 }); // bsr edx,edx; lea edx,[edx+32]
            try e.emit(&.{ 0x0f, 0x45, 0xc2, 0x83, 0xf0, 0x3f, 0x31, 0xd2 });
            try store(e, i.dst);
        },
        .ctz => {
            try load(e, local(i.a));
            try e.emit(&.{ 0xb9, 0x20, 0, 0, 0 }); // mov ecx,32
            try e.emit(&.{ 0x0f, 0xbc, 0xd2, 0x0f, 0x44, 0xd1 }); // bsf edx,edx; cmovz edx,ecx
            try e.emit(&.{ 0x01, 0xca }); // add edx,ecx
            try e.emit(&.{ 0x0f, 0xbc, 0xc0, 0x0f, 0x44, 0xc2 }); // bsf eax,eax; cmovz eax,edx
            try e.emit(&.{ 0x31, 0xd2 });
            try store(e, i.dst);
        },
        .load16, .store16, .load32, .store32 => {
            try mem(e, &.{0x8b}, .eax, local(i.a));
            if (i.op.unary()) {
                try e.emit(if (i.op == .load16) &.{ 0x0f, 0xb7, 0x00 } else &.{ 0x8b, 0x00 });
            } else {
                try mem(e, &.{0x8b}, .ecx, local(i.b));
                if (i.op == .store16) try e.emit(&.{0x66}); // 16-bit operand
                try e.emit(&.{ 0x89, 0x08, 0x31, 0xc0 });
            }
            try e.emit(&.{ 0x31, 0xd2 });
            try store(e, i.dst);
        },
        .load_word => {
            try load(e, local(i.a));
            try e.emit(&.{ 0x8b, 0x50, 0x04, 0x8b, 0x00 }); // mov edx,[eax+4]; mov eax,[eax]
            try store(e, i.dst);
        },
        .store_word => {
            try mem(e, &.{0x8b}, .ecx, local(i.a));
            try load(e, local(i.b));
            try e.emit(&.{ 0x89, 0x01, 0x89, 0x51, 0x04 }); // mov [ecx],eax; mov [ecx+4],edx
            try e.emit(&.{ 0x31, 0xc0, 0x31, 0xd2 });
            try store(e, i.dst);
        },
        .load_byte, .store_byte => {
            try load(e, local(i.a));
            if (i.op == .load_byte) {
                try e.emit(&.{ 0x0f, 0xb6, 0x00 });
            } else {
                try mem(e, &.{0x8b}, .ecx, local(i.b));
                try e.emit(&.{ 0x88, 0x08, 0x31, 0xc0 });
            }
            try e.emit(&.{ 0x31, 0xd2 });
            try store(e, i.dst);
        },
        .copy => {
            try load(e, local(i.a));
            try store(e, i.dst);
        },
        .jump, .jump_zero => {
            if (i.op == .jump_zero) {
                try load(e, local(i.a));
                try e.emit(&.{ 0x09, 0xd0, 0x0f, 0x84 }); // or eax,edx; jz
            } else try e.emit(&.{0xe9});
            try e.branch(i.target);
            try e.word(0);
        },
        .literal, .literal_table => return error.UnsupportedLiteralTarget,
        .atomic => return error.UnsupportedAtomicTarget,
        .addr => {
            try e.address(.x86, i.symbol);
            try store(e, i.dst);
        },
        .call, .indirect => {
            for (i.args, 0..) |slot, n| {
                try load(e, local(slot));
                try e.emit(&.{ 0x89, 0x84, 0x24 }); // mov [esp+disp32],eax
                try e.word(@intCast(n * 8));
                try e.emit(&.{ 0x89, 0x94, 0x24 }); // mov [esp+disp32],edx
                try e.word(@intCast(n * 8 + 4));
            }
            if (i.op == .indirect) {
                try mem(e, &.{0xff}, .edx, local(i.a)); // FF /2: call dword ptr [ebp+disp32]
            } else {
                try e.emit(&.{0xe8});
                try e.call(i.symbol);
                try e.word(0);
            }
            if (i.has_value) try store(e, i.dst);
        },
        .ret => {
            if (i.has_value) try load(e, local(i.a));
            try e.emit(&.{ 0xc9, 0xc3 }); // leave; ret
        },
        else => if (i.op.floating()) |fp| try floating(e, i, fp) else try binary(e, i),
    }
}

pub fn patch(code: []u8, offset: u32, target: u32) !void {
    const delta = @as(i64, target) - offset - 4;
    const rel = std.math.cast(i32, delta) orelse return error.BranchOutOfRange;
    std.mem.writeInt(i32, code[offset..][0..4], rel, .little);
}
