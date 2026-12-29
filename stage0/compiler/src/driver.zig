const std = @import("std");
const Lexer = @import("lexer.zig").Lexer;
const Loader = @import("packages.zig").Loader;
const SourceFile = @import("source_file.zig").File;
const Token = @import("token.zig").Token;
const naming = @import("naming.zig");
const Ast = @import("ast.zig").Ast;
const resolve = @import("resolve.zig");
const typecheck = @import("typecheck.zig");
const lower_mod = @import("lower.zig");
const ownership = @import("ownership.zig");
const ir = @import("ir.zig");
const dce = @import("dce.zig");
const const_fold = @import("const_fold.zig");
const codegen_c = @import("codegen_c.zig");
const rasm = @import("rasm.zig");
const diag_mod = @import("diagnostics.zig");
const builtin = @import("builtin");

const File = std.Io.File;

fn charLiteralDiagnostic(text: []const u8) []const u8 {
    _ = Lexer.scanCharLiteral(text).value catch |err| return switch (err) {
        error.Unterminated => "unterminated character literal",
        error.InvalidScalar => "character literal must contain exactly one Unicode scalar value",
        error.InvalidEscape => "invalid escape in character literal",
    };
    unreachable;
}

pub const Command = enum {
    build,
    run,
    check,
    ir,
};

pub const CompileOptions = struct {
    input_path: []const u8,
    output_path: ?[]const u8 = null,
    emit_c_path: ?[]const u8 = null,
    command: Command,
    program_args: []const []const u8 = &.{},
    enable_dce: bool = true,
    object_only: bool = false,
    no_color: bool = false,
    report_check_success: bool = true,
    /// Compile with debug symbols and #line directives for debugger support.
    debug: bool = false,
};

pub const CompileError = error{
    WriteFailed,
    ParseFailed,
    ConventionFailed,
    NamingFailed,
    CodegenNotImplemented,
    CCompileFailed,
    RunFailed,
    OutOfMemory,
    ReadFailed,
};

/// How to locate the C runtime for compilation.
pub const RuntimeConfig = union(enum) {
    /// Pre-built runtime library found at install prefix.
    installed: struct {
        lib_dir: []const u8,
        include_dir: []const u8,
    },
    /// Source directory for development builds (compile .c files directly).
    source: []const u8,
};

const runtime_archive = if (builtin.os.tag == .windows) "runrt.lib" else "librunrt.a";
const xev_archive = if (builtin.os.tag == .windows) "runxev.lib" else "librunxev.a";

/// Find the runtime archive and headers relative to the installed compiler.
fn findInstalledRuntime(io: std.Io, allocator: std.mem.Allocator) ?struct { lib_dir: []const u8, include_dir: []const u8 } {
    const bin_dir = std.process.executableDirPathAlloc(io, allocator) catch return null;
    defer allocator.free(bin_dir);
    const prefix = std.fs.path.dirname(bin_dir) orelse return null;

    const lib_dir = std.fs.path.join(allocator, &.{ prefix, "lib" }) catch return null;
    const lib_file = std.fs.path.join(allocator, &.{ lib_dir, runtime_archive }) catch {
        allocator.free(lib_dir);
        return null;
    };
    defer allocator.free(lib_file);

    const f = std.Io.Dir.cwd().openFile(io, lib_file, .{}) catch {
        allocator.free(lib_dir);
        return null;
    };
    f.close(io);

    const include_dir = std.fs.path.join(allocator, &.{ prefix, "include", "run" }) catch {
        allocator.free(lib_dir);
        return null;
    };

    return .{ .lib_dir = lib_dir, .include_dir = include_dir };
}

