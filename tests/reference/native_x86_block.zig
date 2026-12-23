//! The 32-bit Android and both x86-64 ABIs have SSE2 and volatile xmm0-4.
//! Arguments are in (e/r)ax and (e/r)cx. All memory operands are unaligned.
const Op = @import("native_ir.zig").Op;

pub fn equal(buf: anytype, op: Op, flags_only: bool) !void {
    const chunks = op.blockBytes() / 16;
    for (0..chunks) |i| {
        const d: u8 = @intCast(i * 16);
        const row: u8 = @intCast(i * 8);
        try buf.emit(&.{ 0xf3, 0x0f, 0x6f, 0x40 + row, d });
        try buf.emit(&.{ 0xf3, 0x0f, 0x6f, 0x61, d });
        const cmp: u8 = if (op == .first_different_word) 0x76 else 0x74;
        try buf.emit(&.{ 0x66, 0x0f, cmp, 0xc4 + row }); // pcmpeqd/pcmpeqb xmm[i],xmm4
    }
    if (op == .first_different_word) {
        // Narrow the sixteen 0/-1 dwords in address order. The sentinel
        // at bit 16 keeps BSF defined when every comparison succeeded.
        try buf.emit(&.{ 0x66, 0x0f, 0x6b, 0xc1 }); // packssdw xmm0,xmm1
        try buf.emit(&.{ 0x66, 0x0f, 0x6b, 0xd3 }); // packssdw xmm2,xmm3
        try buf.emit(&.{ 0x66, 0x0f, 0x63, 0xc2 }); // packsswb xmm0,xmm2
        try buf.emit(&.{ 0x66, 0x0f, 0xd7, 0xc0 }); // pmovmskb eax,xmm0
        try buf.emit(&.{ 0x35, 0xff, 0xff, 0x01, 0x00 }); // xor eax,0x1ffff
        try buf.emit(&.{ 0x0f, 0xbc, 0xc0 }); // bsf eax,eax
        try buf.emit(&.{ 0x83, 0xe0, 0x1e, 0xc1, 0xe0, 2 }); // and eax,30; shl eax,2
        return;
    }
    if (chunks == 4) {
        try buf.emit(&.{ 0x66, 0x0f, 0xdb, 0xc1 }); // pand xmm0,xmm1
        try buf.emit(&.{ 0x66, 0x0f, 0xdb, 0xd3 }); // pand xmm2,xmm3
        try buf.emit(&.{ 0x66, 0x0f, 0xdb, 0xc2 }); // pand xmm0,xmm2
    }
    try buf.emit(&.{ 0x66, 0x0f, 0xd7, 0xc0 }); // pmovmskb eax,xmm0
    try buf.emit(&.{ 0x3d, 0xff, 0xff, 0, 0 }); // cmp eax,0xffff
    if (!flags_only) try buf.emit(&.{ 0x0f, 0x94, 0xc0, 0x0f, 0xb6, 0xc0 });
}

pub fn emit(buf: anytype, op: Op) !void {
    if (op == .equal_block or op == .equal16 or op == .first_different_word) return equal(buf, op, false);
    return write(buf, op, true);
}

pub fn write(buf: anytype, op: Op, used: bool) !void {
    const chunks = op.blockBytes() / 16;
    if (op.isFill()) {
        try buf.emit(&.{ 0x66, 0x0f, 0x6e, 0xc1 }); // movd xmm0,ecx
        try buf.emit(&.{ 0x66, 0x0f, 0x60, 0xc0 }); // punpcklbw xmm0,xmm0
        try buf.emit(&.{ 0x66, 0x0f, 0x61, 0xc0 }); // punpcklwd xmm0,xmm0
        try buf.emit(&.{ 0x66, 0x0f, 0x70, 0xc0, 0 }); // pshufd xmm0,xmm0,0
    } else {
        for (0..chunks) |i| {
            try buf.emit(&.{ 0xf3, 0x0f, 0x6f, @intCast(0x41 + i * 8), @intCast(i * 16) });
        }
    }
    for (0..chunks) |i| {
        const source = if (op.isFill()) 0 else i;
        try buf.emit(&.{ 0xf3, 0x0f, 0x7f, @intCast(0x40 + source * 8), @intCast(i * 16) });
    }
    if (used) try buf.emit(&.{ 0x31, 0xc0 }); // xor eax,eax
}
