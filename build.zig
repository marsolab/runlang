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

    // Sanitizer options for the runtime
    const sanitize = b.option(bool, "sanitize", "Enable ASan+UBSan for the runtime") orelse false;
    const tsan = b.option(bool, "tsan", "Enable ThreadSanitizer for the runtime") orelse false;
    const no_gen_checks = b.option(bool, "no-gen-checks", "Disable generational reference checks at compile time") orelse false;
    _ = b.option(bool, "legacy-poller", "Compatibility option. All targets use the Run poller.");

    const seed = seedCompiler(b);
    const native_tools = @import("build_tools.zig");
    const tools = if (is_wasi) null else native_tools.create(b, target, optimize);
    // Build comparison artifacts only for explicit test and maintenance steps.
    const can_compile_native = target.query.isNative() and
        (target_info.os.tag == .macos or target_info.os.tag == .linux) and
        (target_info.cpu.arch == .aarch64 or target_info.cpu.arch == .x86_64);
    const run_objects = runtimeObjects(b, seed, can_compile_native);

    var runtime_options = RuntimeOptions{
        .run_objects = run_objects,
        .sanitize = sanitize,
        .tsan = tsan,
        .no_gen_checks = no_gen_checks,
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
    const sanitizer_flags = runtime.flags;
    // Build reference artifacts in a separate tree. A test, seed update
    // or C differential run must never replace the installed native Run.
    const runtime_step = b.step("comparison-runtime", "Install the reference SDK for C and linker differential tests");
    const sdk = b.addWriteFiles();
    if ((target_info.os.tag == .macos or target_info.os.tag == .linux or target_info.os.tag == .windows) and
        (target_info.cpu.arch == .aarch64 or target_info.cpu.arch == .x86_64))
    {
        var shared_options = runtime_options;
        shared_options.shared_entry = true;
        const shared = makeRuntime(b, target, optimize, shared_options);
        const dir = if (shared.lib.isDll()) "bin/" else "lib/";
        _ = sdk.addCopyFile(shared.lib.getEmittedBin(), b.fmt("{s}{s}", .{ dir, shared.lib.out_filename }));
        if (shared.lib.producesImplib()) {
            _ = sdk.addCopyFile(shared.lib.getEmittedImplib(), b.fmt("lib/{s}", .{shared.lib.out_lib_filename}));
        }
    }
    if (is_wasi) {
        const wasi_sdk = b.addSystemCommand(&.{"python3"});
        wasi_sdk.addFileArg(b.path("tests/native_codegen/stage_wasi_sdk.py"));
        wasi_sdk.addArgs(&.{ "--zig", b.graph.zig_exe, "--output-dir" });
        _ = sdk.addCopyDirectory(wasi_sdk.addOutputDirectoryArg("wasi-sdk"), "lib", .{});
    }
    const darwin = target_info.os.tag == .macos or target_info.os.tag == .ios;
    if (darwin) {
        // Apple's linker requires eight-byte member alignment. Zig can emit
        // a BSD archive with four-byte padding when mixing Run and C objects.
        const pack = b.addSystemCommand(&.{ b.graph.zig_exe, "ar", "--format=darwin", "qcLs" });
        const archive = pack.addOutputFileArg("librunrt.a");
        pack.addArtifactArg(runtime_lib);
        _ = sdk.addCopyFile(archive, "lib/librunrt.a");
    } else {
        _ = sdk.addCopyFile(runtime_lib.getEmittedBin(), b.fmt("lib/{s}", .{runtime_lib.out_filename}));
    }
    if (separate_asan_runtime) {
        _ = sdk.addCopyFile(runtime.lib.getEmittedBin(), "lib/librunrt-sanitized.a");
    }
    // The installed archive remains available to existing SDK consumers.
    // It contains the same event source that is built into librunrt.
    const events = b.addLibrary(.{
        .name = "runxev",
        .linkage = .static,
        .root_module = b.createModule(.{ .target = target, .optimize = optimize, .link_libc = true }),
    });
    events.root_module.addIncludePath(b.path("stage0/runtime"));
    events.root_module.addIncludePath(run_objects.includes);
    events.root_module.addIncludePath(run_objects.simd.dirname());
    events.root_module.addCMacro("RUN_BUILD_RUNTIME", "1");
    addRuntimeUnit(events.root_module, run_objects, &.{ "-D_GNU_SOURCE", "-O2" }, "events");
    _ = sdk.addCopyFile(events.getEmittedBin(), b.fmt("lib/{s}", .{events.out_filename}));
    _ = sdk.addCopyDirectory(b.path("stage0/runtime"), "include/run", .{
        .include_extensions = &.{".h"},
        .exclude_extensions = &.{ "test_framework.h", "run_simd_snapshot.h", "run_platform_snapshot.h", "run_posix_threads_snapshot.h" },
    });
    _ = sdk.addCopyFile(run_objects.simd, "include/run/run_simd_snapshot.h");
    for (platform_headers) |name| {
        const header = run_objects.includes.path(b, b.fmt("run_{s}_snapshot.inc", .{name}));
        _ = sdk.addCopyFile(header, b.fmt("include/run/run_{s}_snapshot.h", .{name}));
    }
    const package_files = b.addWriteFiles();
    _ = package_files.addCopyDirectory(b.path("src/library"), "share/run/stdlib", .{
        .include_extensions = &.{".run"},
        .exclude_extensions = &.{"_test.run"},
    });
    _ = package_files.add("share/run/stdlib/packages.txt", @embedFile("src/library/packages.txt"));
    // A previous SDK expects every nonempty native string to be writable
    // reference-counted storage. Advertise read-only descriptors separately.
    const arm_linux = target_info.os.tag == .linux and target_info.cpu.arch == .aarch64 and !target_info.abi.isAndroid();
    const common_abi = @embedFile("bootstrap/native-abi");
    _ = package_files.add("share/run/native-abi", if (arm_linux) common_abi ++ "arm-atomic-dispatch-v1\n" else common_abi);
    _ = sdk.addCopyDirectory(package_files.getDirectory().path(b, "share"), "share", .{});
    runtime_step.dependOn(&b.addInstallDirectory(.{
        .source_dir = sdk.getDirectory(),
        .install_dir = .prefix,
        .install_subdir = "",
    }).step);

    const emit = b.addRunArtifact(seed);
    emit.addArgs(&.{ "build", "--emit-c-only" });
    const compiler_c = emit.addOutputFileArg("compiler.c");
    emit.addArg("--runtime-prefix");
    emit.addDirectoryArg(package_files.getDirectory());
    // Hash the package contents, including added or removed files.
    const sources = b.addWriteFiles();
    const source_dir = sources.addCopyDirectory(b.path("src/compiler"), "src/compiler", .{ .include_extensions = &.{".run"} });
    // The source-only installation is intentionally independent of the SDK,
    // adapters, compiler C translation and every prebuilt runtime artifact.
    const native_files = b.addWriteFiles();
    _ = native_files.addCopyDirectory(package_files.getDirectory().path(b, "share"), "share", .{});
    const native_target = sourceTriple(b, target_info);
    const unchecked_layout = if (no_gen_checks and native_target != null)
        b.fmt("{s}.abi", .{native_target.?})
    else
        null;
    _ = native_files.addCopyDirectory(b.path("src/runtime"), "share/run/runtime", .{
        .include_extensions = &.{ ".run", ".abi" },
        .exclude_extensions = if (unchecked_layout) |name| &.{name} else &.{},
    });
    if (unchecked_layout) |name| {
        // Keep the option local to this target and prefix. Both the seed
        // and its successors read this profile when compiling alloc.run.
        const layout = b.build_root.handle.readFileAlloc(b.graph.io, b.fmt("src/runtime/abi/{s}", .{name}), b.allocator, .limited(1024 * 1024)) catch |err|
            std.debug.panic("could not read {s}: {s}", .{ name, @errorName(err) });
        _ = native_files.add(b.fmt("share/run/runtime/abi/{s}", .{name}), b.fmt("{s}\nconst RUN_NO_GEN_CHECKS 1\n", .{layout}));
    }
    _ = native_files.add("share/run/source-runtime", "1\n");
    const native_prefix = native_files.getDirectory();
    const mobile = target_info.os.tag == .ios or target_info.abi.isAndroid();
    const stage1 = b.step("stage1", "Install the compiler and its runc1 compatibility name");
    const public_run = b.getInstallPath(.bin, b.fmt("run{s}", .{target_info.exeFileExt()}));
    const native_sources = b.addInstallDirectory(.{
        .source_dir = native_prefix,
        .install_dir = .prefix,
        .install_subdir = "",
    });
    const native_sdk = b.step("runtime", "Build the runtime and event SDK from Run sources");
    var native_archive: ?std.Build.LazyPath = null;
    if (native_target) |triple| {
        native_sdk.dependOn(&native_sources.step);
        native_archive = sourceLibraries(b, seed, native_prefix, native_sdk, triple, target_info);
    } else {
        const unsupported = &b.addFail("No native Run ABI profile for this target. Select a supported target or use comparison-sdk for reference tests.").step;
        native_sdk.dependOn(unsupported);
        stage1.dependOn(unsupported);
        b.getInstallStep().dependOn(unsupported);
    }
    if (native_target != null and mobile) {
        b.default_step = native_sdk;
        b.getInstallStep().dependOn(native_sdk);
        stage1.dependOn(native_sdk);
    }
    if (native_target != null and !mobile) {
        const seed_step = b.step("bootstrap-seed", "Install only the initial compiler and Run sources");
        seed_step.dependOn(&b.addInstallArtifact(seed, .{}).step);
        seed_step.dependOn(&native_sources.step);

        const direct = b.addRunArtifact(seed);
        direct.setEnvironmentVariable("PATH", "");
        direct.addArgs(&.{ "build", "--backend=native", "--runtime-prefix" });
        direct.addDirectoryArg(native_prefix);
        if (!target.query.isNative()) direct.addArgs(&.{ "--target", native_target.? });
        const exe = b.fmt("run{s}", .{target_info.exeFileExt()});
        direct.addArg("-o");
        const image = direct.addOutputFileArg(exe);
        direct.addDirectoryArg(source_dir);
        if (target.query.isNative()) {
            // Generate SDK translations with the newly built Run compiler.
            // An old seed need not understand new extensions of the C emitter.
            const update_runtime = b.addSystemCommand(&.{ "python3", "tests/runtime_policy/verify.py", "--update", "--compiler" });
            update_runtime.addFileArg(image);
            update_runtime.addArg("--runtime-prefix");
            update_runtime.addDirectoryArg(native_prefix);
            b.step("update-runtime", "Regenerate SDK translations with the native compiler").dependOn(&update_runtime.step);
            inline for (.{ "verify-seed", "update-seed" }) |action| {
                const snapshot = b.addSystemCommand(&.{ "python3", "bootstrap/seed.py", action });
                if (comptime std.mem.eql(u8, action, "update-seed")) snapshot.step.dependOn(&update_runtime.step);
                snapshot.addFileArg(image);
                snapshot.addArg("--prefix");
                snapshot.addDirectoryArg(native_prefix);
                b.step(action, "Reproduce the standalone bootstrap C snapshot").dependOn(&snapshot.step);
            }
        }
        const standalone = b.step("self-hosted", "Install a native Run compiler and source runtime without an SDK");
        standalone.dependOn(&b.addInstallBinFile(image, exe).step);
        standalone.dependOn(&native_sources.step);
        const distribution = b.step("distribution", "Install the native compiler and runtime SDK");
        distribution.dependOn(standalone);
        distribution.dependOn(native_sdk);
        b.default_step = standalone;
        b.getInstallStep().dependOn(distribution);
        stage1.dependOn(distribution);
        stage1.dependOn(&b.addInstallBinFile(image, b.fmt("runc1{s}", .{target_info.exeFileExt()})).step);

        const verify = b.addSystemCommand(&.{ "python3", "tests/native_codegen/source_bootstrap.py", "--seed" });
        verify.addArtifactArg(seed);
        verify.addArg("--prefix");
        verify.addDirectoryArg(native_prefix);
        if (unchecked_layout) |name| verify.addArgs(&.{ "--unchecked-profile", name });
        const bootstrap_source = b.step("bootstrap-source", "Rebuild the compiler and runtime twice from source with empty PATH");
        bootstrap_source.dependOn(&verify.step);
        b.step("bootstrap-native", "Verify the native compiler fixed point from the seed alone").dependOn(bootstrap_source);
        const web = b.addSystemCommand(&.{ "python3", "tests/native_codegen/source_wasm.py", "--compiler" });
        web.addArtifactArg(seed);
        web.addArg("--prefix");
        web.addDirectoryArg(native_prefix);
        web.addArgs(&.{ "--zig", b.graph.zig_exe });
        b.step("test-source-wasm", "Run direct WebAssembly modules and check relocatable objects").dependOn(&web.step);
        const windows_sdk = b.addSystemCommand(&.{ "python3", "tests/native_codegen/source_windows.py", "--compiler" });
        windows_sdk.addArtifactArg(seed);
        windows_sdk.addArg("--prefix");
        windows_sdk.addDirectoryArg(native_prefix);
        windows_sdk.addArgs(&.{ "--zig", b.graph.zig_exe });
        b.step("test-source-windows", "Check Run-built DLLs, COFF archives and clients on both Win64 targets").dependOn(&windows_sdk.step);
        const abi = b.addSystemCommand(&.{ "python3", "tests/native_codegen/runtime/verify.py", "--compiler" });
        abi.addArtifactArg(seed);
        abi.addArg("--prefix");
        abi.addDirectoryArg(native_prefix);
        const abi_step = b.step("test-source-runtime", "Check platform layouts and C clients of the Run-built runtime");
        abi_step.dependOn(&abi.step);
        if (b.graph.host.result.os.tag != .windows) {
            const corpus_step = b.step("test-source-corpus", "Compile the host and WASI corpora without the SDK or external tools");
            for ([_]bool{ false, true }) |wasm| {
                const corpus = b.addSystemCommand(&.{ "python3", "tests/native_codegen/corpus.py", "--require-all", "--compiler" });
                corpus.addArtifactArg(seed);
                corpus.addArg("--prefix");
                corpus.addDirectoryArg(native_prefix);
                if (wasm) corpus.addArg("--wasi");
                corpus_step.dependOn(&corpus.step);
            }
        }
        const probe = b.addSystemCommand(&.{ "python3", "tests/native_codegen/runtime/probe.py" });
        if (b.graph.host.result.os.tag == .windows) {
            abi.addArgs(&.{ "--zig", b.graph.zig_exe });
            probe.addArgs(&.{ "--zig", b.graph.zig_exe, "--windows-arch", @tagName(b.graph.host.result.cpu.arch) });
        }
        abi_step.dependOn(&probe.step);
    }
    // The test-only package uses the same frontend and both backends. It
    // swaps the driver at build time so no installed SDK can switch the
    // production compiler to external compilation.
    const reference_sources = b.addWriteFiles();
    const reference_dir = reference_sources.addCopyDirectory(b.path("src/compiler"), "src/compiler", .{
        .include_extensions = &.{".run"},
        .exclude_extensions = &.{"native_driver.run"},
    });
    _ = reference_sources.addCopyFile(b.path("stage0/reference/native_driver.run"), "src/compiler/native_driver.run");
    emit.addDirectoryArg(reference_dir);
    const compiler = nativeCompiler(b, "run", compiler_c, target, optimize, runtime_lib);
    if ((sanitize and !separate_asan_runtime) or tsan) {
        if (findGccSanitizerLibDir(b)) |gcc_dir| compiler.root_module.addLibraryPath(.{ .cwd_relative = gcc_dir });
        if (sanitize) compiler.root_module.linkSystemLibrary("asan", .{});
        if (tsan) compiler.root_module.linkSystemLibrary("tsan", .{});
    }
    const reference = b.addWriteFiles();
    _ = reference.addCopyDirectory(sdk.getDirectory(), "", .{});
    _ = reference.addCopyDirectory(native_prefix.path(b, "share/run/runtime"), "share/run/runtime", .{});
    _ = reference.add("share/run/source-runtime", "0\n");
    _ = reference.addCopyFile(compiler.getEmittedBin(), b.fmt("bin/{s}", .{compiler.out_filename}));
    _ = reference.addCopyFile(compiler.getEmittedBin(), if (is_windows) "bin/runc1.exe" else "bin/runc1");
    if (tools) |tool| {
        _ = reference.addCopyFile(tool.getEmittedBin(), b.fmt("bin/{s}", .{tool.out_filename}));
    }
    const reference_subdir = "comparison";
    const reference_prefix = b.getInstallPath(.prefix, reference_subdir);
    const comparison = b.step("comparison-sdk", "Install the C backend, Zig comparison tools and reference libraries for tests");
    comparison.dependOn(&b.addInstallDirectory(.{
        .source_dir = reference.getDirectory(),
        .install_dir = .prefix,
        .install_subdir = reference_subdir,
    }).step);
    if ((sanitize or tsan) and native_target != null) {
        // Instrument the comparison SDK without replacing bin/run, its
        // source metadata or the production runtime with C translations.
        const instrumented = b.step("instrumented", "Install native Run and the instrumented comparison SDK");
        instrumented.dependOn(b.default_step);
        instrumented.dependOn(comparison);
        b.getInstallStep().dependOn(comparison);
        b.default_step = instrumented;
    }
    const run_cli = b.addSystemCommand(&.{b.getInstallPath(.bin, if (is_windows) "run.exe" else "run")});
    run_cli.step.dependOn(b.default_step);
    if (b.args) |args| run_cli.addArgs(args);
    b.step("run", "Run the self-hosted compiler").dependOn(&run_cli.step);

    const installed_run = b.pathJoin(&.{ reference_prefix, "bin", compiler.out_filename });
    const test_step = b.step("test", "Run compiler, runtime and native tool tests");
    if (!is_wasi) {
        test_step.dependOn(native_tools.tests(b, target, optimize, comparison, installed_run));
        const unit = b.addSystemCommand(&.{ "python3", "tests/regression.py", "--compiler", installed_run });
        unit.step.dependOn(comparison);
        test_step.dependOn(&unit.step);
        const runtime_policy = b.addSystemCommand(&.{ "python3", "tests/runtime_policy/verify.py", "--compiler", installed_run, "--zig", b.graph.zig_exe });
        runtime_policy.step.dependOn(comparison);
        b.step("test-runtime-policy", "Verify Run runtime snapshots, memory operations and native ABI").dependOn(&runtime_policy.step);
        test_step.dependOn(&runtime_policy.step);
        if (target.query.isNative() and (target_info.os.tag == .macos or target_info.os.tag == .linux or is_windows) and
            (target_info.cpu.arch == .aarch64 or target_info.cpu.arch == .x86_64))
        {
            const native_codegen_tests = b.step("test-native-codegen", "Generate, link and execute native machine code without a C compiler");
            const native_app = b.addSystemCommand(&.{ "python3", "tests/native_codegen/runner.py", "--prefix", reference_prefix, "--zig", b.graph.zig_exe });
            native_app.step.dependOn(comparison);
            native_codegen_tests.dependOn(&native_app.step);
            if (!is_windows) {
                inline for (.{ "control/test_control.py", "scalar/verify.py", "floats/run.py", "simd/run.py", "indirect/verify.py", "variants/test_variants.py", "globals/run.py", "maps/run.py", "channels/verify.py", "os/run.py", "strings/run.py", "slices/run.py", "slice_control/test_slice_control.py" }) |script| {
                    const cases = b.addSystemCommand(&.{ "python3", "tests/native_codegen/" ++ script, "--prefix", reference_prefix, "--zig", b.graph.zig_exe });
                    cases.step.dependOn(comparison);
                    native_codegen_tests.dependOn(&cases.step);
                }
                const prefix = reference_prefix;
                const interfaces = b.addSystemCommand(&.{ "python3", "tests/bootstrap/interfaces.py", "--native", "--compiler", installed_run, "--runtime-prefix", prefix, "--zig", b.graph.zig_exe });
                interfaces.step.dependOn(comparison);
                native_codegen_tests.dependOn(&interfaces.step);
                const windows = b.addSystemCommand(&.{ "python3", "tests/native_codegen/win/run.py", "--prefix", prefix, "--zig", b.graph.zig_exe });
                windows.step.dependOn(comparison);
                b.step("test-native-windows", "Verify both Win64 SDKs and PE imports").dependOn(&windows.step);
                const direct = b.addSystemCommand(&.{ "python3", "tests/native_codegen/bootstrap.py", "--prefix", prefix });
                direct.addArg("--sources");
                direct.addDirectoryArg(reference_dir);
                direct.step.dependOn(comparison);
                b.step("bootstrap-sdk", "Check the separate native compiler bootstrap with the comparison SDK").dependOn(&direct.step);
                const coverage = b.addSystemCommand(&.{ "python3", "tests/native_codegen/corpus.py", "--prefix", prefix, "--require-all" });
                coverage.step.dependOn(comparison);
                b.step("test-native-corpus", "Compare direct machine-code execution with the Run corpus").dependOn(&coverage.step);
            }
            test_step.dependOn(native_codegen_tests);
            const linker_tests = b.step("test-linker", "Test native linking with installed Run tools and runtime");
            const smoke = b.addSystemCommand(&.{ "python3", "tests/linker/native.py" });
            smoke.setEnvironmentVariable("RUN_COMPILER", installed_run);
            smoke.step.dependOn(comparison);
            linker_tests.dependOn(&smoke.step);
            const tls = b.addSystemCommand(&.{ "python3", "tests/linker/tls/run.py", "--compiler", b.getInstallPath(.bin, if (is_windows) "run.exe" else "run"), "--zig", b.graph.zig_exe });
            tls.step.dependOn(b.default_step);
            linker_tests.dependOn(&tls.step);
            if (target_info.os.tag == .macos and target_info.cpu.arch == .aarch64) {
                const macho = b.addSystemCommand(&.{ "python3", "tests/e2e/test_native_linker.py" });
                macho.setEnvironmentVariable("RUN_COMPILER", installed_run);
                macho.step.dependOn(comparison);
                linker_tests.dependOn(&macho.step);
            }
            test_step.dependOn(linker_tests);
            if (!is_windows) {
                const corpus = b.addSystemCommand(&.{ "python3", "tests/e2e/test_native_linker.py", "--corpus" });
                corpus.setEnvironmentVariable("RUN_COMPILER", installed_run);
                corpus.step.dependOn(comparison);
                b.step("test-linker-parity", "Run the program corpus with Run's native linker").dependOn(&corpus.step);
            }
        }
    }

    if (!is_wasi) {
        // Runtime tests
        const runtime_test_exe = b.addExecutable(.{
            .name = "runtime-tests",
            .root_module = b.createModule(.{
                .target = target,
                .optimize = optimize,
                .link_libc = true,
            }),
        });

        const runtime_test_sources = .{
            "tests/runtime/test_main.c",
            "tests/runtime/test_alloc.c",
            "tests/runtime/test_memory.c",
            "tests/runtime/test_collections.c",
            "tests/runtime/test_vmem.c",
            "tests/runtime/test_scheduler.c",
            "tests/runtime/test_chan.c",
            "tests/runtime/test_map.c",
            "tests/runtime/test_fmt.c",
            "tests/runtime/test_simd.c",
            "tests/runtime/test_numa.c",
            "tests/runtime/test_runtime_api.c",
            "tests/runtime/test_debug_api.c",
            "tests/runtime/test_poller.c",
            "tests/runtime/test_process.c",
            "tests/runtime/test_files.c",
            "tests/runtime/test_stress.c",
        };
        inline for (runtime_test_sources) |src| {
            runtime_test_exe.root_module.addCSourceFile(.{
                .file = b.path(src),
                .flags = sanitizer_flags,
            });
        }
        addRuntimeObjects(runtime_test_exe.root_module, run_objects, sanitizer_flags);
        // Add assembly for runtime tests too
        addContextAssembly(b, runtime_test_exe.root_module);
        addUnwindHeaders(b, runtime_test_exe);
        runtime_test_exe.root_module.addIncludePath(b.path("stage0/runtime"));
        runtime_test_exe.root_module.addIncludePath(b.path("tests/runtime"));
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
            if (target_info.os.tag == .linux) {
                addAsanHeaders(runtime_test_exe.root_module);
                runtime_test_exe.bundle_ubsan_rt = false;
            }
            runtime_test_exe.root_module.linkSystemLibrary("asan", .{});
            runtime_test_exe.root_module.linkSystemLibrary("ubsan", .{});
        }
        if (tsan) {
            runtime_test_exe.root_module.linkSystemLibrary("tsan", .{});
        }
        const install_runtime_tests = b.addInstallArtifact(runtime_test_exe, .{});
        if (sanitize or tsan) b.getInstallStep().dependOn(&install_runtime_tests.step);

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
        const runtime_test_step = b.step("test-runtime", "Run runtime tests");
        runtime_test_step.dependOn(&run_runtime_tests.step);
        test_step.dependOn(runtime_test_step);

        // Both variants use exactly the same C clients. The normal benchmark
        // links the archive produced by Run with all external tools off PATH.
        // Link the client's main before librunrt.a. Otherwise ELF startup
        // can pull in the archive's Run entry point ahead of Zig's C inputs.
        const bench_main = b.addObject(.{
            .name = "bench_main",
            .root_module = b.createModule(.{
                .target = target,
                .optimize = .ReleaseFast,
                .link_libc = true,
            }),
        });
        bench_main.root_module.addIncludePath(b.path("stage0/runtime"));
        bench_main.root_module.addCSourceFile(.{
            .file = b.path("benchmarks/runtime/bench_main.c"),
            .flags = &.{"-D_GNU_SOURCE"},
        });
        for ([_]bool{ false, true }) |reference_bench| {
            const runtime_bench_exe = b.addExecutable(.{
                .name = "runtime-bench",
                .root_module = b.createModule(.{
                    .target = target,
                    .optimize = .ReleaseFast,
                    .link_libc = true,
                }),
            });
            runtime_bench_exe.root_module.addObject(bench_main);
            const runtime_bench_sources = .{
                "benchmarks/runtime/bench_memory.c",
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
            if (!reference_bench and native_archive != null) {
                runtime_bench_exe.root_module.addObjectFile(native_archive.?);
                if (target_info.os.tag == .linux) {
                    runtime_bench_exe.root_module.linkSystemLibrary("dl", .{});
                    runtime_bench_exe.root_module.linkSystemLibrary("m", .{});
                }
            } else {
                addRuntimeObjects(runtime_bench_exe.root_module, run_objects, &.{"-D_GNU_SOURCE"});
                addContextAssembly(b, runtime_bench_exe.root_module);
                addUnwindHeaders(b, runtime_bench_exe);
                if (target_info.os.tag == .linux) runtime_bench_exe.root_module.linkSystemLibrary("unwind", .{});
            }
            runtime_bench_exe.root_module.addIncludePath(b.path("stage0/runtime"));
            runtime_bench_exe.root_module.addIncludePath(b.path("benchmarks/runtime"));
            if (links_pthread) {
                runtime_bench_exe.root_module.linkSystemLibrary("pthread", .{});
            }
            if (is_windows) {
                runtime_bench_exe.root_module.linkSystemLibrary("ws2_32", .{});
                runtime_bench_exe.root_module.linkSystemLibrary("mswsock", .{});
            }
            const install_bench = if (reference_bench)
                &b.addInstallFileWithDir(runtime_bench_exe.getEmittedBin(), .prefix, b.pathJoin(&.{ reference_subdir, "bin", runtime_bench_exe.out_filename })).step
            else
                &b.addInstallArtifact(runtime_bench_exe, .{}).step;
            const bench = if (reference_bench)
                b.step("bench-comparison-runtime", "Run benchmarks against translated runtime units")
            else
                b.step("bench-runtime", "Run benchmarks against Run's native runtime archive");
            bench.dependOn(install_bench);
            const measure = b.addRunArtifact(runtime_bench_exe);
            if (reference_bench and b.graph.environ_map.get("RUN_BENCH_RESULTS") == null) {
                measure.setEnvironmentVariable("RUN_BENCH_RESULTS", "bench-comparison-results.json");
            }
            bench.dependOn(&measure.step);
        }
    } else {
        _ = b.step("test-runtime", "Runtime tests are not available for WASI");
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
            .file = b.path("tests/runtime/wasi_smoke.c"),
            .flags = sanitizer_flags,
        });
        wasi_smoke_exe.root_module.addIncludePath(b.path("stage0/runtime"));
        // wasi-libc probes main weakly, so an archive alone need not pull it in.
        addRuntimeUnit(wasi_smoke_exe.root_module, run_objects, sanitizer_flags, "entry");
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
    run_examples_tests.setEnvironmentVariable("RUN_COMPILER", public_run);
    run_examples_tests.step.dependOn(b.default_step);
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
    run_e2e_tests.setEnvironmentVariable("RUN_COMPILER", public_run);
    run_e2e_tests.step.dependOn(b.default_step);
    if (b.args) |args| {
        run_e2e_tests.addArgs(args);
    }
    const e2e_test_step = b.step("test-e2e", "Run end-to-end compiler tests");
    e2e_test_step.dependOn(&run_e2e_tests.step);

    inline for (.{ "lexer", "parser" }) |frontend| {
        const verify = b.addSystemCommand(&.{ "python3", "tests/bootstrap/" ++ frontend ++ ".py", "--stage1", installed_run });
        verify.step.dependOn(comparison);
        b.step("test-stage1-" ++ frontend, "Compare frontend output with the reviewed corpus").dependOn(&verify.step);
    }
    inline for (.{ false, true }) |full_corpus| {
        const bootstrap = b.addSystemCommand(&.{ "python3", "tests/bootstrap/backend.py", "--stage1", installed_run, "--runtime-prefix", reference_prefix });
        bootstrap.addArg("--source-dir");
        bootstrap.addDirectoryArg(reference_dir);
        bootstrap.step.dependOn(comparison);
        if (full_corpus) bootstrap.addArg("--corpus");
        const step = if (full_corpus)
            b.step("test-stage1-parity", "Check native behavior, diagnostics, imports and allocation lifetimes")
        else
            b.step("bootstrap", "Rebuild the compiler with itself and verify identical C");
        step.dependOn(&bootstrap.step);
    }
    inline for (.{ "lexer", "parser", "pipeline" }) |pass| {
        const fuzz = b.addSystemCommand(&.{ "python3", "tests/fuzz.py", pass, "--compiler", installed_run });
        fuzz.step.dependOn(comparison);
        b.step("fuzz-" ++ pass, "Fuzz the installed compiler").dependOn(&fuzz.step);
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
    run_bench.setEnvironmentVariable("RUN_COMPILER", public_run);
    run_bench.step.dependOn(b.default_step);
    if (b.args) |args| {
        run_bench.addArgs(args);
    }
    const bench_step = b.step("bench", "Run compiler benchmarks");
    bench_step.dependOn(&run_bench.step);

    const wasm = b.addSystemCommand(&.{"python3"});
    wasm.addFileArg(b.path("ecosystem/tools/build_playground.py"));
    wasm.addArg("--compiler");
    // Use a native emitter even when cross-compiling the distribution.
    wasm.addArtifactArg(seed);
    wasm.addArg("--runtime-prefix");
    wasm.addDirectoryArg(native_prefix);
    wasm.addArg("--sources");
    wasm.addDirectoryArg(source_dir);
    wasm.addArg("--output");
    const wasm_file = wasm.addOutputFileArg("run-playground.wasm");
    const wasm_inputs = b.addWriteFiles();
    _ = wasm_inputs.addCopyDirectory(b.path("ecosystem/tools/playground"), "tools/playground", .{});
    wasm.addArg("--project");
    wasm.addDirectoryArg(wasm_inputs.getDirectory());
    const install_wasm = b.addInstallFile(wasm_file, "bin/run-playground.wasm");
    b.step("wasm", "Build the self-hosted web playground").dependOn(&install_wasm.step);
}