/// Run the full compilation pipeline for the given source file.
pub fn compile(allocator: std.mem.Allocator, options: CompileOptions) CompileError!void {
    var io_threaded: std.Io.Threaded = .init(allocator, .{});
    defer io_threaded.deinit();
    const io = io_threaded.io();

    var stdout_buffer: [4096]u8 = undefined;
    var stderr_buffer: [4096]u8 = undefined;
    var stdout_writer = File.stdout().writerStreaming(io, &stdout_buffer);
    var stderr_writer = File.stderr().writerStreaming(io, &stderr_buffer);
    defer stdout_writer.flush() catch {};
    defer stderr_writer.flush() catch {};
    const stdout = &stdout_writer.interface;
    const stderr = &stderr_writer.interface;

    var arena = std.heap.ArenaAllocator.init(allocator);
    defer arena.deinit();
    var program = Loader.load(arena.allocator(), io, options.input_path) catch |err| {
        stderr.print("error: could not load '{s}': {s}\n", .{ options.input_path, @errorName(err) }) catch {};
        return if (err == error.OutOfMemory) CompileError.OutOfMemory else CompileError.ReadFailed;
    };
    const tree = &program.tree;
    const source = tree.source;
    const tokens = program.tokens.items;

    if (tree.errors.items.len > 0) {
        const use_color = !options.no_color;
        for (tree.errors.items) |err| {
            var diagnostic_arena = std.heap.ArenaAllocator.init(allocator);
            defer diagnostic_arena.deinit();
            const found_name = if (err.found) |f| f.displayName() else "unknown";
            const message: []const u8 = switch (err.tag) {
                .expected_token => if (err.expected) |exp|
                    std.fmt.allocPrint(diagnostic_arena.allocator(), "expected {s}, found {s}", .{ exp.displayName(), found_name }) catch "expected token"
                else
                    "expected token",
                .expected_expression => blk: {
                    // Report the literal error at its source span.
                    if (err.found != null and err.found.? == .invalid and err.loc.start < source.len) {
                        if (source[err.loc.start] == '"')
                            break :blk @as([]const u8, "unterminated string literal");
                        if (source[err.loc.start] == '\'')
                            break :blk charLiteralDiagnostic(source[err.loc.start..err.loc.end]);
                    }
                    break :blk std.fmt.allocPrint(diagnostic_arena.allocator(), "expected expression, found {s}", .{found_name}) catch "expected expression";
                },
                .expected_type => std.fmt.allocPrint(diagnostic_arena.allocator(), "expected type annotation, found {s}", .{found_name}) catch "expected type",
                .expected_identifier => std.fmt.allocPrint(diagnostic_arena.allocator(), "expected identifier, found {s}", .{found_name}) catch "expected identifier",
                .expected_package_decl => "expected package declaration",
                .expected_main_entrypoint => "expected main entrypoint",
                .expected_block => std.fmt.allocPrint(diagnostic_arena.allocator(), "expected block '{{', found {s}", .{found_name}) catch "expected block",
                .expected_string_literal => std.fmt.allocPrint(diagnostic_arena.allocator(), "expected string literal, found {s}", .{found_name}) catch "expected string literal",
                .invalid_token => blk: {
                    // Detect specific invalid token cases from source
                    if (err.loc.start < source.len) {
                        if (source[err.loc.start] == '"')
                            break :blk "unterminated string literal";
                        if (source[err.loc.start] == '\'')
                            break :blk charLiteralDiagnostic(source[err.loc.start..err.loc.end]);
                    }
                    break :blk "invalid token";
                },
                .invalid_alloc_type => "invalid alloc type: alloc() requires a slice type like '[]T'",
                .expected_asm_register => "expected register name in assembly input binding",
                .expected_arrow_right => "expected '->' in assembly input binding",
                .unexpected_eof => "unexpected end of file",
                .keyword_suggestion => {
                    // Get what the user wrote from the source
                    const wrong_kw = source[err.loc.start..@min(err.loc.end, @as(u32, @intCast(source.len)))];
                    const right_kw = if (err.expected) |exp| exp.displayName() else "'fun'";
                    const msg = std.fmt.allocPrint(diagnostic_arena.allocator(), "unknown keyword '{s}'", .{wrong_kw}) catch "unknown keyword";
                    const context = if (err.expected) |exp| switch (exp) {
                        .kw_let => "immutable variables",
                        .kw_var => "mutable variables",
                        else => "functions",
                    } else "functions";
                    const help = std.fmt.allocPrint(diagnostic_arena.allocator(), "Run uses {s} to declare {s}", .{ right_kw, context }) catch "Run uses 'fun' to declare functions";
                    const help_ann = [_]diag_mod.Annotation{
                        .{ .kind = .help, .byte_offset = 0, .end_offset = 0, .message = help },
                    };
                    const d = diag_mod.Diagnostic{
                        .severity = .@"error",
                        .byte_offset = err.loc.start,
                        .end_offset = err.loc.end,
                        .message = msg,
                        .annotations = &help_ann,
                    };
                    diag_mod.renderMapped(d, source, options.input_path, tree.files, stderr, use_color) catch {};
                    continue;
                },
                .unnecessary_semicolon => {
                    // Render as error (not warning) since it indicates language confusion
                    const help_ann = [_]diag_mod.Annotation{
                        .{ .kind = .help, .byte_offset = 0, .end_offset = 0, .message = "Run uses newlines as statement separators, not semicolons; remove the ';'" },
                    };
                    const d = diag_mod.Diagnostic{
                        .severity = .@"error",
                        .byte_offset = err.loc.start,
                        .end_offset = err.loc.end,
                        .message = "unnecessary semicolon",
                        .annotations = &help_ann,
                    };
                    diag_mod.renderMapped(d, source, options.input_path, tree.files, stderr, use_color) catch {};
                    continue;
                },
            };
            const d = diag_mod.Diagnostic{
                .severity = .@"error",
                .byte_offset = err.loc.start,
                .end_offset = err.loc.end,
                .message = message,
            };
            diag_mod.renderMapped(d, source, options.input_path, tree.files, stderr, use_color) catch {};
        }
        writeErrorSummary(stderr, tree.errors.items.len, use_color);
        return CompileError.ParseFailed;
    }

    const use_color = !options.no_color;
    try reportErrors(&program.diagnostics, tree, stderr, use_color);
    var has_main = false;
    for (tree.files) |file| {
        if (!validateFileConventions(tree, tokens, stderr, file, use_color, &has_main))
            return CompileError.ConventionFailed;
        try validateNaming(allocator, tree, tokens, stderr, file, use_color);
    }
    if (std.mem.eql(u8, program.packages.items[0].name.?, "main") and !has_main) {
        const d: diag_mod.Diagnostic = .{
            .severity = .@"error",
            .byte_offset = 0,
            .end_offset = 0,
            .message = "package main must contain `pub fun main`",
        };
        diag_mod.renderMapped(d, source, options.input_path, tree.files, stderr, use_color) catch {};
        return CompileError.ConventionFailed;
    }

    // 5. Name resolution
    var resolve_result = resolve.resolveNames(allocator, tree, tokens) catch {
        return CompileError.OutOfMemory;
    };
    defer resolve_result.deinit(allocator);

    try reportErrors(&resolve_result.diagnostics, tree, stderr, use_color);

    // 6. Type checking
    var tc_result = typecheck.typeCheck(allocator, tree, tokens, &resolve_result) catch {
        return CompileError.OutOfMemory;
    };
    defer tc_result.deinit(allocator);

    try reportErrors(&tc_result.diagnostics, tree, stderr, use_color);

    // 6b. Ownership analysis
    var own_result = ownership.analyzeOwnership(allocator, tree, tokens, &resolve_result) catch {
        return CompileError.OutOfMemory;
    };
    defer own_result.deinit();

    try reportErrors(&own_result.diagnostics, tree, stderr, use_color);

    // For "check" command, stop after semantic analysis succeeds.
    if (options.command == .check) {
        if (options.report_check_success) stdout.print("check: {s} OK ({d} nodes)\n", .{
            options.input_path,
            tree.nodes.items.len,
        }) catch {};
        return;
    }

    // 7. Lower AST to IR (with source path for debug info)
    var lower_diags = diag_mod.DiagnosticList.init(allocator);
    defer lower_diags.deinit();
    const lower_source_path: ?[]const u8 = if (options.debug) options.input_path else null;
    var module = lower_mod.lowerResolved(allocator, tree, tokens, &tc_result, lower_source_path, &lower_diags, &resolve_result) catch {
        return CompileError.OutOfMemory;
    };
    defer module.deinit(allocator);

    try reportErrors(&lower_diags, tree, stderr, use_color);

    // 7b. Constant folding
    var fold_result = const_fold.fold(allocator, &module) catch {
        return CompileError.OutOfMemory;
    };
    defer fold_result.deinit();

    try reportErrors(&fold_result.diagnostics, tree, stderr, use_color);

    // 7c. Dead code elimination
    if (options.enable_dce and !options.object_only) {
        var dce_result = dce.eliminate(allocator, &module) catch {
            return CompileError.OutOfMemory;
        };
        defer dce_result.deinit(allocator);

        const use_color_dce = !options.no_color;
        const warn_color = if (use_color_dce) diag_mod.Color.yellow else "";
        const bold_dce = if (use_color_dce) diag_mod.Color.bold else "";
        const reset_dce = if (use_color_dce) diag_mod.Color.reset else "";
        for (dce_result.warnings.items) |w| {
            switch (w.kind) {
                .unused_function => stderr.print("{s}warning{s}: {s}unused function '{s}'{s}\n", .{ warn_color, reset_dce, bold_dce, w.name, reset_dce }) catch {},
                .unused_variable => if (w.context.len > 0)
                    stderr.print("{s}warning{s}: {s}unused variable '{s}' in function '{s}'{s}\n", .{ warn_color, reset_dce, bold_dce, w.name, w.context, reset_dce }) catch {}
                else
                    stderr.print("{s}warning{s}: {s}unused variable '{s}'{s}\n", .{ warn_color, reset_dce, bold_dce, w.name, reset_dce }) catch {},
            }
        }
    }

    if (options.command == .ir) {
        module.dump(stdout) catch return error.WriteFailed;
        return;
    }

    // 8. Generate C code (with #line directives in debug mode)
    var cg = if (options.debug)
        codegen_c.CCodegen.initDebug(allocator, &module, source, options.input_path)
    else
        codegen_c.CCodegen.init(allocator, &module);
    cg.debug_files = tree.files;
    defer cg.deinit();
    const c_source = cg.generate() catch {
        return CompileError.OutOfMemory;
    };

    const stem = if (program.directory_entry) std.fs.path.basename(options.input_path) else std.fs.path.stem(options.input_path);
    const out_path = options.output_path orelse if (options.object_only)
        std.fmt.allocPrint(arena.allocator(), "{s}.o", .{stem}) catch return error.OutOfMemory
    else if (program.directory_entry) "main" else stem;
    buildNative(io, allocator, options, c_source, out_path, program.root_dir, tree.files) catch |err| {
        const reason = switch (err) {
            error.BuildPathCollision => "output path collides with another output or a source file",
            error.OutputInsideCompilerCache => "output path is inside the compiler cache",
            else => @errorName(err),
        };
        stderr.print("error: could not build '{s}' (binary '{s}'", .{ options.input_path, out_path }) catch {};
        if (options.emit_c_path) |path| stderr.print(", generated C '{s}'", .{path}) catch {};
        stderr.print("): {s}\n", .{reason}) catch {};
        return CompileError.CCompileFailed;
    };

    if (options.command == .run) {
        // Ensure binary path has ./ prefix for execution
        const needs_prefix = !std.mem.startsWith(u8, out_path, "/") and !std.mem.startsWith(u8, out_path, "./");
        const exec_path = if (needs_prefix)
            try std.fmt.allocPrint(allocator, "./{s}", .{out_path})
        else
            out_path;
        defer if (needs_prefix) allocator.free(exec_path);
        const exit_code = executeAndCleanup(io, allocator, exec_path, options.program_args) catch {
            stderr.writeAll("error: failed to execute compiled binary\n") catch {};
            return CompileError.RunFailed;
        };
        if (exit_code != 0) {
            std.process.exit(exit_code);
        }
    } else {
        stdout.print("compiled: {s}\n", .{out_path}) catch {};
    }
}

