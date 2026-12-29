//! Scalar instruction selection contract. Each slot is a 64-bit word. IEEE
//! binary64 uses the entire slot and binary32 uses its low 32 bits (zero
//! extended on write). Calls and returns always use the integer word ABI.
//! Parameters occupy slots [0, params). Each branch names an instruction index.
pub const Op = enum {
    imm,
    // A borrowed, immutable native string descriptor. The symbol field
    // carries its raw bytes, including embedded NULs.
    literal,
    // Address of 32-bit backwards offsets into the same read-only
    // section. Each entry of symbol is a u32 byte count then raw bytes.
    literal_table,
    copy,
    add,
    sub,
    mul,
    mul_high,
    eq,
    ne,
    ult,
    uge,
    lt,
    le,
    gt,
    ge,
    idiv,
    irem,
    udiv,
    urem,
    load_byte,
    store_byte,
    load_word,
    store_word,
    ctz,
    clz,
    // Logical shifts by the low six bits of the second operand.
    word_shl,
    word_shr,
    load16,
    store16,
    load32,
    store32,
    // Each move reads the whole block before its first store.
    move_block32,
    move_block,
    stream_block,
    fill_block16,
    fill_block32,
    fill_block,
    // Same bytes and alignment as fill_block. The cache hint is optional.
    stream_fill_block,
    can_zero_block,
    zero_block,
    equal_block,
    equal16,
    // First unequal eight-byte lane in a 64-byte block. Result is the
    // byte offset (0, 8, ..., 56), or 64 when the blocks are equal.
    first_different_word,
    bit_and,
    bit_or,
    bit_xor,
    fadd,
    fsub,
    fmul,
    fdiv,
    feq,
    fne,
    flt,
    fle,
    fgt,
    fge,
    ftos,
    sadd,
    ssub,
    smul,
    sdiv,
    seq,
    sne,
    slt,
    sle,
    sgt,
    sge,
    stof,
    jump,
    jump_zero,
    addr,
    // Sequentially consistent operation on one aligned 64-bit cell.
    atomic,
    call,
    indirect,
    ret,

    pub fn isFill(op: Op) bool {
        return op == .fill_block16 or op == .fill_block32 or op == .fill_block or op == .stream_fill_block;
    }

    pub fn blockBytes(op: Op) u32 {
        return switch (op) {
            .equal16, .fill_block16 => 16,
            .move_block32, .fill_block32 => 32,
            .move_block, .stream_block, .fill_block, .stream_fill_block, .equal_block, .first_different_word, .zero_block => 64,
            else => unreachable,
        };
    }

    pub fn unary(op: Op) bool {
        if (op == .can_zero_block or op == .zero_block) return true;
        return op == .clz or op == .ctz or op == .load_byte or op == .load16 or op == .load32 or op == .load_word or op == .copy or op == .ftos or op == .stof;
    }

    pub fn floating(op: Op) ?FloatOp {
        const kind: FloatOp.Kind = switch (op) {
            .fadd, .sadd => .add,
            .fsub, .ssub => .sub,
            .fmul, .smul => .mul,
            .fdiv, .sdiv => .div,
            .feq, .seq => .eq,
            .fne, .sne => .ne,
            .flt, .slt => .lt,
            .fle, .sle => .le,
            .fgt, .sgt => .gt,
            .fge, .sge => .ge,
            .ftos, .stof => .convert,
            else => return null,
        };
        return .{ .kind = kind, .single = switch (op) {
            .sadd, .ssub, .smul, .sdiv, .seq, .sne, .slt, .sle, .sgt, .sge, .stof => true,
            else => false,
        } };
    }
};

pub const FloatOp = struct {
    const Kind = enum { add, sub, mul, div, eq, ne, lt, le, gt, ge, convert };
    kind: Kind,
    single: bool, // source precision

    pub fn singleResult(fp: FloatOp) bool {
        return fp.single != (fp.kind == .convert);
    }

    // VFP and AArch64 both set NZCV=0011 on unordered operands.
    // LO and LS exclude unordered for < and <=. NE includes it.
    pub fn armCondition(fp: FloatOp) u32 {
        return switch (fp.kind) {
            .eq => 0,
            .ne => 1,
            .lt => 3,
            .le => 9,
            .gt => 12,
            .ge => 10,
            else => unreachable,
        };
    }
};

pub const Atomic = enum { load, store, add, swap, cas };

pub const Inst = struct {
    op: Op,
    dst: u32 = 0,
    a: u32 = 0,
    b: u32 = 0,
    value: i64 = 0,
    target: u32 = 0,
    symbol: []const u8 = "",
    args: []const u32 = &.{},
    // A void call or return does not access a result slot.
    has_value: bool = true,

    pub fn atomicOperation(self: Inst) !Atomic {
        const std = @import("std");
        const op = std.meta.stringToEnum(Atomic, self.symbol) orelse return error.InvalidAtomic;
        const arity: usize = switch (op) {
            .load => 1,
            .store, .add, .swap => 2,
            .cas => 3,
        };
        if (self.args.len != arity or self.has_value != (op != .store)) return error.InvalidAtomic;
        return op;
    }
};

// Split the unsigned product into 32-bit terms on hosts without a
// widening multiply. The two middle sums each fit in a word. Preserve
// both inputs until the last instruction in case the destination aliases.
pub const product_slots = 8;
pub fn highProduct(i: Inst, base: u32) [18]Inst {
    const mask = base;
    const shift = base + 1;
    const xl = base + 2;
    const xh = base + 3;
    const yl = base + 4;
    const yh = base + 5;
    const carry = base + 6;
    const cross = base + 7;
    return .{
        .{ .op = .imm, .dst = mask, .value = 0xffff_ffff },
        .{ .op = .imm, .dst = shift, .value = 32 },
        .{ .op = .bit_and, .dst = xl, .a = i.a, .b = mask },
        .{ .op = .word_shr, .dst = xh, .a = i.a, .b = shift },
        .{ .op = .bit_and, .dst = yl, .a = i.b, .b = mask },
        .{ .op = .word_shr, .dst = yh, .a = i.b, .b = shift },
        .{ .op = .mul, .dst = carry, .a = xl, .b = yl },
        .{ .op = .word_shr, .dst = carry, .a = carry, .b = shift },
        .{ .op = .mul, .dst = cross, .a = xh, .b = yl },
        .{ .op = .add, .dst = cross, .a = cross, .b = carry },
        .{ .op = .bit_and, .dst = carry, .a = cross, .b = mask },
        .{ .op = .word_shr, .dst = cross, .a = cross, .b = shift },
        .{ .op = .mul, .dst = xl, .a = xl, .b = yh },
        .{ .op = .add, .dst = carry, .a = carry, .b = xl },
        .{ .op = .word_shr, .dst = carry, .a = carry, .b = shift },
        .{ .op = .mul, .dst = xh, .a = xh, .b = yh },
        .{ .op = .add, .dst = xh, .a = xh, .b = carry },
        .{ .op = .add, .dst = i.dst, .a = xh, .b = cross },
    };
}

pub const Function = struct {
    name: []const u8,
    public: bool,
    params: u32,
    returns_value: bool,
    inline_hint: bool = false,
    slots: u32,
    body: []const Inst,
};
pub const Reloc = struct {
    // Branch: x86 displacement field or Arm branch instruction.
    // Address: start of the PC-relative materialization sequence.
    kind: enum { branch, address, literal, literal_table } = .branch,
    offset: u32,
    symbol: []const u8,
};
pub const Code = struct {
    name: []const u8,
    public: bool,
    bytes: []const u8,
    relocs: []const Reloc,
    arm_vfp: bool = false,
};