// Map the requested Zig target to one of the ABI descriptions shipped
// with the Run compiler. The host and the output target are independent.
fn sourceTriple(b: *std.Build, target: std.Target) ?[]const u8 {
    const arch = target.cpu.arch;
    if (arch == .wasm32 and target.os.tag == .wasi) return "wasm32-wasi";
    if (target.os.tag == .linux and target.abi.isAndroid()) {
        return switch (arch) {
            .arm => "arm-linux-androideabi",
            .x86, .x86_64, .aarch64 => b.fmt("{s}-linux-android", .{@tagName(arch)}),
            else => null,
        };
    }
    if (arch != .aarch64 and arch != .x86_64) return null;
    const suffix = switch (target.os.tag) {
        .windows => "windows-gnu",
        .macos => "macos",
        .ios => if (target.abi == .simulator or arch == .x86_64) "ios-simulator" else "ios",
        .linux => if (target.abi == .gnu) "linux-gnu" else return null,
        else => return null,
    };
    return b.fmt("{s}-{s}", .{ @tagName(arch), suffix });
}

fn sourceLibraries(b: *std.Build, seed: *std.Build.Step.Compile, prefix: std.Build.LazyPath, step: *std.Build.Step, triple: []const u8, target: std.Target) std.Build.LazyPath {
    var archive: std.Build.LazyPath = undefined;
    step.dependOn(&b.addInstallDirectory(.{
        .source_dir = b.path("stage0/runtime"),
        .install_dir = .header,
        .install_subdir = "run",
        .include_extensions = &.{".h"},
        .exclude_extensions = &.{"test_framework.h"},
    }).step);
    const windows = target.os.tag == .windows;
    const shared_name = switch (target.os.tag) {
        .macos, .ios => "librunrt-link.dylib",
        .windows => "runrt-link.dll",
        else => "librunrt-link.so",
    };
    const names = [_][]const u8{
        if (windows) "runrt.lib" else "librunrt.a",
        if (windows) "runxev.lib" else "librunxev.a",
        shared_name,
        "runrt-link.lib",
    };
    const count: usize = if (target.os.tag == .wasi) 2 else if (windows) 4 else 3;
    for (names[0..count], 0..) |name, i| {
        const library = b.addRunArtifact(seed);
        library.setEnvironmentVariable("PATH", "");
        library.addArgs(&.{ "build-runtime", "--target", triple, "--runtime-prefix" });
        library.addDirectoryArg(prefix);
        switch (i) {
            0 => library.addArg("--archive"),
            1 => library.addArgs(&.{ "--archive", "--events" }),
            2 => library.addArg("--shared"),
            3 => library.addArgs(&.{ "--import-library", shared_name }),
            else => unreachable,
        }
        library.addArg("-o");
        const file = library.addOutputFileArg(name);
        if (i == 0) archive = file;
        library.addDirectoryArg(prefix.path(b, "share/run/runtime"));
        step.dependOn(&b.addInstallFileWithDir(file, if (windows and i == 2) .bin else .lib, name).step);
    }
    return archive;
}