fn buildNative(io: std.Io, backing_allocator: std.mem.Allocator, options: CompileOptions, c_source: []const u8, out_path: []const u8, source_dir: []const u8, files: []const SourceFile) !void {
    var arena = std.heap.ArenaAllocator.init(backing_allocator);
    defer arena.deinit();
    const allocator = arena.allocator();
    const cwd = std.Io.Dir.cwd();

    const arch = rasm.Arch.fromBuiltin();
    const rasm_files = try rasm.discoverRasmFiles(allocator, source_dir, arch);
    std.mem.sort([]const u8, rasm_files.items, {}, stringLessThan);

    const binary = try BuildPath.init(io, allocator, out_path);
    const emit = if (options.emit_c_path) |path| try BuildPath.init(io, allocator, path) else null;
    if (emit) |dest| try dest.requireDistinct(binary);
    for (files) |file| {
        if (file.bundled) continue;
        const source = try BuildPath.init(io, allocator, file.path);
        try binary.requireDistinct(source);
        if (emit) |dest| try dest.requireDistinct(source);
    }
    for (rasm_files.items) |path| {
        const asm_input = try BuildPath.init(io, allocator, path);
        try binary.requireDistinct(asm_input);
        if (emit) |dest| try dest.requireDistinct(asm_input);
    }

    var env = try createProcessEnvMap(allocator);
    defer env.deinit();
    const cache_root = env.get("ZIG_GLOBAL_CACHE_DIR") orelse env.get("XDG_CACHE_HOME") orelse
        if (env.get("HOME")) |home| try std.fs.path.join(allocator, &.{ home, ".cache" }) else ".zig-cache";
    const cache = try std.fs.path.join(allocator, &.{ cache_root, "runlang", "generated" });
    const permissions: File.Permissions = if (@hasDecl(File.Permissions, "fromMode")) .fromMode(0o700) else .default_dir;
    _ = try cwd.createDirPathStatus(io, cache, permissions);
    const cache_path = try cwd.realPathFileAlloc(io, cache, allocator);
    try binary.requireOutsideCache(cache_path);
    if (emit) |dest| try dest.requireOutsideCache(cache_path);
    const c_path = try cacheSource(io, allocator, cache, c_source, ".c");

    var asm_files: std.ArrayList([]const u8) = .empty;
    for (rasm_files.items) |path| {
        const rasm_source = try readFile(io, allocator, path);
        var parsed = try rasm.parseRasmFile(allocator, rasm_source);
        const gas = try rasm.generateGasFile(allocator, &parsed, arch);
        try asm_files.append(allocator, try cacheSource(io, allocator, cache, gas, ".S"));
    }
    if (options.emit_c_path) |path| try cwd.copyFile(c_path, cwd, path, io, .{});

    // Find runtime: prefer pre-built library at install prefix, fall back to source compilation.
    const runtime_config: RuntimeConfig = if (findInstalledRuntime(io, allocator)) |installed|
        .{ .installed = .{ .lib_dir = installed.lib_dir, .include_dir = installed.include_dir } }
    else
        .{ .source = "src/runtime" };
    try invokeZigCC(io, allocator, c_path, out_path, runtime_config, asm_files.items, options.debug, options.object_only);
}

