//! Little-endian ELF. ELF64 carries explicit RELA addends. i386 and ARM
//! EABI use REL, with the architectural PC bias encoded at the site.
const std = @import("std");
const elf = std.elf;
const Target = @import("link_target.zig").Target;
const common = @import("native_obj_layout.zig");
const Buffer = common.Buffer;
const section_names = "\x00.text\x00.rel.text\x00.rela.text\x00.symtab\x00.strtab\x00.shstrtab\x00.note.GNU-stack\x00.ARM.attributes\x00.rodata\x00";

fn section(comptime S: type, comptime name: []const u8, kind: u32, flags: u32, off: u32, size: u32, alignment: u32) S {
    var s = std.mem.zeroes(S);
    s.sh_name = comptime std.mem.indexOf(u8, section_names, name ++ "\x00").?;
    s.sh_type = kind;
    s.sh_flags = flags;
    s.sh_offset = off;
    s.sh_size = size;
    s.sh_addralign = alignment;
    return s;
}

pub fn emit(comptime wide: bool, out: *Buffer, t: Target, plan: common.Layout) !void {
    const H = if (wide) elf.Elf64_Ehdr else elf.Elf32_Ehdr;
    const S = if (wide) elf.Elf64_Shdr else elf.Elf32_Shdr;
    const Sym = if (wide) elf.Elf64_Sym else elf.Elf32_Sym;
    const Rel = if (wide) elf.Elf64_Rela else elf.Elf32_Rel;
    const word = if (wide) 8 else 4;
    const arm = t.arch == .arm;
    const mapping = (arm or t.arch == .aarch64) and plan.text_size != 0;
    const first: u32 = 1 + @as(u32, @intFromBool(mapping));
    const nsyms = try common.narrow(plan.symbols.len);
    if (nsyms > std.math.maxInt(u32) - first or (!wide and nsyms + first > 1 << 24)) return error.TooManySymbols;
    const machine: elf.EM = switch (t.arch) {
        .arm => .ARM,
        .aarch64 => .AARCH64,
        .x86 => .@"386",
        .x86_64 => .X86_64,
        else => unreachable,
    };

    _ = try out.reserve(@sizeOf(H));
    try out.pad(4);
    const textoff = try plan.appendText(out);
    try out.pad(word);
    const has_literals = plan.literals.len != 0;
    const dataoff = try out.append(plan.literals);
    try out.pad(word);
    const reloff = out.pos();
    for (plan.relocs) |r| {
        const sym = first + r.symbol;
        // i386 and x86_64 use the same PC32 / PLT32 type numbers.
        const x86_kind: u8 = if (plan.symbols[r.symbol].binding == .local) 2 else 4;
        if (wide) {
            const typ: u32 = if (t.arch == .aarch64)
                @intFromEnum(switch (r.kind) {
                    .page => elf.R_AARCH64.ADR_PREL_PG_HI21,
                    .page_offset => elf.R_AARCH64.ADD_ABS_LO12_NC,
                    .branch => if (r.call) elf.R_AARCH64.CALL26 else elf.R_AARCH64.JUMP26,
                    else => unreachable,
                })
            else
                x86_kind;
            try out.addRecord(Rel{ .r_offset = r.offset, .r_info = (@as(u64, sym) << 32) | typ, .r_addend = if (t.arch == .x86_64) -4 else 0 });
        } else {
            const pos = textoff + r.offset;
            if (arm) {
                const op = std.mem.readInt(u32, out.data.items[pos..][0..4], .little);
                out.put(u32, pos, op | 0x00fffffe); // PC = instruction + 8
            } else out.put(i32, pos, -4);
            const kind: u8 = if (!arm) x86_kind else if (r.call) 28 else 29; // R_ARM_CALL / R_ARM_JUMP24
            try out.addRecord(Rel{ .r_offset = r.offset, .r_info = (sym << 8) | kind });
        }
    }

    const relsize = out.pos() - reloff;
    const symoff = try out.reserve(try std.math.mul(usize, nsyms + first, @sizeOf(Sym)));
    const stroff = try out.reserve(1);
    if (mapping) {
        const name = try out.string(if (arm) "$a" else "$x");
        out.record(symoff + @sizeOf(Sym), Sym{ .st_name = name - stroff, .st_info = 0, .st_other = 0, .st_shndx = 1, .st_value = 0, .st_size = 0 });
    }
    for (plan.symbols, first..) |s, i| {
        const name = try out.string(s.name);
        out.record(symoff + i * @sizeOf(Sym), Sym{
            .st_name = name - stroff,
            .st_info = if (s.literal) 1 else if (s.binding == .local) 2 else 0x12, // local object or function
            .st_other = 0,
            .st_shndx = if (s.literal) 7 else @intFromBool(s.binding != .undef),
            .st_value = s.offset,
            .st_size = s.size,
        });
    }
    const strsize = out.pos() - stroff;
    const shstrings = try out.append(section_names);

    const attroff = out.pos();
    if (arm) {
        // AEABI file attributes for the encoder's ARMv7-A A32 instructions.
        // The float PCS for a relocatable file belongs here (AAELF32).
        _ = try out.append("A");
        const vendor = try out.reserve(4);
        _ = try out.string("aeabi");
        const file = try out.append("\x01");
        _ = try out.reserve(4);
        _ = try out.append(&.{ 6, 10, 7, 'A', 8, 1 }); // CPU_arch=v7, profile=A, ARM_ISA_use
        // VFP use is independent of the calling convention. Android
        // passes the raw words in core registers even for floating operations.
        for (plan.functions) |f| {
            if (f.arm_vfp) {
                _ = try out.append(&.{ 10, 4 }); // Tag_FP_arch = VFPv3-D16
                break;
            }
        }
        const hard = t.abi == .gnueabihf or t.abi == .musleabihf or t.abi == .eabihf;
        _ = try out.append(&.{ 28, @intFromBool(hard) }); // Tag_ABI_VFP_args
        out.put(u32, file + 1, out.pos() - file);
        out.put(u32, vendor, out.pos() - vendor);
    }
    const attrsize = out.pos() - attroff;
    try out.pad(word);
    const shoff = try out.reserve(@sizeOf(S)); // SHN_UNDEF
    try out.addRecord(section(S, ".text", elf.SHT_PROGBITS, elf.SHF_ALLOC | elf.SHF_EXECINSTR, textoff, plan.text_size, 4));
    var rel = section(S, if (wide) ".rela.text" else ".rel.text", if (wide) elf.SHT_RELA else elf.SHT_REL, elf.SHF_INFO_LINK, reloff, relsize, word);
    rel.sh_link = 3;
    rel.sh_info = 1;
    rel.sh_entsize = @sizeOf(Rel);
    try out.addRecord(rel);
    var syms = section(S, ".symtab", elf.SHT_SYMTAB, 0, symoff, stroff - symoff, word);
    syms.sh_link = 4;
    syms.sh_info = first + plan.locals;
    syms.sh_entsize = @sizeOf(Sym);
    try out.addRecord(syms);
    try out.addRecord(section(S, ".strtab", elf.SHT_STRTAB, 0, stroff, strsize, 1));
    try out.addRecord(section(S, ".shstrtab", elf.SHT_STRTAB, 0, shstrings, section_names.len, 1));
    try out.addRecord(section(S, ".note.GNU-stack", elf.SHT_PROGBITS, 0, shoff, 0, 1));
    if (arm) try out.addRecord(section(S, ".ARM.attributes", 0x70000003, 0, attroff, attrsize, 1));
    if (has_literals) try out.addRecord(section(S, ".rodata", elf.SHT_PROGBITS, elf.SHF_ALLOC, dataoff, try common.narrow(plan.literals.len), 8));

    var h = std.mem.zeroes(H);
    h.e_ident[0..7].* = (if (wide) "\x7fELF\x02\x01\x01" else "\x7fELF\x01\x01\x01").*;
    h.e_type = .REL;
    h.e_machine = machine;
    h.e_version = 1;
    h.e_flags = if (arm) 0x05000000 else 0;
    h.e_ehsize = @sizeOf(H);
    h.e_shoff = shoff;
    h.e_shentsize = @sizeOf(S);
    h.e_shnum = if (arm or has_literals) 8 else 7;
    h.e_shstrndx = 5;
    out.record(0, h);
}