const platform_headers = [_][]const u8{ "platform", "posix_threads" };

const RuntimeObjects = struct {
    includes: std.Build.LazyPath,
    simd: std.Build.LazyPath,
    scalar: ?std.Build.LazyPath = null,
    core: ?std.Build.LazyPath = null,
};

fn runtimeObjects(b: *std.Build, seed: *std.Build.Step.Compile, can_compile_native: bool) RuntimeObjects {
    const sdk = b.addWriteFiles();
    _ = sdk.add("share/run/stdlib/packages.txt", @embedFile("src/library/packages.txt"));
    const run_files: std.Build.Step.WriteFile.Directory.Options = .{
        .include_extensions = &.{".run"},
        .exclude_extensions = &.{"_test.run"},
    };
    _ = sdk.addCopyDirectory(b.path("src/library/unsafe/memory"), "share/run/stdlib/unsafe/memory", run_files);
    const specialize = b.addSystemCommand(&.{"python3"});
    specialize.addFileArg(b.path("ecosystem/tools/specialize_simd.py"));
    // A directory argument alone tracks its path. Include the contents of
    // the host declarations and every template in the generator cache key.
    const templates = b.addWriteFiles();
    specialize.addDirectoryArg(templates.addCopyDirectory(b.path("src/runtime/simd"), "simd", .{
        .include_extensions = &.{ ".run", ".run.in" },
    }));
    const simd_source = specialize.addOutputFileArg("simd.run");
    const simd = b.addRunArtifact(seed);
    simd.addArgs(&.{ "build", "-c", "--runtime-prefix" });
    simd.addDirectoryArg(sdk.getDirectory());
    simd.addArgs(&.{ "--unsafe-c-abi", "--emit-c-only" });
    const includes = b.addWriteFiles();
    var objects: RuntimeObjects = .{
        .includes = includes.getDirectory(),
        .simd = simd.addOutputFileArg("run_simd_live.h"),
    };
    simd.addFileArg(simd_source);
    const packages = [_][]const u8{ "policy", "core", "scalar", "system", "entry", "trace", "spawn", "winexec", "posix", "windows", "current", "winthreads", "wasi", "wintrace", "unix", "elf", "unwind", "mobile_trace" };
    const pollers = [_][]const u8{ "events", "kqueue", "uring", "winpoll", "wasipoll", "descriptors" };
    for (packages ++ pollers ++ platform_headers) |name| {
        const system = std.mem.eql(u8, name, "system");
        const core = std.mem.eql(u8, name, "core");
        const freestanding = core or std.mem.eql(u8, name, "scalar");
        const generate = b.addRunArtifact(seed);
        generate.addArgs(&.{ "build", "-c", "--runtime-prefix" });
        generate.addDirectoryArg(sdk.getDirectory());
        generate.addArg(if (freestanding) "--freestanding" else "--unsafe-c-abi");
        if (can_compile_native and freestanding) {
            generate.addArg("-o");
            const output = generate.addOutputFileArg(b.fmt("{s}.o", .{name}));
            if (core) objects.core = output else objects.scalar = output;
        } else {
            generate.addArg("--emit-c-only");
            const filename = b.fmt("run_{s}_snapshot.inc", .{name});
            _ = includes.addCopyFile(generate.addOutputFileArg(filename), filename);
        }
        const path = b.fmt("src/runtime/{s}", .{name});
        if (core or system) {
            const files = b.addWriteFiles();
            generate.addDirectoryArg(files.addCopyDirectory(b.path(path), name, run_files));
        } else {
            generate.addFileArg(b.path(b.fmt("{s}.run", .{path})));
        }
    }
    return objects;
}