fn stringLessThan(_: void, left: []const u8, right: []const u8) bool {
    return std.mem.order(u8, left, right) == .lt;
}

// Existing aliases include hard links. For new destinations, resolve the parent
// first so that relative components and symlinked directories compare equally.
const BuildPath = struct {
    path: []const u8,
    inode: ?File.INode,

    fn init(io: std.Io, allocator: std.mem.Allocator, path: []const u8) !BuildPath {
        const cwd = std.Io.Dir.cwd();
        if (cwd.statFile(io, path, .{})) |st| {
            if (st.kind != .file) return error.ExpectedFile;
            return .{
                .path = try cwd.realPathFileAlloc(io, path, allocator),
                .inode = if (st.nlink > 1) st.inode else null,
            };
        } else |err| if (err != error.FileNotFound) return err;
        if (cwd.statFile(io, path, .{ .follow_symlinks = false })) |_| {
            return error.DanglingSymlink;
        } else |err| if (err != error.FileNotFound) return err;
        const parent = try cwd.realPathFileAlloc(io, std.fs.path.dirname(path) orelse ".", allocator);
        return .{ .path = try std.fs.path.join(allocator, &.{ parent, std.fs.path.basename(path) }), .inode = null };
    }

    fn requireOutsideCache(dest: BuildPath, cache: []const u8) !void {
        const parent = std.fs.path.dirname(dest.path) orelse return;
        if (pathsEqual(parent, cache)) return error.OutputInsideCompilerCache;
    }

    fn requireDistinct(a: BuildPath, b: BuildPath) !void {
        if (a.inode != null and a.inode == b.inode) return error.BuildPathCollision;
        if (pathsEqual(a.path, b.path)) return error.BuildPathCollision;
    }

    fn pathsEqual(a: []const u8, b: []const u8) bool {
        return if (builtin.os.tag == .macos or builtin.os.tag == .windows)
            std.ascii.eqlIgnoreCase(a, b)
        else
            std.mem.eql(u8, a, b);
    }
};

