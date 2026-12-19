const std = @import("std");

/// Probe for the GCC library directory containing sanitizer runtimes.
/// On Ubuntu/Debian, libasan.a lives under /usr/lib/gcc/<triple>/<version>/
/// which is not in the standard library search path.
fn findGccSanitizerLibDir(b: *std.Build) ?[]const u8 {
    const allocator = b.allocator;
    const io = b.graph.io;
    const triplets = [_][]const u8{ "x86_64-linux-gnu", "aarch64-linux-gnu" };
    const versions = [_][]const u8{ "14", "13", "12", "11" };
    for (triplets) |triplet| {
        for (versions) |ver| {
            const path = std.fmt.allocPrint(allocator, "/usr/lib/gcc/{s}/{s}/libasan.a", .{ triplet, ver }) catch continue;
            if (std.Io.Dir.cwd().openFile(io, path, .{})) |f| {
                f.close(io);
                return std.fmt.allocPrint(allocator, "/usr/lib/gcc/{s}/{s}", .{ triplet, ver }) catch null;
            } else |_| {}
        }
    }
    return null;
}

pub fn build(b: *std.Build) void {
    const target = b.standardTargetOptions(.{});
    const optimize = b.standardOptimizeOption(.{});
    const target_info = target.result;
    const is_wasi = target_info.os.tag == .wasi;
    const is_windows = target_info.os.tag == .windows;
    const links_pthread = !is_wasi and !is_windows;

    // Sanitizer options for runtime C code
    const sanitize = b.option(bool, "sanitize", "Enable ASan+UBSan for runtime C code") orelse false;
    const tsan = b.option(bool, "tsan", "Enable ThreadSanitizer for runtime C code") orelse false;
    const no_gen_checks = b.option(bool, "no-gen-checks", "Disable generational reference checks at compile time") orelse false;
    const legacy_poller = b.option(bool, "legacy-poller", "Use legacy run_poller_legacy.c instead of libxev-backed poller") orelse false;

    var runtime_options = RuntimeOptions{
        .sanitize = sanitize,
        .tsan = tsan,
        .no_gen_checks = no_gen_checks,
        .legacy_poller = legacy_poller,
    };
    const runtime = makeRuntime(b, target, optimize, runtime_options);
    // Generated programs link the installed runtime through the native driver.
    // Keep its normal link contract while testing and shipping the instrumented
    // Linux runtime separately.
    const separate_asan_runtime = sanitize and target_info.os.tag == .linux;
    runtime_options.sanitize = false;
    const runtime_lib = if (separate_asan_runtime)
        makeRuntime(b, target, optimize, runtime_options).lib
    else
        runtime.lib;
    const libxev_dep = runtime.xev;
    const xev_bridge_obj = runtime.bridge;
    const sanitizer_flags = runtime.flags;
    const runtime_c_sources = runtime.sources;
    const poller_source = runtime.poller;
    const runtime_step = b.step("runtime", "Install runtime libraries, headers and Run package sources");
    b.getInstallStep().dependOn(runtime_step);
    if ((target_info.os.tag == .macos or target_info.os.tag == .linux or target_info.os.tag == .windows) and
        (target_info.cpu.arch == .aarch64 or target_info.cpu.arch == .x86_64))
    {
        var shared_options = runtime_options;
        shared_options.shared_entry = true;
        const shared = makeRuntime(b, target, optimize, shared_options);
        runtime_step.dependOn(&b.addInstallArtifact(shared.lib, .{}).step);
    }
    if (is_wasi) {
        const sdk = b.addSystemCommand(&.{"python3"});
        sdk.addFileArg(b.path("tools/stage_wasi_sdk.py"));
        sdk.addArgs(&.{ "--zig", b.graph.zig_exe, "--output-dir" });
        const sdk_dir = sdk.addOutputDirectoryArg("wasi-sdk");
        runtime_step.dependOn(&b.addInstallDirectory(.{ .source_dir = sdk_dir, .install_dir = .lib, .install_subdir = "" }).step);
    }
    runtime_step.dependOn(&b.addInstallArtifact(runtime_lib, .{}).step);
    if (separate_asan_runtime) {
        runtime_step.dependOn(&b.addInstallArtifact(runtime.lib, .{ .dest_sub_path = "librunrt-sanitized.a" }).step);
    }
    if (xev_bridge_obj) |obj| {
        if (target_info.os.tag == .windows or is_wasi) {
            const xev_bridge_lib = b.addLibrary(.{
                .name = "runxev",
                .linkage = .static,
                .root_module = b.createModule(.{
                    .root_source_file = b.path("src/runtime/run_xev_bridge.zig"),
                    .target = target,
                    .optimize = optimize,
                    .link_libc = true,
                }),
            });
            xev_bridge_lib.root_module.addImport("xev", libxev_dep.module("xev"));
            runtime_step.dependOn(&b.addInstallArtifact(xev_bridge_lib, .{}).step);
        } else {
            // Archive the target object even when the host archiver cannot read its format.
            const ar_cmd = b.addSystemCommand(&.{ b.graph.zig_exe, "ar", "rcs" });
            const archive = ar_cmd.addOutputFileArg("librunxev.a");
            ar_cmd.addArtifactArg(obj);
            const install_xev_lib = b.addInstallFile(archive, "lib/librunxev.a");
            runtime_step.dependOn(&install_xev_lib.step);
        }
    }
    // Install runtime headers alongside compiler (headers only, not .c/.S/tests)
    runtime_step.dependOn(&b.addInstallDirectory(.{
        .source_dir = b.path("src/runtime"),
        .install_dir = .header,
        .install_subdir = "run",
        .include_extensions = &.{".h"},
        .exclude_extensions = &.{"test_harness.h"},
    }).step);
    const package_files = b.addWriteFiles();
    _ = package_files.addCopyDirectory(b.path("stdlib"), "share/run/stdlib", .{
        .include_extensions = &.{".run"},
        .exclude_extensions = &.{"_test.run"},
    });
    _ = package_files.add("share/run/stdlib/packages.txt", @embedFile("stdlib/packages.txt"));
    runtime_step.dependOn(&b.addInstallDirectory(.{
        .source_dir = package_files.getDirectory(),
        .install_dir = .prefix,
        .install_subdir = "",
    }).step);

    // The seed runs on the build host. Only generated C is passed to the target compiler.
    const host_runtime = makeRuntime(b, b.graph.host, .ReleaseSafe, .{});
    const seed = nativeCompiler(b, "run-seed", b.path("bootstrap/run.c"), b.graph.host, .ReleaseSafe, host_runtime.lib);
    const emit = b.addRunArtifact(seed);
    emit.addArgs(&.{ "build", "--emit-c-only" });
    const compiler_c = emit.addOutputFileArg("compiler.c");
    emit.addArg("--runtime-prefix");
    emit.addDirectoryArg(package_files.getDirectory());
    // Hash the package contents, including added or removed files.
    const sources = b.addWriteFiles();
    const source_dir = sources.addCopyDirectory(b.path("stage1"), "stage1", .{ .include_extensions = &.{".run"} });
    emit.addDirectoryArg(source_dir);
    const compiler = nativeCompiler(b, "run", compiler_c, target, optimize, runtime_lib);
    if ((sanitize and !separate_asan_runtime) or tsan) {
        if (findGccSanitizerLibDir(b)) |gcc_dir| compiler.root_module.addLibraryPath(.{ .cwd_relative = gcc_dir });
        if (sanitize) compiler.root_module.linkSystemLibrary("asan", .{});
        if (tsan) compiler.root_module.linkSystemLibrary("tsan", .{});
    }
    const install_compiler = b.addInstallArtifact(compiler, .{});
    if (!is_wasi) b.getInstallStep().dependOn(&install_compiler.step);
    const stage1_alias = b.addInstallBinFile(compiler.getEmittedBin(), if (is_windows) "runc1.exe" else "runc1");
    const stage1_step = b.step("stage1", "Install the self-hosted compiler and its runc1 compatibility name");
    stage1_step.dependOn(&install_compiler.step);
    stage1_step.dependOn(&stage1_alias.step);
    stage1_step.dependOn(runtime_step);
    const run_cli = b.addSystemCommand(&.{b.getInstallPath(.bin, if (is_windows) "run.exe" else "run")});
    run_cli.step.dependOn(b.getInstallStep());
    if (b.args) |args| run_cli.addArgs(args);
    b.step("run", "Run the self-hosted compiler").dependOn(&run_cli.step);

    const installed_run = b.getInstallPath(.bin, b.fmt("run{s}", .{target_info.exeFileExt()}));
    const test_step = b.step("test", "Run compiler, runtime and native tool tests");
    if (!is_wasi) {
        const native_tools = @import("build_tools.zig");
        const helper = native_tools.install(b, target, optimize);
        stage1_step.dependOn(helper);
        test_step.dependOn(native_tools.tests(b, target, optimize, stage1_step, helper));
        const unit = b.addSystemCommand(&.{ "python3", "tests/regression.py", "--compiler", installed_run });
        unit.step.dependOn(stage1_step);
        test_step.dependOn(&unit.step);
        const runtime_policy = b.addSystemCommand(&.{ "python3", "tests/runtime_policy/verify.py", "--compiler", installed_run });
        runtime_policy.step.dependOn(stage1_step);
        b.step("test-runtime-policy", "Verify the Run runtime policy snapshot").dependOn(&runtime_policy.step);
        test_step.dependOn(&runtime_policy.step);
        if (target.query.isNative() and (target_info.os.tag == .macos or target_info.os.tag == .linux or is_windows) and
            (target_info.cpu.arch == .aarch64 or target_info.cpu.arch == .x86_64))
        {
            const native_codegen_tests = b.step("test-native-codegen", "Generate, link and execute native machine code without a C compiler");
            const native_app = b.addSystemCommand(&.{ "python3", "tests/native_codegen/runner.py", "--prefix", b.getInstallPath(.prefix, ""), "--zig", b.graph.zig_exe });
            native_app.step.dependOn(stage1_step);
            native_codegen_tests.dependOn(&native_app.step);
            if (!is_windows) {
                inline for (.{ "control/test_control.py", "scalar/verify.py", "floats/run.py", "simd/run.py", "indirect/verify.py", "variants/test_variants.py", "globals/run.py", "maps/run.py", "channels/verify.py", "os/run.py", "strings/run.py", "slices/run.py", "slice_control/test_slice_control.py" }) |script| {
                    const cases = b.addSystemCommand(&.{ "python3", "tests/native_codegen/" ++ script, "--prefix", b.getInstallPath(.prefix, ""), "--zig", b.graph.zig_exe });
                    cases.step.dependOn(stage1_step);
                    native_codegen_tests.dependOn(&cases.step);
                }
                const prefix = b.getInstallPath(.prefix, "");
                const interfaces = b.addSystemCommand(&.{ "python3", "tests/bootstrap/interfaces.py", "--native", "--compiler", installed_run, "--runtime-prefix", prefix, "--zig", b.graph.zig_exe });
                interfaces.step.dependOn(stage1_step);
                native_codegen_tests.dependOn(&interfaces.step);
                const windows = b.addSystemCommand(&.{ "python3", "tests/native_codegen/win/run.py", "--prefix", prefix, "--zig", b.graph.zig_exe });
                windows.step.dependOn(stage1_step);
                b.step("test-native-windows", "Verify both Win64 SDKs and PE imports").dependOn(&windows.step);
                const direct = b.addSystemCommand(&.{ "python3", "tests/native_codegen/bootstrap.py", "--prefix", prefix });
                direct.step.dependOn(stage1_step);
                b.step("bootstrap-native", "Rebuild Run directly and verify the executable fixed point").dependOn(&direct.step);
                const coverage = b.addSystemCommand(&.{ "python3", "tests/native_codegen/corpus.py", "--prefix", prefix, "--require-all" });
                coverage.step.dependOn(stage1_step);
                b.step("test-native-corpus", "Compare direct machine-code execution with the Run corpus").dependOn(&coverage.step);
            }
            test_step.dependOn(native_codegen_tests);
            const linker_tests = b.step("test-linker", "Test native linking with installed Run tools and runtime");
            const smoke = b.addSystemCommand(&.{ "python3", "tests/linker/native.py" });
            smoke.setEnvironmentVariable("RUN_COMPILER", installed_run);
            smoke.step.dependOn(stage1_step);
            linker_tests.dependOn(&smoke.step);
            if (target_info.os.tag == .macos and target_info.cpu.arch == .aarch64) {
                const macho = b.addSystemCommand(&.{ "python3", "tests/e2e/test_native_linker.py" });
                macho.setEnvironmentVariable("RUN_COMPILER", installed_run);
                macho.step.dependOn(stage1_step);
                linker_tests.dependOn(&macho.step);
            }
            test_step.dependOn(linker_tests);
            if (!is_windows) {
                const corpus = b.addSystemCommand(&.{ "python3", "tests/e2e/test_native_linker.py", "--corpus" });
                corpus.setEnvironmentVariable("RUN_COMPILER", installed_run);
                corpus.step.dependOn(stage1_step);
                b.step("test-linker-parity", "Run the program corpus with Run's native linker").dependOn(&corpus.step);
            }
        }
    }

    if (!is_wasi) {
        // Runtime C tests
        const runtime_test_exe = b.addExecutable(.{
            .name = "runtime-tests",
            .root_module = b.createModule(.{
                .target = target,
                .optimize = optimize,
                .link_libc = true,
            }),
        });

        const runtime_test_sources = .{
            "src/runtime/tests/test_main.c",
            "src/runtime/tests/test_alloc.c",
            "src/runtime/tests/test_vmem.c",
            "src/runtime/tests/test_scheduler.c",
            "src/runtime/tests/test_chan.c",
            "src/runtime/tests/test_map.c",
            "src/runtime/tests/test_fmt.c",
            "src/runtime/tests/test_simd.c",
            "src/runtime/tests/test_numa.c",
            "src/runtime/tests/test_runtime_api.c",
            "src/runtime/tests/test_debug_api.c",
            "src/runtime/tests/test_poller.c",
            "src/runtime/tests/test_stress.c",
        };
        inline for (runtime_test_sources) |src| {
            runtime_test_exe.root_module.addCSourceFile(.{
                .file = b.path(src),
                .flags = sanitizer_flags,
            });
        }
        for (runtime_c_sources) |src| {
            runtime_test_exe.root_module.addCSourceFile(.{
                .file = b.path(src),
                .flags = sanitizer_flags,
            });
        }
        // Add selected poller implementation for tests
        runtime_test_exe.root_module.addCSourceFile(.{
            .file = b.path(poller_source),
            .flags = sanitizer_flags,
        });

        // Add assembly for runtime tests too
        if (target_info.cpu.arch == .x86_64) {
            if (is_windows) {
                runtime_test_exe.root_module.addAssemblyFile(b.path("src/runtime/run_context_win64.S"));
            } else {
                runtime_test_exe.root_module.addAssemblyFile(b.path("src/runtime/run_context_amd64.S"));
            }
        } else if (target_info.cpu.arch == .aarch64) {
            runtime_test_exe.root_module.addAssemblyFile(b.path("src/runtime/run_context_arm64.S"));
        }

        addCrossUnwindHeaders(b, runtime_test_exe);
        runtime_test_exe.root_module.addIncludePath(b.path("src/runtime"));
        runtime_test_exe.root_module.addIncludePath(b.path("src/runtime/tests"));
        // Reuse the same object file produced for runtime_lib (see note above).
        if (xev_bridge_obj) |obj| {
            runtime_test_exe.root_module.addObject(obj);
        }
        if (links_pthread) {
            runtime_test_exe.root_module.linkSystemLibrary("pthread", .{});
        }
        if (is_windows) {
            runtime_test_exe.root_module.linkSystemLibrary("ws2_32", .{});
            runtime_test_exe.root_module.linkSystemLibrary("mswsock", .{});
        }
        // Link libunwind for stack trace tests (matches runtime_lib linking).
        if (target_info.os.tag == .linux) {
            runtime_test_exe.root_module.linkSystemLibrary("unwind", .{});
            // On Linux, dladdr only resolves symbols exposed through the dynamic
            // symbol table. Without --export-dynamic, stack-trace tests that match
            // on function names (e.g. strstr(trace, "test_runtime_stack")) will
            // fail because the static test functions aren't visible to dladdr.
            runtime_test_exe.rdynamic = true;
        }

        // Link sanitizer runtime libraries for the test executable.
        // On Ubuntu/Debian, these live in GCC's versioned lib directory
        // (e.g. /usr/lib/gcc/x86_64-linux-gnu/13/) which isn't in the
        // standard search path. Probe for it at configure time.
        if (sanitize or tsan) {
            if (findGccSanitizerLibDir(b)) |gcc_dir| {
                runtime_test_exe.root_module.addLibraryPath(.{ .cwd_relative = gcc_dir });
            }
        }
        if (sanitize) {
            if (target_info.os.tag == .linux) runtime_test_exe.bundle_ubsan_rt = false;
            runtime_test_exe.root_module.linkSystemLibrary("asan", .{});
            runtime_test_exe.root_module.linkSystemLibrary("ubsan", .{});
        }
        if (tsan) {
            runtime_test_exe.root_module.linkSystemLibrary("tsan", .{});
        }
        const install_runtime_tests = b.addInstallArtifact(runtime_test_exe, .{});
        b.getInstallStep().dependOn(&install_runtime_tests.step);

        const run_runtime_tests = if (target_info.os.tag == .macos)
            b.addSystemCommand(&.{b.getInstallPath(.bin, "runtime-tests")})
        else
            b.addRunArtifact(runtime_test_exe);
        run_runtime_tests.step.dependOn(&runtime_test_exe.step);
        if (target_info.os.tag == .macos) {
            const runtime_tests_dsym = b.addSystemCommand(&.{"dsymutil"});
            runtime_tests_dsym.addArg(b.getInstallPath(.bin, "runtime-tests"));
            runtime_tests_dsym.step.dependOn(&install_runtime_tests.step);
            run_runtime_tests.step.dependOn(&runtime_tests_dsym.step);
        }
        const runtime_test_step = b.step("test-runtime", "Run runtime C tests");
        runtime_test_step.dependOn(&run_runtime_tests.step);
        test_step.dependOn(runtime_test_step);

        // Runtime benchmarks
        const runtime_bench_exe = b.addExecutable(.{
            .name = "runtime-bench",
            .root_module = b.createModule(.{
                .target = target,
                .optimize = .ReleaseFast,
                .link_libc = true,
            }),
        });
        const runtime_bench_sources = .{
            "benchmarks/runtime/bench_main.c",
            "benchmarks/runtime/bench_spawn.c",
            "benchmarks/runtime/bench_context_switch.c",
            "benchmarks/runtime/bench_channel.c",
            "benchmarks/runtime/bench_steal.c",
            "benchmarks/runtime/bench_poll.c",
            "benchmarks/runtime/bench_scheduler.c",
        };
        inline for (runtime_bench_sources) |src| {
            runtime_bench_exe.root_module.addCSourceFile(.{
                .file = b.path(src),
                .flags = &.{"-D_GNU_SOURCE"},
            });
        }
        for (runtime_c_sources) |src| {
            runtime_bench_exe.root_module.addCSourceFile(.{
                .file = b.path(src),
                .flags = &.{"-D_GNU_SOURCE"},
            });
        }
        runtime_bench_exe.root_module.addCSourceFile(.{
            .file = b.path(poller_source),
            .flags = &.{"-D_GNU_SOURCE"},
        });
        // Note: run_main.c is NOT included in benchmarks — bench_main.c provides main()
        if (target_info.cpu.arch == .x86_64) {
            if (is_windows) {
                runtime_bench_exe.root_module.addAssemblyFile(b.path("src/runtime/run_context_win64.S"));
            } else {
                runtime_bench_exe.root_module.addAssemblyFile(b.path("src/runtime/run_context_amd64.S"));
            }
        } else if (target_info.cpu.arch == .aarch64) {
            runtime_bench_exe.root_module.addAssemblyFile(b.path("src/runtime/run_context_arm64.S"));
        }
        addCrossUnwindHeaders(b, runtime_bench_exe);
        runtime_bench_exe.root_module.addIncludePath(b.path("src/runtime"));
        runtime_bench_exe.root_module.addIncludePath(b.path("benchmarks/runtime"));
        if (!legacy_poller) {
            const xev_bench_bridge = b.addLibrary(.{
                .name = "runxev-bench",
                .linkage = .static,
                .root_module = b.createModule(.{
                    .root_source_file = b.path("src/runtime/run_xev_bridge.zig"),
                    .target = target,
                    .optimize = .ReleaseFast,
                    .link_libc = true,
                }),
            });
            xev_bench_bridge.root_module.addImport("xev", libxev_dep.module("xev"));
            runtime_bench_exe.root_module.linkLibrary(xev_bench_bridge);
        }
        if (links_pthread) {
            runtime_bench_exe.root_module.linkSystemLibrary("pthread", .{});
        }
        if (is_windows) {
            runtime_bench_exe.root_module.linkSystemLibrary("ws2_32", .{});
            runtime_bench_exe.root_module.linkSystemLibrary("mswsock", .{});
        }
        // Link libunwind for stack trace support (matches runtime_lib linking).
        if (target_info.os.tag == .linux) {
            runtime_bench_exe.root_module.linkSystemLibrary("unwind", .{});
        }
        b.installArtifact(runtime_bench_exe);

        const run_runtime_bench = b.addRunArtifact(runtime_bench_exe);
        run_runtime_bench.step.dependOn(&runtime_bench_exe.step);
        const runtime_bench_step = b.step("bench-runtime", "Run runtime benchmarks");
        runtime_bench_step.dependOn(&run_runtime_bench.step);
    } else {
        _ = b.step("test-runtime", "Runtime C tests are not available for WASI");
        _ = b.step("bench-runtime", "Runtime benchmarks are not available for WASI");

        const wasi_smoke_exe = b.addExecutable(.{
            .name = "runtime-wasi-smoke",
            .root_module = b.createModule(.{
                .target = target,
                .optimize = optimize,
                .link_libc = true,
            }),
        });
        wasi_smoke_exe.root_module.addCSourceFile(.{
            .file = b.path("src/runtime/tests/wasi_smoke.c"),
            .flags = sanitizer_flags,
        });
        wasi_smoke_exe.root_module.addIncludePath(b.path("src/runtime"));
        // wasi-libc probes main weakly, so an archive alone need not pull it in.
        wasi_smoke_exe.root_module.addCSourceFile(.{ .file = b.path("src/runtime/run_main.c"), .flags = sanitizer_flags });
        wasi_smoke_exe.root_module.linkLibrary(runtime_lib);
        b.installArtifact(wasi_smoke_exe);

        const wasi_smoke_step = b.step("test-wasi-runtime", "Run WASI runtime smoke test with wasmtime");
        if (b.findProgram(&.{"wasmtime"}, &.{})) |wasmtime| {
            const run_wasi_smoke = b.addSystemCommand(&.{wasmtime});
            run_wasi_smoke.addArtifactArg(wasi_smoke_exe);
            wasi_smoke_step.dependOn(&run_wasi_smoke.step);
        } else |_| {
            const missing_wasmtime = b.addFail("wasmtime not found; install wasmtime to run test-wasi-runtime");
            wasi_smoke_step.dependOn(&missing_wasmtime.step);
        }
    }

    // Example build tests
    const examples_test_exe = b.addExecutable(.{
        .name = "examples-tests",
        .root_module = b.createModule(.{
            .root_source_file = b.path("tests/examples/runner.zig"),
            .target = target,
            .optimize = optimize,
            .link_libc = true,
        }),
    });
    const run_examples_tests = b.addRunArtifact(examples_test_exe);
    run_examples_tests.setEnvironmentVariable("RUN_COMPILER", installed_run);
    run_examples_tests.step.dependOn(b.getInstallStep());
    const examples_test_step = b.step("test-examples", "Build all example programs");
    examples_test_step.dependOn(&run_examples_tests.step);

    // E2E compiler tests
    const e2e_test_exe = b.addExecutable(.{
        .name = "e2e-tests",
        .root_module = b.createModule(.{
            .root_source_file = b.path("tests/e2e/runner.zig"),
            .target = target,
            .optimize = optimize,
            .link_libc = true,
        }),
    });
    const run_e2e_tests = b.addRunArtifact(e2e_test_exe);
    run_e2e_tests.setEnvironmentVariable("RUN_COMPILER", installed_run);
    run_e2e_tests.step.dependOn(b.getInstallStep());
    if (b.args) |args| {
        run_e2e_tests.addArgs(args);
    }
    const e2e_test_step = b.step("test-e2e", "Run end-to-end compiler tests");
    e2e_test_step.dependOn(&run_e2e_tests.step);

    inline for (.{ "lexer", "parser" }) |frontend| {
        const verify = b.addSystemCommand(&.{ "python3", "tests/bootstrap/" ++ frontend ++ ".py", "--stage1", installed_run });
        verify.step.dependOn(stage1_step);
        b.step("test-stage1-" ++ frontend, "Compare frontend output with the reviewed corpus").dependOn(&verify.step);
    }
    inline for (.{ false, true }) |full_corpus| {
        const bootstrap = b.addSystemCommand(&.{ "python3", "tests/bootstrap/backend.py", "--stage1", installed_run, "--runtime-prefix", b.getInstallPath(.prefix, "") });
        bootstrap.step.dependOn(stage1_step);
        if (full_corpus) bootstrap.addArg("--corpus");
        const step = if (full_corpus)
            b.step("test-stage1-parity", "Check native behavior, diagnostics, imports and allocation lifetimes")
        else
            b.step("bootstrap", "Rebuild the compiler with itself and verify identical C");
        step.dependOn(&bootstrap.step);
    }
    inline for (.{ "lexer", "parser", "pipeline" }) |pass| {
        const fuzz = b.addSystemCommand(&.{ "python3", "tests/fuzz.py", pass, "--compiler", installed_run });
        fuzz.step.dependOn(stage1_step);
        b.step("fuzz-" ++ pass, "Fuzz the installed compiler").dependOn(&fuzz.step);
    }
    inline for (.{ "verify-seed", "update-seed" }) |action| {
        const snapshot = b.addSystemCommand(&.{ "python3", "bootstrap/seed.py", action, installed_run });
        snapshot.step.dependOn(stage1_step);
        b.step(action, "Reproduce the bootstrap C snapshot").dependOn(&snapshot.step);
    }

    // Benchmark suite
    const bench_root = b.createModule(.{
        .root_source_file = b.path("benchmarks/bench.zig"),
        .target = target,
        .optimize = .ReleaseFast,
        .link_libc = true,
    });
    const bench_exe = b.addExecutable(.{
        .name = "bench",
        .root_module = bench_root,
    });
    // Benchmark depends on compiler binary for pipeline benchmarks
    const run_bench = b.addRunArtifact(bench_exe);
    run_bench.setEnvironmentVariable("RUN_COMPILER", installed_run);
    run_bench.step.dependOn(b.getInstallStep());
    if (b.args) |args| {
        run_bench.addArgs(args);
    }
    const bench_step = b.step("bench", "Run compiler benchmarks");
    bench_step.dependOn(&run_bench.step);

    const wasm = b.addSystemCommand(&.{"python3"});
    wasm.addFileArg(b.path("tools/build_playground.py"));
    wasm.addArg("--compiler");
    // Use a native emitter even when cross-compiling the distribution.
    wasm.addArtifactArg(seed);
    wasm.addArg("--runtime-prefix");
    wasm.addDirectoryArg(package_files.getDirectory());
    wasm.addArg("--sources");
    wasm.addDirectoryArg(source_dir);
    wasm.addArgs(&.{ "--zig", b.graph.zig_exe, "--output" });
    const wasm_file = wasm.addOutputFileArg("run-playground.wasm");
    const wasm_inputs = b.addWriteFiles();
    _ = wasm_inputs.addCopyDirectory(b.path("tools/playground"), "tools/playground", .{});
    _ = wasm_inputs.addCopyDirectory(b.path("src/runtime"), "src/runtime", .{ .include_extensions = &.{ ".h", ".c" } });
    inline for (.{ "ast", "formatter", "source_file", "token", "tool_client", "tool_snapshot", "wasm" }) |adapter| {
        _ = wasm_inputs.addCopyFile(b.path("src/" ++ adapter ++ ".zig"), "src/" ++ adapter ++ ".zig");
    }
    wasm.addArg("--project");
    wasm.addDirectoryArg(wasm_inputs.getDirectory());
    const install_wasm = b.addInstallFile(wasm_file, "bin/run-playground.wasm");
    b.step("wasm", "Build the self-hosted web playground").dependOn(&install_wasm.step);
}

