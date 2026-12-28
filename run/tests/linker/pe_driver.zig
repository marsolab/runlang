const std = @import("std");
pub fn main(init: std.process.Init) !void {
    const args = try init.minimal.args.toSlice(init.arena.allocator());
    const arch = std.meta.stringToEnum(std.Target.Cpu.Arch, args[1]) orelse return error.BadTarget;
    try @import("pe").linkArch(init.io, init.gpa, args[2], args[3], args[4..], arch);
}