// zig cc and the Mach-O debug map record their input and object paths. Give
// identical bytes a stable path and publish complete files before linking.
fn cacheSource(io: std.Io, allocator: std.mem.Allocator, cache: []const u8, source: []const u8, suffix: []const u8) ![]const u8 {
    var digest: [32]u8 = undefined;
    std.crypto.hash.sha2.Sha256.hash(source, &digest, .{});
    const name = try std.fmt.allocPrint(allocator, "{x}{s}", .{ digest, suffix });
    const path = try std.fs.path.join(allocator, &.{ cache, name });
    const cwd = std.Io.Dir.cwd();
    if (cwd.access(io, path, .{})) |_| return path else |err| if (err != error.FileNotFound) return err;
    var staged = try cwd.createFileAtomic(io, path, .{});
    defer staged.deinit(io);
    try staged.file.writeStreamingAll(io, source);
    staged.link(io) catch |err| if (err != error.PathAlreadyExists) return err;
    return path;
}

fn reportErrors(list: *const diag_mod.DiagnosticList, tree: *const Ast, stderr: anytype, use_color: bool) CompileError!void {
    if (!list.hasErrors()) return;
    for (list.diagnostics.items) |d|
        diag_mod.renderMapped(d, tree.source, tree.files[0].path, tree.files, stderr, use_color) catch {};
    writeErrorSummary(stderr, countErrors(list), use_color);
    return CompileError.ParseFailed;
}

fn validateNaming(allocator: std.mem.Allocator, tree: *const Ast, tokens: []const Token, stderr: anytype, file: SourceFile, use_color: bool) CompileError!void {
    // 4. Naming conventions check
    var naming_violations = naming.checkFileNodes(allocator, file.path, tree, tokens, tree.nodes.items[file.first_node..file.end_node]) catch {
        return CompileError.OutOfMemory;
    };
    defer naming_violations.deinit(allocator);

    if (naming_violations.items.len > 0) {
        for (naming_violations.items) |violation| {
            const rule = switch (violation.tag) {
                .type_must_be_upper_camel => "type names must start with an uppercase letter and use CamelCase",
                .variable_must_be_lower_camel => "variable names must start with a lowercase letter and use camelCase",
                .file_must_be_lower_snake => "file names must start with a lowercase letter and use snake_case",
            };
            const message = std.fmt.allocPrint(allocator, "naming violation: {s}: '{s}'", .{ rule, violation.name }) catch {
                stderr.print("error: naming violation: {s}: '{s}'\n", .{ rule, violation.name }) catch {};
                continue;
            };
            defer allocator.free(message);

            if (violation.loc.start == 0 and violation.loc.end == 0) {
                // File-level violation (no source location)
                stderr.print("error: naming violation: {s}: '{s}' ({s})\n", .{
                    rule,
                    violation.name,
                    file.path,
                }) catch {};
            } else {
                // Build help annotation if we can suggest a fix
                const suggestion = naming.suggestFix(allocator, violation.name, violation.tag);
                defer if (suggestion) |s| allocator.free(s);

                var help_annotation: [1]diag_mod.Annotation = undefined;
                var annotation_slice: []const diag_mod.Annotation = &.{};

                if (suggestion) |suggested_name| {
                    const convention = switch (violation.tag) {
                        .type_must_be_upper_camel => "UpperCamelCase",
                        .variable_must_be_lower_camel => "lowerCamelCase",
                        .file_must_be_lower_snake => "lower_snake_case",
                    };
                    if (std.fmt.allocPrint(allocator, "rename to '{s}' ({s})", .{ suggested_name, convention })) |help_msg| {
                        help_annotation[0] = .{ .kind = .help, .byte_offset = 0, .end_offset = 0, .message = help_msg };
                        annotation_slice = &help_annotation;
                    } else |_| {}
                }
                defer if (annotation_slice.len > 0) allocator.free(annotation_slice[0].message);

                const short_label = switch (violation.tag) {
                    .type_must_be_upper_camel => "not UpperCamelCase",
                    .variable_must_be_lower_camel => "not lowerCamelCase",
                    .file_must_be_lower_snake => "not lower_snake_case",
                };
                const d = diag_mod.Diagnostic{
                    .severity = .@"error",
                    .byte_offset = violation.loc.start,
                    .end_offset = violation.loc.end,
                    .message = message,
                    .label = short_label,
                    .annotations = annotation_slice,
                };
                diag_mod.renderMapped(d, tree.source, file.path, tree.files, stderr, use_color) catch {};
            }
        }
        return CompileError.NamingFailed;
    }
}