const RuntimeOptions = struct {
    shared_entry: bool = false,
    sanitize: bool = false,
    tsan: bool = false,
    no_gen_checks: bool = false,
    legacy_poller: bool = false,
};

const Runtime = struct {
    lib: *std.Build.Step.Compile,
    bridge: ?*std.Build.Step.Compile,
    xev: *std.Build.Dependency,
    flags: []const []const u8,
    sources: []const []const u8,
    poller: []const u8,
};

// Cross targets use Zig's libc headers. Add the matching libunwind API.
fn addCrossUnwindHeaders(b: *std.Build, artifact: *std.Build.Step.Compile) void {
    const target = artifact.root_module.resolved_target.?;
    if ((target.result.os.tag == .macos or target.result.os.tag == .linux) and !target.query.isNative()) {
        const path = b.graph.zig_lib_directory.join(b.allocator, &.{ "libunwind", "include" }) catch @panic("OOM");
        artifact.root_module.addSystemIncludePath(.{ .cwd_relative = path });
    }
}

fn makeRuntime(b: *std.Build, target: std.Build.ResolvedTarget, optimize: std.builtin.OptimizeMode, options: RuntimeOptions) Runtime {
    const target_info = target.result;
    const is_wasi = target_info.os.tag == .wasi;
    const is_windows = target_info.os.tag == .windows;
    const links_pthread = !is_windows and !is_wasi;
    // libxev dependency (cross-platform event loop for async I/O)
    const libxev_dep = b.dependency("libxev", .{
        .target = target,
        .optimize = optimize,
    });

    // Runtime C library (static archive for use by the driver during compilation)
    const runtime_lib = b.addLibrary(.{
        .name = if (options.shared_entry) "runrt-link" else "runrt",
        .linkage = if (options.shared_entry) .dynamic else .static,
        .root_module = b.createModule(.{
            .target = target,
            .optimize = optimize,
            .link_libc = true,
        }),
    });

    if (options.shared_entry) {
        runtime_lib.root_module.addCMacro("RUN_SHARED_ENTRY", "1");
        runtime_lib.bundle_ubsan_rt = true;
        if (is_windows) {
            runtime_lib.root_module.linkSystemLibrary("ws2_32", .{});
            runtime_lib.root_module.linkSystemLibrary("mswsock", .{});
        }
        runtime_lib.root_module.addAssemblyFile(b.path("src/runtime/run_link_ubsan.S"));
    }
    // Select poller implementation: libxev-backed (default) or legacy
    const poller_source: []const u8 = if (options.legacy_poller)
        "src/runtime/run_poller_legacy.c"
    else
        "src/runtime/run_xev.c";

    const runtime_c_sources: []const []const u8 = &.{
        "src/runtime/run_alloc.c",
        "src/runtime/run_string.c",
        "src/runtime/run_slice.c",
        "src/runtime/run_os.c",
        "src/runtime/run_exec.c",
        "src/runtime/run_signal.c",
        "src/runtime/run_fmt.c",
        "src/runtime/run_native_string.c",
        "src/runtime/run_native_slice.c",
        "src/runtime/run_native_value.c",
        "src/runtime/run_native_channels.c",
        "src/runtime/run_native_simd.c",
        "src/runtime/run_native_maps.c",
        "src/runtime/run_native_globals.c",
        "src/runtime/run_native_os.c",
        if (is_wasi) "src/runtime/run_scheduler_wasi.c" else "src/runtime/run_scheduler.c",
        "src/runtime/run_chan.c",
        "src/runtime/run_vmem.c",
        "src/runtime/run_map.c",
        "src/runtime/run_simd.c",
        "src/runtime/run_numa.c",
        "src/runtime/run_runtime_api.c",
        "src/runtime/run_policy_bridge.c",
        "src/runtime/run_debug_api.c",
        "src/runtime/run_stacktrace.c",
    };

    // Build sanitizer flags
    var sanitizer_flag_buf: [10][]const u8 = undefined;
    var sanitizer_flag_count: usize = 0;
    // Enable GNU extensions (sched_getcpu, CPU_ZERO, pthread_setaffinity_np, etc.)
    sanitizer_flag_buf[sanitizer_flag_count] = "-D_GNU_SOURCE";
    sanitizer_flag_count += 1;
    sanitizer_flag_buf[sanitizer_flag_count] = "-g";
    sanitizer_flag_count += 1;
    if (options.sanitize) {
        sanitizer_flag_buf[sanitizer_flag_count] = "-fsanitize=address,undefined";
        sanitizer_flag_count += 1;
        if (target_info.os.tag == .linux) {
            // GCC libubsan and Clang use different handler ABIs for this check.
            sanitizer_flag_buf[sanitizer_flag_count] = "-fsanitize-trap=function";
            sanitizer_flag_count += 1;
            sanitizer_flag_buf[sanitizer_flag_count] = "-fno-sanitize-recover=undefined";
            sanitizer_flag_count += 1;
        }
        sanitizer_flag_buf[sanitizer_flag_count] = "-fno-omit-frame-pointer";
        sanitizer_flag_count += 1;
    }
    if (options.tsan) {
        sanitizer_flag_buf[sanitizer_flag_count] = "-fsanitize=thread";
        sanitizer_flag_count += 1;
    }
    if (options.no_gen_checks) {
        sanitizer_flag_buf[sanitizer_flag_count] = "-DRUN_NO_GEN_CHECKS";
        sanitizer_flag_count += 1;
    }
    // Always disable stack protector for runtime code — green thread
    // context switching is incompatible with stack canaries.
    sanitizer_flag_buf[sanitizer_flag_count] = "-fno-stack-protector";
    sanitizer_flag_count += 1;
    const sanitizer_flags = b.dupeStrings(sanitizer_flag_buf[0..sanitizer_flag_count]);

    for (runtime_c_sources) |src| {
        runtime_lib.root_module.addCSourceFile(.{
            .file = b.path(src),
            .flags = sanitizer_flags,
        });
    }
    // Add selected poller implementation (libxev-backed or legacy)
    runtime_lib.root_module.addCSourceFile(.{
        .file = b.path(poller_source),
        .flags = sanitizer_flags,
    });
    // run_main.c defines main() and is only included in the library,
    // not in the test executable (which has its own test_main.c).
    runtime_lib.root_module.addCSourceFile(.{
        .file = b.path("src/runtime/run_main.c"),
        .flags = sanitizer_flags,
    });

    // Add platform-specific assembly for context switching
    if (target_info.cpu.arch == .x86_64) {
        if (is_windows) {
            runtime_lib.root_module.addAssemblyFile(b.path("src/runtime/run_context_win64.S"));
        } else {
            runtime_lib.root_module.addAssemblyFile(b.path("src/runtime/run_context_amd64.S"));
        }
    } else if (target_info.cpu.arch == .aarch64) {
        runtime_lib.root_module.addAssemblyFile(b.path("src/runtime/run_context_arm64.S"));
    }

    addCrossUnwindHeaders(b, runtime_lib);
    runtime_lib.root_module.addIncludePath(b.path("src/runtime"));
    // Build the Zig bridge that wraps libxev's Zig API for C consumption.
    //
    // The bridge is compiled once as an object file and added directly to
    // runtime_lib and runtime_test_exe via addObject. Linking it through a
    // shared static archive read concurrently by two executables produced
    // "truncated or malformed archive" errors on Linux x86_64 / Zig 0.15.2.
    //
    // A separate static library is also installed so the driver can link
    // -lrunxev when compiling user programs.
    const xev_bridge_obj: ?*std.Build.Step.Compile = if (!options.legacy_poller) blk: {
        const obj = b.addObject(.{
            .name = "run_xev_bridge",
            .root_module = b.createModule(.{
                .root_source_file = b.path("src/runtime/run_xev_bridge.zig"),
                .target = target,
                .optimize = optimize,
                .link_libc = true,
            }),
        });
        obj.root_module.addImport("xev", libxev_dep.module("xev"));
        break :blk obj;
    } else null;
    if (xev_bridge_obj) |obj| {
        runtime_lib.root_module.addObject(obj);
    }
    if (links_pthread) {
        runtime_lib.root_module.linkSystemLibrary("pthread", .{});
    }
    // Link libunwind for stack traces with DWARF unwinding.
    // On macOS, libunwind is part of the system (linked automatically).
    // On Linux, it requires the libunwind-dev package.
    if (target_info.os.tag == .linux) {
        runtime_lib.root_module.linkSystemLibrary("unwind", .{});
    }
    // Note: sanitizer runtime libraries are NOT linked into the static archive.
    // The consuming executable is responsible for linking them.
    return .{ .lib = runtime_lib, .bridge = xev_bridge_obj, .xev = libxev_dep, .flags = sanitizer_flags, .sources = b.dupeStrings(runtime_c_sources), .poller = poller_source };
}

