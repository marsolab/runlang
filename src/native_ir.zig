//! Scalar instruction selection contract. Each slot is a 64-bit word. IEEE
//! binary64 uses the entire slot and binary32 uses its low 32 bits (zero
//! extended on write). Calls and returns always use the integer word ABI.
//! Parameters occupy slots [0, params). Each branch names an instruction index.
pub const Op = enum {
    imm,
    copy,
    add,
    sub,
    mul,
    eq,
    ne,
    lt,
    le,
    gt,
    ge,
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
    call,
    indirect,
    ret,

    pub fn unary(op: Op) bool {
        return op == .copy or op == .ftos or op == .stof;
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
};
pub const Function = struct {
    name: []const u8,
    public: bool,
    params: u32,
    returns_value: bool,
    slots: u32,
    body: []const Inst,
};
pub const Reloc = struct {
    // Branch: x86 displacement field or Arm branch instruction.
    // Address: start of the PC-relative materialization sequence.
    kind: enum { branch, address } = .branch,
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