fn validateFileConventions(tree: *const Ast, tokens: []const Token, stderr: anytype, file: SourceFile, use_color: bool, has_main: *bool) bool {
    const source = tree.source;
    const decl_indices = tree.extra_data.items[file.decls_start..][0..file.decls_count];
    var package_name: ?[]const u8 = null;

    for (decl_indices) |decl_idx| {
        const decl = tree.nodes.items[decl_idx];
        switch (decl.tag) {
            .package_decl => {
                package_name = tokens[decl.main_token].slice(source);
            },
            .inline_decl => {
                const inline_inner_idx = decl.data.lhs;
                if (inline_inner_idx == 0) continue;
                const inline_inner = tree.nodes.items[inline_inner_idx];
                if (inline_inner.tag == .pub_decl) {
                    const fn_idx = inline_inner.data.lhs;
                    if (fn_idx == 0) continue;
                    const fn_node = tree.nodes.items[fn_idx];
                    if (fn_node.tag == .fn_decl) {
                        const fn_tok = fn_node.main_token;
                        if (fn_tok + 1 < tokens.len and tokens[fn_tok + 1].tag == .identifier) {
                            const fn_name = tokens[fn_tok + 1].slice(source);
                            if (file.package == 0 and std.mem.eql(u8, fn_name, "main")) {
                                const tok = tokens[fn_tok + 1];
                                const d = diag_mod.Diagnostic{
                                    .severity = .@"error",
                                    .byte_offset = tok.loc.start,
                                    .end_offset = tok.loc.end,
                                    .message = "fun main cannot be inline",
                                    .label = "declared inline here",
                                };
                                diag_mod.renderMapped(d, source, file.path, tree.files, stderr, use_color) catch {};
                                return false;
                            }
                        }
                    }
                }
            },
            .pub_decl => {
                const inner_idx = decl.data.lhs;
                if (inner_idx == 0) continue;
                const inner = tree.nodes.items[inner_idx];
                if (inner.tag == .fn_decl) {
                    const fn_tok = inner.main_token;
                    if (fn_tok + 1 < tokens.len and tokens[fn_tok + 1].tag == .identifier) {
                        const fn_name = tokens[fn_tok + 1].slice(source);
                        if (file.package == 0 and std.mem.eql(u8, fn_name, "main")) {
                            const params_start = inner.data.lhs;
                            const extra = tree.extra_data.items;
                            const param_count = findParamCount(params_start, extra);
                            const main_tok = tokens[fn_tok + 1];

                            if (param_count != 0) {
                                const d = diag_mod.Diagnostic{
                                    .severity = .@"error",
                                    .byte_offset = main_tok.loc.start,
                                    .end_offset = main_tok.loc.end,
                                    .message = "fun main must take no parameters",
                                };
                                diag_mod.renderMapped(d, source, file.path, tree.files, stderr, use_color) catch {};
                                return false;
                            }

                            const receiver = extra[params_start + param_count + 1];
                            if (receiver != 0) {
                                const d = diag_mod.Diagnostic{
                                    .severity = .@"error",
                                    .byte_offset = main_tok.loc.start,
                                    .end_offset = main_tok.loc.end,
                                    .message = "fun main must not have a receiver",
                                };
                                diag_mod.renderMapped(d, source, file.path, tree.files, stderr, use_color) catch {};
                                return false;
                            }

                            const ret_type = extra[params_start + param_count + 2];
                            if (ret_type != 0) {
                                const d = diag_mod.Diagnostic{
                                    .severity = .@"error",
                                    .byte_offset = main_tok.loc.start,
                                    .end_offset = main_tok.loc.end,
                                    .message = "fun main must not have a return type",
                                };
                                diag_mod.renderMapped(d, source, file.path, tree.files, stderr, use_color) catch {};
                                return false;
                            }

                            has_main.* = true;
                        }
                    }
                }
            },
            else => {},
        }
    }

    if (package_name == null) {
        const help_ann = [_]diag_mod.Annotation{
            .{ .kind = .help, .byte_offset = 0, .end_offset = 0, .message = "add 'package <name>' as the first line of the file" },
        };
        const d = diag_mod.Diagnostic{
            .severity = .@"error",
            .byte_offset = file.start,
            .end_offset = file.start,
            .message = "missing package declaration",
            .annotations = &help_ann,
        };
        diag_mod.renderMapped(d, source, file.path, tree.files, stderr, use_color) catch {};
        return false;
    }

    return true;
}

fn countErrors(diags: *const diag_mod.DiagnosticList) usize {
    var count: usize = 0;
    for (diags.diagnostics.items) |d| {
        if (d.severity == .@"error") count += 1;
    }
    return count;
}

fn writeErrorSummary(stderr: anytype, count: usize, use_color: bool) void {
    const red = if (use_color) diag_mod.Color.red else "";
    const bold = if (use_color) diag_mod.Color.bold else "";
    const reset = if (use_color) diag_mod.Color.reset else "";
    if (count == 1) {
        stderr.print("{s}error{s}: {s}aborting due to 1 previous error{s}\n", .{ red, reset, bold, reset }) catch {};
    } else {
        stderr.print("{s}error{s}: {s}aborting due to {d} previous errors{s}\n", .{ red, reset, bold, count, reset }) catch {};
    }
}

