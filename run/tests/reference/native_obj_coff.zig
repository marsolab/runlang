//! Standard COFF, with IMAGE_REL_AMD64_REL32 or IMAGE_REL_ARM64_BRANCH26.
//! Both use a zero implicit addend for a call to a symbol's entry point.
const std = @import("std");
const coff = std.coff;
const Target = @import("link_target.zig").Target;
const common = @import("native_obj_layout.zig");

pub fn emit(out: *common.Buffer, t: Target, plan: common.Layout) !void {
    const intel = t.arch == .x86_64;
    // Extended counts require IMAGE_SCN_LNK_NRELOC_OVFL. The Run PE linker
    // currently rejects it, so diagnose at this format boundary.
    if (plan.relocs.len > 65535) return error.TooManyCoffRelocations;
    const count: u16 = if (plan.literals.len != 0) 2 else 1;
    _ = try out.reserve(@sizeOf(coff.Header) + count * @sizeOf(coff.SectionHeader));
    const textoff = try plan.appendText(out);
    if (count == 2) {
        var data = std.mem.zeroes(coff.SectionHeader);
        data.name = ".rdata".* ++ .{0} ** 2;
        data.size_of_raw_data = try common.narrow(plan.literals.len);
        try out.pad(8);
        data.pointer_to_raw_data = try out.append(plan.literals);
        data.flags = .{ .CNT_INITIALIZED_DATA = true, .MEM_READ = true };
        data.setAlignment(8);
        out.record(@sizeOf(coff.Header) + @sizeOf(coff.SectionHeader), data);
    }
    try out.pad(4);
    const reloff = out.pos();
    for (plan.relocs) |r| {
        const pos = try out.reserve(10);
        out.put(u32, pos, r.offset);
        out.put(u32, pos + 4, r.symbol);
        out.put(u16, pos + 8, if (intel) 4 else switch (r.kind) {
            .branch => 3, // BRANCH26
            .page => 4, // PAGEBASE_REL21
            .page_offset => 6, // PAGEOFFSET_12A
            else => unreachable,
        });
    }
    var section = std.mem.zeroes(coff.SectionHeader);
    section.name = ".text".* ++ .{0} ** 3;
    section.size_of_raw_data = plan.text_size;
    section.pointer_to_raw_data = textoff;
    section.pointer_to_relocations = if (plan.relocs.len != 0) reloff else 0;
    section.number_of_relocations = @intCast(plan.relocs.len);
    section.flags = .{ .CNT_CODE = true, .MEM_EXECUTE = true, .MEM_READ = true };
    section.setAlignment(4);
    out.record(@sizeOf(coff.Header), section);

    const symoff = try out.reserve(try std.math.mul(usize, plan.symbols.len, 18));
    var header = std.mem.zeroes(coff.Header);
    header.machine = if (intel) .AMD64 else .ARM64;
    header.number_of_sections = count;
    header.pointer_to_symbol_table = symoff;
    header.number_of_symbols = try common.narrow(plan.symbols.len);
    out.record(0, header);
    const stroff = try out.reserve(4);
    for (plan.symbols, 0..) |s, i| {
        const pos = symoff + i * 18;
        if (s.name.len <= 8) {
            @memcpy(out.data.items[pos..][0..s.name.len], s.name);
        } else {
            const str = try out.string(s.name);
            out.put(u32, pos + 4, str - stroff);
        }
        out.put(u32, pos + 8, s.offset);
        out.put(i16, pos + 12, if (s.literal) 2 else @intFromBool(s.binding != .undef));
        out.put(u16, pos + 14, if (s.literal) 0 else 0x20); // IMAGE_SYM_DTYPE_FUNCTION
        out.data.items[pos + 16] = if (s.binding == .local) 3 else 2;
    }
    out.put(u32, stroff, out.pos() - stroff);
}