// The seed uses reviewed snapshots. The SDK and tests compile the same units
// generated together in one directory, so SDK includes resolve to live inputs.
fn addRuntimeUnit(module: *std.Build.Module, objects: ?RuntimeObjects, flags: []const []const u8, name: []const u8) void {
    const b = module.owner;
    const file = if (objects) |compiled|
        compiled.includes.path(b, b.fmt("run_{s}_snapshot.inc", .{name}))
    else
        b.path(b.fmt("stage0/runtime/run_{s}_snapshot.inc", .{name}));
    module.addCSourceFile(.{ .file = file, .language = .c, .flags = flags });
}

fn addRuntimeObjects(module: *std.Build.Module, objects: ?RuntimeObjects, flags: []const []const u8) void {
    if (objects) |compiled| {
        module.addCMacro("RUN_BUILD_RUNTIME", "1");
        module.addIncludePath(compiled.includes);
        module.addIncludePath(compiled.simd.dirname());
    }
    for ([_][]const u8{ "system", "events", "current", "trace" }) |name| {
        addRuntimeUnit(module, objects, flags, name);
    }
    const os = module.resolved_target.?.result.os.tag;
    addRuntimeUnit(module, objects, flags, if (os == .windows) "windows" else "posix");
    if (os != .wasi and os != .ios) {
        addRuntimeUnit(module, objects, flags, if (os == .windows) "winexec" else "spawn");
    }
    if (objects != null and objects.?.core != null) {
        module.addObjectFile(objects.?.scalar.?);
        module.addObjectFile(objects.?.core.?);
    } else {
        // Bootstrap and cross SDKs use the portable word ABI without hosted probes.
        addRuntimeUnit(module, objects, flags, "scalar");
        addRuntimeUnit(module, objects, flags, "core");
    }
}