fn findParamCount(start: u32, extra: []const u32) u32 {
    var n: u32 = 0;
    while (start + n < extra.len) {
        if (extra[start + n] == n) return n;
        n += 1;
    }
    return 0;
}

/// Invoke zig cc to compile generated C source with the runtime library.
/// `c_source_path` is the path to the generated .c file.
/// `output_path` is the desired binary output path.
/// `runtime` controls how the runtime is linked: pre-built library or source compilation.
pub fn invokeZigCC(
    io: std.Io,
    backing_allocator: std.mem.Allocator,
    c_source_path: []const u8,
    output_path: []const u8,
    runtime: RuntimeConfig,
    extra_asm_files: []const []const u8,
    debug: bool,
    object_only: bool,
) !void {
    // All argv strings built below live until the child process finishes;
    // an arena frees them in one shot instead of leaking the joins/prints.
    var arena_state = std.heap.ArenaAllocator.init(backing_allocator);
    defer arena_state.deinit();
    const allocator = arena_state.allocator();

    // Build argument list
    var args: std.ArrayList([]const u8) = .empty;
    defer args.deinit(allocator);

    var env_map = try createProcessEnvMap(backing_allocator);
    defer env_map.deinit();

    const zig_exe = try resolveZigExecutable(io, allocator, &env_map);

    try args.append(allocator, zig_exe);
    try args.append(allocator, "cc");
    try args.append(allocator, "-o");
    try args.append(allocator, output_path);
    try args.append(allocator, c_source_path);

    if (object_only) {
        const include_dir = switch (runtime) {
            .installed => |info| info.include_dir,
            .source => |dir| dir,
        };
        try args.append(allocator, "-c");
        try args.append(allocator, try std.fmt.allocPrint(allocator, "-I{s}", .{include_dir}));
    } else switch (runtime) {
        .installed => |info| {
            // Link against pre-built static runtime library
            const lib_path = try std.fs.path.join(allocator, &.{ info.lib_dir, runtime_archive });
            try args.append(allocator, lib_path);

            // Link the libxev bridge (provides run_xev_* symbols)
            const xev_lib_path = try std.fs.path.join(allocator, &.{ info.lib_dir, xev_archive });
            // Only link if the file exists (not present with legacy-poller builds)
            if (std.Io.Dir.accessAbsolute(io, xev_lib_path, .{})) |_| {
                try args.append(allocator, xev_lib_path);
            } else |_| {}

            // Include path for installed runtime headers
            const include_flag = try std.fmt.allocPrint(allocator, "-I{s}", .{info.include_dir});
            try args.append(allocator, include_flag);
        },
        .source => |runtime_dir| {
            // Compile individual runtime source files in development mode.
            // This path is exercised by unit/e2e test binaries running from
            // .zig-cache, so keep it self-contained and avoid requiring the
            // separately built libxev Zig bridge.
            const runtime_sources = [_][]const u8{
                "run_main.c",
                "run_alloc.c",
                "run_string.c",
                "run_slice.c",
                "run_os.c",
                "run_fmt.c",
                "run_scheduler.c",
                "run_chan.c",
                "run_vmem.c",
                "run_map.c",
                "run_simd.c",
                "run_numa.c",
                "run_exec.c",
                "run_signal.c",
                "run_runtime_api.c",
                "run_debug_api.c",
                "run_stacktrace.c",
                "run_poller_legacy.c",
            };

            for (&runtime_sources) |name| {
                const full_path = try std.fs.path.join(allocator, &.{ runtime_dir, name });
                try args.append(allocator, full_path);
            }

            // Platform-specific assembly for context switching
            const asm_source: ?[]const u8 = switch (@import("builtin").cpu.arch) {
                .x86_64 => "run_context_amd64.S",
                .aarch64 => "run_context_arm64.S",
                else => null,
            };
            if (asm_source) |asm_name| {
                const asm_path = try std.fs.path.join(allocator, &.{ runtime_dir, asm_name });
                try args.append(allocator, asm_path);
            }

            // Include path for runtime headers
            const include_flag = try std.fmt.allocPrint(allocator, "-I{s}", .{runtime_dir});
            try args.append(allocator, include_flag);
        },
    }

    if (!object_only) try args.appendSlice(allocator, extra_asm_files);

    // Disable stack protector — green thread context switching is
    // incompatible with stack canaries.
    try args.append(allocator, "-fno-stack-protector");

    // Probe the real machine frame before accessing it. Zig's Clang driver
    // ignores the ordinary stack-clash flag on Darwin; cc1 emits page probes.
    if (builtin.os.tag == .windows) {
        try args.append(allocator, "-mstack-arg-probe");
    } else {
        try args.appendSlice(allocator, &.{ "-Xclang", "-fstack-clash-protection" });
    }

    // Enable GNU extensions (sched_getcpu, CPU_ZERO, pthread_setaffinity_np, etc.)
    try args.append(allocator, "-D_GNU_SOURCE");

    // Debug mode: emit DWARF debug info and disable optimizations
    if (debug) {
        try args.append(allocator, "-g");
        try args.append(allocator, "-O0");
        try args.append(allocator, "-fno-inline");
    }

    if (!object_only and builtin.os.tag == .linux and runtime == .source)
        try args.append(allocator, "-lunwind");

    if (!object_only) {
        if (builtin.os.tag == .windows) {
            // IOCP support in the libxev runtime bridge.
            try args.appendSlice(allocator, &.{ "-lws2_32", "-lmswsock" });
        } else {
            try args.append(allocator, "-lpthread");
        }
    }

    var child = try std.process.spawn(io, .{
        .argv = args.items,
        .environ_map = &env_map,
        .expand_arg0 = .expand,
        .stderr = .inherit,
        .stdout = .inherit,
    });
    const term = try child.wait(io);
    if (!childExitedSuccessfully(term)) {
        return error.CCompileFailed;
    }
}