fn nativeCompiler(b: *std.Build, name: []const u8, c: std.Build.LazyPath, target: std.Build.ResolvedTarget, optimize: std.builtin.OptimizeMode, runtime: *std.Build.Step.Compile) *std.Build.Step.Compile {
    const exe = b.addExecutable(.{ .name = name, .root_module = b.createModule(.{
        .target = target,
        .optimize = optimize,
        .link_libc = true,
        .stack_protector = false,
    }) });
    const common = .{ "-D_GNU_SOURCE", "-O1", "-fno-inline-functions", "-gline-tables-only", "-fsanitize=undefined", "-fsanitize-trap=function", "-fno-stack-protector" };
    const flags: []const []const u8 = if (target.result.os.tag == .windows)
        &(common ++ .{ "-mstack-arg-probe", "-fno-autolink" })
    else
        &(common ++ .{ "-Xclang", "-fstack-clash-protection" });
    exe.root_module.addCSourceFile(.{ .file = c, .flags = flags });
    exe.root_module.addIncludePath(b.path("src/runtime"));
    exe.root_module.linkLibrary(runtime);
    exe.bundle_ubsan_rt = true;
    if (target.result.os.tag == .windows) {
        exe.root_module.linkSystemLibrary("ws2_32", .{});
        exe.root_module.linkSystemLibrary("mswsock", .{});
    }
    return exe;
}