fn addContextAssembly(b: *std.Build, module: *std.Build.Module) void {
    const target = module.resolved_target.?.result;
    const file: []const u8 = switch (target.cpu.arch) {
        .x86_64 => if (target.os.tag == .windows) "win64" else "amd64",
        .aarch64 => "arm64",
        .arm => "armv7",
        .x86 => "i386",
        else => return,
    };
    module.addAssemblyFile(b.path(b.fmt("stage0/runtime/run_context_{s}.S", .{file})));
}

const RuntimeOptions = struct {
    run_objects: ?RuntimeObjects = null,
    shared_entry: bool = false,
    sanitize: bool = false,
    tsan: bool = false,
    no_gen_checks: bool = false,
};

const Runtime = struct {
    lib: *std.Build.Step.Compile,
    flags: []const []const u8,
};

fn addUnwindHeaders(b: *std.Build, artifact: *std.Build.Step.Compile) void {
    const target = artifact.root_module.resolved_target.?;
    const os = target.result.os.tag;
    if (os != .linux and (os != .macos or target.query.isNative())) return;

    const path = b.graph.zig_lib_directory.join(b.allocator, &.{ "libunwind", "include" }) catch @panic("OOM");
    const headers: std.Build.LazyPath = .{ .cwd_relative = path };
    if (target.query.isNative()) {
        // -lunwind links Zig's LLVM implementation. Clang ignores a duplicate
        // -I for its -isystem directory and may find GNU's incompatible ABI
        // in /usr/include first. Stage the matching headers at a unique path.
        const staged = b.addWriteFiles().addCopyDirectory(headers, "unwind", .{ .include_extensions = &.{".h"} });
        artifact.root_module.addIncludePath(staged);
    } else {
        artifact.root_module.addSystemIncludePath(headers);
    }
}

