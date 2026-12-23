//! Thin Mach-O MH_OBJECT. Symbol-indexed branch relocations also identify
//! private functions, which retain N_SECT without N_EXT in the symbol table.
const std = @import("std");
const m = std.macho;
const Target = @import("link_target.zig").Target;
const common = @import("native_obj_layout.zig");

pub fn emit(out: *common.Buffer, t: Target, plan: common.Layout) !void {
    const intel = t.arch == .x86_64;
    const count: u32 = if (plan.literals.len != 0) 2 else 1;
    const segsize = @sizeOf(m.segment_command_64) + count * @sizeOf(m.section_64);
    const cmdsize = segsize + @sizeOf(m.build_version_command) + @sizeOf(m.symtab_command) + @sizeOf(m.dysymtab_command);
    const nsyms = try common.narrow(plan.symbols.len);
    try out.addRecord(m.mach_header_64{
        .cputype = if (intel) m.CPU_TYPE_X86_64 else m.CPU_TYPE_ARM64,
        .cpusubtype = if (intel) m.CPU_SUBTYPE_X86_64_ALL else m.CPU_SUBTYPE_ARM_ALL,
        .filetype = m.MH_OBJECT,
        .ncmds = 4,
        .sizeofcmds = cmdsize,
    });
    const seg = try out.reserve(segsize);
    const platform: m.PLATFORM = if (t.os == .macos) .MACOS else if (t.abi == .simulator) .IOSSIMULATOR else .IOS;
    try out.addRecord(m.build_version_command{
        .cmdsize = @sizeOf(m.build_version_command),
        .platform = platform,
        .minos = if (platform == .MACOS) 13 << 16 else 15 << 16,
        .sdk = 0,
        .ntools = 0,
    });
    const symcmd = try out.reserve(@sizeOf(m.symtab_command));
    try out.addRecord(m.dysymtab_command{
        .nlocalsym = plan.locals,
        .iextdefsym = plan.locals,
        .nextdefsym = plan.defined - plan.locals,
        .iundefsym = plan.defined,
        .nundefsym = nsyms - plan.defined,
    });

    const textoff = try plan.appendText(out);
    if (count == 2) try out.pad(8);
    const dataoff = try out.append(plan.literals);
    const datasize = out.pos() - textoff;
    try out.pad(4);
    const reloff = out.pos();
    var i = plan.relocs.len;
    while (i > 0) {
        i -= 1; // Mach-O relocations are ordered by decreasing address.
        const r = plan.relocs[i];
        if (r.offset > std.math.maxInt(i32) or r.symbol >= 1 << 24) return error.MachORelocationOverflow;
        const pos = try out.reserve(8);
        out.put(u32, pos, r.offset);
        // Extern, length=2. Only the low page offset is absolute.
        const flags: u32 = switch (r.kind) {
            .branch => 0x2d000000, // BRANCH / BRANCH26
            .relative => 0x1d000000, // X86_64_RELOC_SIGNED
            .page => 0x3d000000, // ARM64_RELOC_PAGE21
            .page_offset => 0x4c000000, // ARM64_RELOC_PAGEOFF12
            .address => unreachable,
        };
        out.put(u32, pos + 4, flags | r.symbol);
    }
    out.record(seg, m.segment_command_64{
        .cmdsize = segsize,
        .segname = @splat(0),
        .vmsize = datasize,
        .filesize = datasize,
        .fileoff = textoff,
        .nsects = count,
        .maxprot = .{ .READ = true, .WRITE = true, .EXEC = true },
        .initprot = .{ .READ = true, .WRITE = true, .EXEC = true },
    });
    out.record(seg + @sizeOf(m.segment_command_64), m.section_64{
        .segname = "__TEXT".* ++ .{0} ** 10,
        .sectname = "__text".* ++ .{0} ** 10,
        .offset = textoff,
        .size = plan.text_size,
        .@"align" = 2,
        .reloff = if (plan.relocs.len != 0) reloff else 0,
        .nreloc = try common.narrow(plan.relocs.len),
        .flags = m.S_ATTR_PURE_INSTRUCTIONS | m.S_ATTR_SOME_INSTRUCTIONS,
    });
    if (count == 2) out.record(seg + @sizeOf(m.segment_command_64) + @sizeOf(m.section_64), m.section_64{
        .segname = "__TEXT".* ++ .{0} ** 10,
        .sectname = "__const".* ++ .{0} ** 9,
        .addr = dataoff - textoff,
        .offset = dataoff,
        .size = plan.literals.len,
        .@"align" = 3,
    });

    try out.pad(8);
    const symoff = try out.reserve(try std.math.mul(usize, nsyms, 16));
    const stroff = try out.reserve(1);
    for (plan.symbols, 0..) |s, idx| {
        const name = try out.append("_");
        _ = try out.string(s.name);
        const pos = symoff + idx * 16;
        out.put(u32, pos, name - stroff);
        out.data.items[pos + 4] = switch (s.binding) {
            .local => m.N_SECT,
            .public => m.N_SECT | m.N_EXT,
            .undef => m.N_EXT,
        };
        out.data.items[pos + 5] = if (s.literal) 2 else @intFromBool(s.binding != .undef);
        out.put(u64, pos + 8, if (s.literal) dataoff - textoff + s.offset else s.offset);
    }
    try out.pad(8);
    out.record(symcmd, m.symtab_command{ .symoff = symoff, .nsyms = nsyms, .stroff = stroff, .strsize = out.pos() - stroff });
}
