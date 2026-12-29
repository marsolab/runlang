//! Legacy codegen/linker comparison harness and Run editor protocol tests.
const std = @import("std");

pub fn create(b: *std.Build, target: std.Build.ResolvedTarget, optimize: std.builtin.OptimizeMode) *std.Build.Step.Compile {
    return b.addExecutable(.{
        .name = "run-tools",
        .root_module = b.createModule(.{
            .root_source_file = b.path("stage0/reference/tools_main.zig"),
            .target = target,
            .optimize = optimize,
            .link_libc = true,
        }),
    });
}

pub fn tests(b: *std.Build, target: std.Build.ResolvedTarget, optimize: std.builtin.OptimizeMode, compiler_install: *std.Build.Step, compiler: []const u8) *std.Build.Step {
    const suite = b.step("test-tools", "Test native formatter, language server and debug adapter");
    const unit = b.addRunArtifact(b.addTest(.{ .root_module = b.createModule(.{
        .root_source_file = b.path("stage0/reference/tools_main.zig"),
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
    if (b.option(bool, "tools-debugger", "Exercise a source breakpoint with GDB, LLDB-MI or LLDB-DAP") orelse false) {
        protocol.addArg("--debugger");
    }
    protocol.step.dependOn(compiler_install);
    suite.dependOn(&protocol.step);
    return suite;
}