fn addAsanHeaders(module: *std.Build.Module) void {
    const b = module.owner;
    const gcc = findGccSanitizerLibDir(b) orelse return;
    // Never put GCC's stdatomic.h on Clang's include path.
    const headers = b.addWriteFiles();
    _ = headers.addCopyDirectory(.{ .cwd_relative = b.pathJoin(&.{ gcc, "include/sanitizer" }) }, "sanitizer", .{});
    module.addIncludePath(headers.getDirectory());
}

fn makeRuntime(b: *std.Build, target: std.Build.ResolvedTarget, optimize: std.builtin.OptimizeMode, options: RuntimeOptions) Runtime {
    const target_info = target.result;
    const is_wasi = target_info.os.tag == .wasi;
    const is_windows = target_info.os.tag == .windows;
    const links_pthread = !is_windows and !is_wasi;
    // The driver installs a static archive and a shared linker entry.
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
        runtime_lib.bundle_ubsan_rt = true;
        if (is_windows) {
            runtime_lib.root_module.linkSystemLibrary("ws2_32", .{});
            runtime_lib.root_module.linkSystemLibrary("mswsock", .{});
        }
        runtime_lib.root_module.addAssemblyFile(b.path("stage0/runtime/run_link_ubsan.S"));
    }

    // Build sanitizer flags
    var sanitizer_flag_buf: [12][]const u8 = undefined;
    var sanitizer_flag_count: usize = 0;
    // Enable GNU extensions (sched_getcpu, CPU_ZERO, pthread_setaffinity_np, etc.)
    sanitizer_flag_buf[sanitizer_flag_count] = "-D_GNU_SOURCE";
    sanitizer_flag_count += 1;
    sanitizer_flag_buf[sanitizer_flag_count] = "-g";
    sanitizer_flag_count += 1;
    // Enable archive clients to discard unused subsystems such as stack
    // unwinding even with a Debug SDK.
    if (target_info.os.tag == .linux) {
        sanitizer_flag_buf[sanitizer_flag_count] = "-ffunction-sections";
        sanitizer_flag_count += 1;
        sanitizer_flag_buf[sanitizer_flag_count] = "-fdata-sections";
        sanitizer_flag_count += 1;
    }
    if (options.sanitize) {
        sanitizer_flag_buf[sanitizer_flag_count] = "-fsanitize=address,undefined";
        sanitizer_flag_count += 1;
        if (target_info.os.tag == .linux) {
            addAsanHeaders(runtime_lib.root_module);
            sanitizer_flag_buf[sanitizer_flag_count] = "-DRUN_ASAN";
            sanitizer_flag_count += 1;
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

    addRuntimeObjects(runtime_lib.root_module, options.run_objects, sanitizer_flags);
    // Keep main in a separate archive member for embedders with their own entry.
    if (!options.shared_entry) addRuntimeUnit(runtime_lib.root_module, options.run_objects, sanitizer_flags, "entry");

    // Add platform-specific assembly for context switching
    addContextAssembly(b, runtime_lib.root_module);
    addUnwindHeaders(b, runtime_lib);
    runtime_lib.root_module.addIncludePath(b.path("stage0/runtime"));
    if (links_pthread) {
        runtime_lib.root_module.linkSystemLibrary("pthread", .{});
    }
    // Link libunwind for stack traces with DWARF unwinding.
    // On macOS, libunwind is part of the system (linked automatically).
    // On Linux use the library matching addUnwindHeaders.
    if (target_info.os.tag == .linux) {
        runtime_lib.root_module.linkSystemLibrary("unwind", .{});
    }
    // Note: sanitizer runtime libraries are NOT linked into the static archive.
    // The consuming executable is responsible for linking them.
    return .{ .lib = runtime_lib, .flags = sanitizer_flags };
}

// This is the entire host toolchain dependency of a source installation.
// The one generated translation unit includes its own runtime and assembly.
fn seedCompiler(b: *std.Build) *std.Build.Step.Compile {
    const os = b.graph.host.result.os.tag;
    const seed = b.addExecutable(.{ .name = "run-seed", .root_module = b.createModule(.{
        .target = b.graph.host,
        .optimize = .ReleaseFast,
        .link_libc = true,
        .stack_protector = false,
    }) });
    const common = .{ "-O1", "-fno-inline-functions", "-g0", "-fno-stack-protector" };
    const flags: []const []const u8 = if (os == .windows)
        &(common ++ .{ "-mstack-arg-probe", "-fno-autolink" })
    else
        &(common ++ .{ "-Xclang", "-fstack-clash-protection" });
    seed.root_module.addCSourceFile(.{ .file = b.path("bootstrap/run.c"), .flags = flags });
    if (os == .linux) seed.root_module.linkSystemLibrary("unwind", .{});
    return seed;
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
    exe.root_module.addIncludePath(b.path("stage0/runtime"));
    exe.root_module.linkLibrary(runtime);
    exe.bundle_ubsan_rt = true;
    if (target.result.os.tag == .windows) {
        exe.root_module.linkSystemLibrary("ws2_32", .{});
        exe.root_module.linkSystemLibrary("mswsock", .{});
    }
    return exe;
}
