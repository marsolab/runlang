//! Native tooling build hooks for the Run compiler distribution.
const std = @import("std");

pub fn install(b: *std.Build, target: std.Build.ResolvedTarget, optimize: std.builtin.OptimizeMode) *std.Build.Step {
    const helper = b.addExecutable(.{
        .name = "run-tools",
        .root_module = b.createModule(.{
            .root_source_file = b.path("src/tools_main.zig"),
            .target = target,
            .optimize = optimize,
            .link_libc = true,
        }),
    });
    const installed = b.addInstallArtifact(helper, .{});
    b.getInstallStep().dependOn(&installed.step);
    return &installed.step;
}

pub fn tests(b: *std.Build, target: std.Build.ResolvedTarget, optimize: std.builtin.OptimizeMode, compiler_install: *std.Build.Step, helper_install: *std.Build.Step) *std.Build.Step {
    const compiler = b.getInstallPath(.bin, b.fmt("run{s}", .{target.result.exeFileExt()}));
    const suite = b.step("test-tools", "Test native formatter, language server and debug adapter");
    const unit = b.addRunArtifact(b.addTest(.{ .root_module = b.createModule(.{
        .root_source_file = b.path("src/tools_main.zig"),
        .target = target,
        .optimize = optimize,
        .link_libc = true,
    }) }));
    unit.setEnvironmentVariable("RUN_TOOLS_TEST_COMPILER", compiler);
    unit.step.dependOn(compiler_install);
    suite.dependOn(&unit.step);

    const protocol = b.addSystemCommand(&.{"python3"});
    protocol.addFileArg(b.path("tests/bootstrap/tools.py"));
    protocol.addArg(compiler);
    if (b.option(bool, "tools-debugger", "Exercise a source breakpoint with GDB or LLDB-MI") orelse false) {
        protocol.addArg("--debugger");
    }
    protocol.step.dependOn(compiler_install);
    protocol.step.dependOn(helper_install);
    suite.dependOn(&protocol.step);
    return suite;
}
