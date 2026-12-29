const std = @import("std");
const ast = @import("ast.zig");
const Lexer = @import("lexer.zig").Lexer;
const Parser = @import("parser.zig").Parser;
const Token = @import("token.zig").Token;
const source_packages = @import("source_packages");
const imports = @import("imports.zig");
const File = @import("source_file.zig").File;
const DiagnosticList = @import("diagnostics.zig").DiagnosticList;

const Package = struct {
    name: ?[]const u8,
    loading: bool = true,
};

/// All slices and tables are owned by the caller's compilation arena.
pub const Loader = struct {
    allocator: std.mem.Allocator,
    io: std.Io,
    directory_entry: bool,
    root_dir: []const u8,
    tree: ast.Ast,
    tokens: std.ArrayList(Token) = .empty,
    source: std.ArrayList(u8) = .empty,
    files: std.ArrayList(File) = .empty,
    decls: std.ArrayList(ast.NodeIndex) = .empty,
    packages: std.ArrayList(Package) = .empty,
    package_ids: std.StringHashMapUnmanaged(usize) = .empty,
    diagnostics: DiagnosticList,

    pub fn load(allocator: std.mem.Allocator, io: std.Io, input: []const u8) !Loader {
        const cwd = std.Io.Dir.cwd();
        const stat = try cwd.statFile(io, input, .{});
        const directory = stat.kind == .directory;
        var loader: Loader = .{
            .allocator = allocator,
            .io = io,
            .directory_entry = directory,
            .root_dir = if (directory) input else std.fs.path.dirname(input) orelse ".",
            .tree = ast.Ast.init(allocator, ""),
            .diagnostics = DiagnosticList.init(allocator),
        };
        try loader.packages.append(allocator, .{ .name = null });
        if (directory) {
            try loader.readDirectory(0, input);
        } else {
            try loader.readSource(0, input);
        }
        const start: u32 = @intCast(loader.tree.extra_data.items.len);
        try loader.tree.extra_data.appendSlice(allocator, loader.decls.items);
        loader.tree.nodes.items[0].data = .{ .lhs = start, .rhs = @intCast(loader.decls.items.len) };
        loader.tree.files = loader.files.items;
        loader.tree.package_count = loader.packages.items.len;
        loader.tree.package_mode = directory or loader.tree.package_count > 1;
        return loader;
    }

    fn readDirectory(self: *Loader, package: usize, path: []const u8) anyerror!void {
        var dir = try std.Io.Dir.cwd().openDir(self.io, path, .{ .iterate = true });
        defer dir.close(self.io);
        var paths: std.ArrayList([]const u8) = .empty;
        var iter = dir.iterate();
        while (try iter.next(self.io)) |entry| {
            if (entry.kind != .file or !std.mem.endsWith(u8, entry.name, ".run") or
                std.mem.endsWith(u8, entry.name, "_test.run")) continue;
            try paths.append(self.allocator, try std.fs.path.join(self.allocator, &.{ path, entry.name }));
        }
        if (paths.items.len == 0) return error.EmptyPackage;
        std.mem.sort([]const u8, paths.items, {}, lessThan);
        for (paths.items) |file| try self.readSource(package, file);
    }

    fn lessThan(_: void, a: []const u8, b: []const u8) bool {
        return std.mem.order(u8, a, b) == .lt;
    }

    fn readSource(self: *Loader, package: usize, path: []const u8) !void {
        const bytes = try std.Io.Dir.cwd().readFileAlloc(self.io, path, self.allocator, .limited(10 * 1024 * 1024));
        return self.parseSource(package, path, bytes, false);
    }

    fn parseSource(self: *Loader, package: usize, path: []const u8, bytes: []const u8, bundled: bool) anyerror!void {
        const a = self.allocator;
        if (self.source.items.len + bytes.len + 1 > std.math.maxInt(u32)) return error.SourceTooLarge;
        const start: u32 = @intCast(self.source.items.len);
        try self.source.appendSlice(a, bytes);
        try self.source.append(a, '\n');
        self.tree.source = self.source.items;
        const first_token: u32 = @intCast(self.tokens.items.len);
        var lexer = Lexer.init(bytes);
        while (true) {
            var tok = lexer.next();
            tok.loc.start += start;
            tok.loc.end += start;
            try self.tokens.append(a, tok);
            if (tok.tag == .eof) break;
        }

        const first_node: u32 = @intCast(self.tree.nodes.items.len);
        var parser: Parser = .{
            .tokens = self.tokens.items,
            .pos = first_token,
            .source = self.tree.source,
            .tree = self.tree,
            .package_name_tok = null,
            .allow_struct_literals = true,
        };
        const declarations = try parser.parseFile();
        self.tree = parser.tree;
        const root = self.tree.nodes.items[0].data;
        const file: File = .{
            .source = bytes,
            .bundled = bundled,
            .path = path,
            .start = start,
            .package = package,
            .first_node = first_node,
            .end_node = @intCast(self.tree.nodes.items.len),
            .decls_start = root.lhs,
            .decls_count = root.rhs,
        };
        try self.files.append(a, file);
        // Recursive loads append to (and may relocate) AST storage.
        const first_decl = self.decls.items.len;
        try self.decls.appendSlice(a, declarations);
        const end_decl = self.decls.items.len;
        if (self.tree.errors.items.len != 0) return;
        var saw_package = false;
        for (first_decl..end_decl) |i| {
            const idx = self.decls.items[i];
            const node = self.tree.nodes.items[idx];
            const tok = self.tokens.items[node.main_token];
            const raw = bytes[tok.loc.start - start .. tok.loc.end - start];
            if (node.tag == .package_decl) {
                if (saw_package) try self.diagnostics.addError(tok.loc.start, tok.loc.end, "duplicate package declaration");
                saw_package = true;
                if (self.packages.items[package].name) |expected| {
                    if (!std.mem.eql(u8, raw, expected))
                        try self.diagnostics.addErrorFmt(tok.loc.start, tok.loc.end, "expected package '{s}', found '{s}'", .{ expected, raw });
                } else self.packages.items[package].name = raw;
            } else if (node.tag == .import_decl) {
                try self.loadImport(idx, raw[1 .. raw.len - 1], tok.loc);
            } else if (package != 0) {
                var inner = node;
                while (inner.tag == .inline_decl or inner.tag == .pub_decl) inner = self.tree.nodes.items[inner.data.lhs];
                switch (inner.tag) {
                    .fn_decl, .struct_decl, .type_decl, .type_alias, .interface_decl, .let_decl, .var_decl => {},
                    else => try self.diagnostics.addError(tok.loc.start, tok.loc.end, "unsupported declaration in local imported package"),
                }
            }
        }
    }

    fn loadImport(self: *Loader, node: ast.NodeIndex, path: []const u8, loc: Token.Loc) !void {
        const standard_source = source_packages.lookup(path);
        if (standard_source == null and imports.isKnown(path)) return;
        var components = std.mem.splitScalar(u8, path, '/');
        while (components.next()) |part| {
            if (part.len == 0 or std.mem.eql(u8, part, ".") or std.mem.eql(u8, part, "..") or
                std.mem.indexOfAny(u8, part, "\\:") != null)
            {
                return self.diagnostics.addErrorFmt(loc.start, loc.end, "invalid local import path '{s}'", .{path});
            }
        }
        const result = try self.package_ids.getOrPut(self.allocator, path);
        const id = if (result.found_existing) result.value_ptr.* else self.packages.items.len;
        try self.tree.import_targets.put(self.allocator, node, id);
        if (result.found_existing) {
            if (self.packages.items[id].loading)
                try self.diagnostics.addErrorFmt(loc.start, loc.end, "import cycle through '{s}'", .{path});
            return;
        }
        result.value_ptr.* = id;
        try self.packages.append(self.allocator, .{ .name = std.fs.path.basenamePosix(path) });
        if (standard_source) |file| {
            try self.parseSource(id, file.path, file.source, true);
            self.packages.items[id].loading = false;
            return;
        }
        const directory = try std.fs.path.join(self.allocator, &.{ self.root_dir, path });
        self.readDirectory(id, directory) catch |err| {
            if (err == error.OutOfMemory) return error.OutOfMemory;
            try self.diagnostics.addErrorFmt(loc.start, loc.end, "cannot resolve import '{s}': {s}", .{ path, @errorName(err) });
        };
        self.packages.items[id].loading = false;
    }
};
