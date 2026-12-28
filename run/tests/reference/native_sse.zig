//! SSE2 scalar operations shared by x86-64 and Android i386. Inputs reside
//! in xmm0 and xmm1. A 32-bit result in eax always occupies a zero-extended slot.
const FloatOp = @import("native_ir.zig").FloatOp;
const Result = enum { eax, xmm0 };

pub fn scalar(buf: anytype, fp: FloatOp) !Result {
    const prefix: u8 = if (fp.single) 0xf3 else 0xf2;
    const opcode: u8 = switch (fp.kind) {
        .add => 0x58,
        .sub => 0x5c,
        .mul => 0x59,
        .div => 0x5e,
        .convert => 0x5a, // cvtss2sd or cvtsd2ss
        else => {
            // CMPSS/CMPSD emit an all-bits mask. Reverse operands for >
            // and >= to keep NaNs unordered. Only NE accepts unordered.
            const reverse = fp.kind == .gt or fp.kind == .ge;
            const predicate: u8 = switch (fp.kind) {
                .eq => 0,
                .ne => 4,
                .lt, .gt => 1,
                .le, .ge => 2,
                else => unreachable,
            };
            try buf.emit(&.{ prefix, 0x0f, 0xc2, if (reverse) 0xc8 else 0xc1, predicate });
            try buf.emit(&.{ 0x66, 0x0f, 0x7e, if (reverse) 0xc8 else 0xc0 }); // movd eax,xmm1 or xmm0
            try buf.emit(&.{ 0x83, 0xe0, 1 }); // and eax,1
            return .eax;
        },
    };
    try buf.emit(&.{ prefix, 0x0f, opcode, if (fp.kind == .convert) 0xc0 else 0xc1 });
    if (!fp.singleResult()) return .xmm0;
    try buf.emit(&.{ 0x66, 0x0f, 0x7e, 0xc0 }); // movd eax,xmm0
    return .eax;
}