fn createProcessEnvMap(allocator: std.mem.Allocator) !std.process.Environ.Map {
    if (builtin.os.tag == .windows) {
        return try std.process.Environ.createMap(.{ .block = .global }, allocator);
    }

    var env_map = std.process.Environ.Map.init(allocator);
    errdefer env_map.deinit();
    if (builtin.link_libc) {
        var env_len: usize = 0;
        while (std.c.environ[env_len] != null) : (env_len += 1) {}
        const env_entries = try allocator.alloc([*:0]const u8, env_len);
        defer allocator.free(env_entries);
        for (env_entries, 0..) |*entry, i| {
            entry.* = std.c.environ[i].?;
        }
        try env_map.putPosixBlock(.{ .slice = env_entries });
    }
    return env_map;
}

fn resolveZigExecutable(
    io: std.Io,
    allocator: std.mem.Allocator,
    env_map: *const std.process.Environ.Map,
) ![]u8 {
    if (env_map.get("PATH")) |path| {
        var it = std.mem.tokenizeScalar(u8, path, std.fs.path.delimiter);
        const exe_name = if (builtin.os.tag == .windows) "zig.exe" else "zig";

        while (it.next()) |dir| {
            const candidate = try std.fs.path.join(allocator, &.{ dir, exe_name });
            errdefer allocator.free(candidate);

            if (std.fs.path.isAbsolute(candidate)) {
                if (std.Io.Dir.accessAbsolute(io, candidate, .{})) |_| return candidate else |_| {}
            } else {
                if (std.Io.Dir.cwd().access(io, candidate, .{})) |_| return candidate else |_| {}
            }

            allocator.free(candidate);
        }
    }

    const fallbacks: []const []const u8 = switch (builtin.os.tag) {
        .windows => &.{
            "C:\\Program Files\\zig\\zig.exe",
            "C:\\zig\\zig.exe",
        },
        else => &.{
            "/opt/homebrew/bin/zig",
            "/usr/local/bin/zig",
            "/usr/bin/zig",
        },
    };
    for (fallbacks) |candidate| {
        if (std.Io.Dir.accessAbsolute(io, candidate, .{})) |_| {
            return try allocator.dupe(u8, candidate);
        } else |_| {}
    }

    return error.FileNotFound;
}

/// Execute a compiled binary and return its exit code.
pub fn executeAndCleanup(
    io: std.Io,
    allocator: std.mem.Allocator,
    binary_path: []const u8,
    program_args: []const []const u8,
) !u8 {
    const argv = try allocator.alloc([]const u8, 1 + program_args.len);
    defer allocator.free(argv);
    argv[0] = binary_path;
    @memcpy(argv[1..], program_args);

    var child = try std.process.spawn(io, .{
        .argv = argv,
        .stderr = .inherit,
        .stdout = .inherit,
    });
    const result = try child.wait(io);

    // Clean up binary after execution for "run" command
    std.Io.Dir.cwd().deleteFile(io, binary_path) catch {};

    return childExitCode(result);
}

fn readFile(io: std.Io, allocator: std.mem.Allocator, path: []const u8) ![]const u8 {
    return try std.Io.Dir.cwd().readFileAlloc(io, path, allocator, .limited(10 * 1024 * 1024));
}

fn childExitedSuccessfully(term: std.process.Child.Term) bool {
    return switch (term) {
        .exited => |code| code == 0,
        else => false,
    };
}

fn childExitCode(term: std.process.Child.Term) u8 {
    return switch (term) {
        .exited => |code| code,
        .signal => |sig| if (@intFromEnum(sig) + 128 <= std.math.maxInt(u8)) @as(u8, @intCast(@intFromEnum(sig) + 128)) else std.math.maxInt(u8),
        .stopped, .unknown => 1,
    };
}

test "check performs semantic analysis before succeeding" {
    const allocator = std.testing.allocator;
    var tmp = std.testing.tmpDir(.{});
    defer tmp.cleanup();

    try tmp.dir.writeFile(std.testing.io, .{
        .sub_path = "bad_check.run",
        .data =
        \\package main
        \\
        \\pub fun main() {
        \\    missing()
        \\}
        ,
    });

    const path = try tmp.dir.realPathFileAlloc(std.testing.io, "bad_check.run", allocator);
    defer allocator.free(path);

    try std.testing.expectError(CompileError.ParseFailed, compile(allocator, .{
        .input_path = path,
        .command = .check,
        .no_color = true,
    }));
}
