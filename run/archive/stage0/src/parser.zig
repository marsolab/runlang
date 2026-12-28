const std = @import("std");
const Token = @import("token.zig").Token;
const Tag = Token.Tag;
const Lexer = @import("lexer.zig").Lexer;
const ast = @import("ast.zig");
const Ast = ast.Ast;
const Node = ast.Node;
const NodeIndex = ast.NodeIndex;
const null_node = ast.null_node;

pub const Parser = struct {
    tokens: []const Token,
    pos: u32,
    source: []const u8,
    tree: Ast,
    allow_struct_literals: bool,
    package_name_tok: ?u32,

    pub const Error = error{OutOfMemory};

    pub fn init(allocator: std.mem.Allocator, tokens: []const Token, source: []const u8) Parser {
        return .{
            .tokens = tokens,
            .pos = 0,
            .source = source,
            .tree = Ast.init(allocator, source),
            .allow_struct_literals = true,
            .package_name_tok = null,
        };
    }

    pub fn deinit(self: *Parser) void {
        self.tree.deinit();
    }

    /// Parse the full source file into a list of top-level declaration node indices.
    pub fn parseFile(self: *Parser) ![]const NodeIndex {
        var decls: std.ArrayList(NodeIndex) = .empty;
        defer decls.deinit(self.tree.allocator);

        self.skipNewlines();

        var package_decl: NodeIndex = null_node;
        if (self.peekTag() == .kw_package) {
            package_decl = try self.parsePackageDecl();
        }

        while (!self.isAtEnd()) {
            if (self.peekTag() == .newline) {
                self.advance();
                continue;
            }
            const decl = try self.parseTopLevel();
            if (decl != null_node) {
                try decls.append(self.tree.allocator, decl);
            }
        }

        if (package_decl != null_node) {
            try decls.insert(self.tree.allocator, 0, package_decl);
        }

        // Store all top-level declarations in extra_data
        const start: u32 = @intCast(self.tree.extra_data.items.len);
        for (decls.items) |d| {
            _ = try self.tree.addExtra(d);
        }
        const count: u32 = @intCast(decls.items.len);

        // Update the root node
        self.tree.nodes.items[0] = .{
            .tag = .root,
            .main_token = 0,
            .data = .{ .lhs = start, .rhs = count },
        };

        return self.tree.extra_data.items[start .. start + count];
    }

    // --- Top-level parsing ---

    fn parsePackageDecl(self: *Parser) Error!NodeIndex {
        if (self.peekTag() != .kw_package) return null_node;

        self.advance(); // consume package

        // Accept keywords as package names (e.g., "package asm")
        if (self.peekTag() != .identifier and !self.peekTag().isKeyword()) {
            try self.addError(.expected_identifier, self.currentLoc(), null);
            return null_node;
        }

        const pkg_tok = self.pos;
        self.advance(); // consume package name

        self.package_name_tok = pkg_tok;

        const package_node = try self.tree.addNode(.{
            .tag = .package_decl,
            .main_token = pkg_tok,
            .data = .{ .lhs = null_node, .rhs = null_node },
        });
        self.skipNewlines();
        return package_node;
    }

    fn parseTopLevel(self: *Parser) Error!NodeIndex {
        return switch (self.peekTag()) {
            .kw_pub => self.parsePubDecl(),
            .kw_inline => self.parseInlineDecl(),
            .kw_fun => self.parseFnDecl(),
            .kw_interface => self.parseInterfaceDeclShorthand(),
            .kw_type => self.parseTypeAlias(),
            .kw_package => self.parsePackageDecl(),
            .kw_import => self.parseImportDecl(),
            .kw_var => self.parseVarDecl(),
            .kw_let => self.parseLetDecl(),
            .identifier => blk: {
                const name = self.tokens[self.pos].slice(self.source);
                // Check for keyword confusion from other languages
                if (std.mem.eql(u8, name, "func") or
                    std.mem.eql(u8, name, "function") or
                    std.mem.eql(u8, name, "def"))
                {
                    try self.addError(.keyword_suggestion, self.currentLoc(), .kw_fun);
                    // Skip to next newline to avoid cascade errors
                    while (!self.isAtEnd() and self.peekTag() != .newline) {
                        self.advance();
                    }
                    break :blk null_node;
                }
                break :blk switch (self.peekTagAt(1)) {
                    .kw_struct => self.parseStructDecl(),
                    .kw_interface => self.parseNamedInterfaceDecl(),
                    else => {
                        try self.addError(.expected_expression, self.currentLoc(), null);
                        self.advance();
                        return null_node;
                    },
                };
            },
            else => {
                try self.addError(.expected_expression, self.currentLoc(), null);
                self.advance();
                return null_node;
            },
        };
    }

    fn parsePubDecl(self: *Parser) Error!NodeIndex {
        const pub_tok = self.pos;
        self.expect(.kw_pub);

        const inner = switch (self.peekTag()) {
            .kw_fun => try self.parseFnDecl(),
            .kw_interface => try self.parseInterfaceDeclShorthand(),
            .kw_type => try self.parseTypeAlias(),
            .kw_package => blk: {
                try self.addError(.expected_expression, self.currentLoc(), null);
                break :blk null_node;
            },
            .kw_var => try self.parseVarDecl(),
            .kw_let => try self.parseLetDecl(),
            .identifier => blk2: {
                const pub_name = self.tokens[self.pos].slice(self.source);
                if (std.mem.eql(u8, pub_name, "func") or
                    std.mem.eql(u8, pub_name, "function") or
                    std.mem.eql(u8, pub_name, "def"))
                {
                    try self.addError(.keyword_suggestion, self.currentLoc(), .kw_fun);
                    while (!self.isAtEnd() and self.peekTag() != .newline) {
                        self.advance();
                    }
                    break :blk2 null_node;
                }
                break :blk2 switch (self.peekTagAt(1)) {
                    .kw_struct => try self.parseStructDecl(),
                    .kw_interface => try self.parseNamedInterfaceDecl(),
                    else => blk3: {
                        try self.addError(.expected_expression, self.currentLoc(), null);
                        break :blk3 null_node;
                    },
                };
            },
            else => blk: {
                try self.addError(.expected_expression, self.currentLoc(), null);
                break :blk null_node;
            },
        };

        return self.tree.addNode(.{
            .tag = .pub_decl,
            .main_token = pub_tok,
            .data = .{ .lhs = inner, .rhs = null_node },
        });
    }

    fn parseInlineDecl(self: *Parser) Error!NodeIndex {
        const inline_tok = self.pos;
        self.expect(.kw_inline);

        const inner = switch (self.peekTag()) {
            .kw_fun => try self.parseFnDecl(),
            .kw_pub => try self.parsePubDecl(),
            else => blk: {
                try self.addError(.expected_expression, self.currentLoc(), null);
                break :blk null_node;
            },
        };

        return self.tree.addNode(.{
            .tag = .inline_decl,
            .main_token = inline_tok,
            .data = .{ .lhs = inner, .rhs = null_node },
        });
    }

    fn parseFnDecl(self: *Parser) Error!NodeIndex {
        const fn_tok = self.pos;
        self.expect(.kw_fun);

        // Check for method receiver: fn (p: &Type) name(...)
        var receiver_node: NodeIndex = null_node;
        if (self.peekTag() == .l_paren) {
            receiver_node = try self.parseReceiver();
        }

        // Function name
        if (!self.isNameToken(self.peekTag())) {
            try self.addError(.expected_identifier, self.currentLoc(), null);
            return null_node;
        }
        self.advance(); // consume name

        // Parameters
        const params_start = try self.parseParamList();

        // Reserve extra_data slots for receiver and return type immediately
        // after the param list so the layout is always:
        //   [param1, ..., paramN, count, receiver_node, ret_type]
        // Parsing the return type or body could append to extra_data,
        // so we reserve now and patch later to keep the layout contiguous.
        const receiver_slot = try self.tree.addExtra(null_node);
        const ret_type_slot = try self.tree.addExtra(null_node);

        // Return type (optional - if next token starts a type, parse it)
        var ret_type: NodeIndex = null_node;
        if (self.isTypeStart()) {
            ret_type = try self.parseType();
        }

        self.skipNewlines();

        // Body
        var body: NodeIndex = null_node;
        if (self.peekTag() == .l_brace) {
            body = try self.parseBlock();
        }

        // Patch the reserved slots
        self.tree.extra_data.items[receiver_slot] = receiver_node;
        self.tree.extra_data.items[ret_type_slot] = ret_type;

        return self.tree.addNode(.{
            .tag = .fn_decl,
            .main_token = fn_tok,
            .data = .{ .lhs = params_start, .rhs = body },
        });
    }

    fn parseReceiver(self: *Parser) Error!NodeIndex {
        self.expect(.l_paren);

        // receiver name
        if (!self.isNameToken(self.peekTag())) {
            try self.addError(.expected_identifier, self.currentLoc(), null);
            return null_node;
        }
        const tok = self.pos; // points to receiver name identifier
        self.advance(); // consume name

        // Optional colon between name and type
        if (self.peekTag() == .colon) self.advance();

        // receiver type
        const type_node = try self.parseType();

        self.expectToken(.r_paren);

        return self.tree.addNode(.{
            .tag = .receiver,
            .main_token = tok,
            .data = .{ .lhs = type_node, .rhs = null_node },
        });
    }

    fn parseParamList(self: *Parser) Error!u32 {
        self.expectToken(.l_paren);

        // Collect params first — parseParam calls parseType which could
        // trigger type_anon_struct, adding to extra_data.
        var params: std.ArrayList(NodeIndex) = .empty;
        defer params.deinit(self.tree.allocator);

        while (self.peekTag() != .r_paren and !self.isAtEnd()) {
            if (params.items.len > 0) {
                self.expectToken(.comma);
                self.skipNewlines();
                if (self.peekTag() == .r_paren) break;
            }
            const start_pos = self.pos;
            const param = try self.parseParam();
            if (param != null_node) {
                try params.append(self.tree.allocator, param);
            }
            self.recoverLoopProgress(start_pos);
        }
        self.expectToken(.r_paren);

        const start: u32 = @intCast(self.tree.extra_data.items.len);
        for (params.items) |p| {
            _ = try self.tree.addExtra(p);
        }
        _ = try self.tree.addExtra(@as(NodeIndex, @intCast(params.items.len)));
        return start;
    }

    fn parseParam(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        if (!self.isNameToken(self.peekTag())) {
            try self.addError(.expected_identifier, self.currentLoc(), null);
            return null_node;
        }
        self.advance(); // param name
        // Optional colon between name and type
        if (self.peekTag() == .colon) self.advance();
        // Check for variadic parameter: name ...Type
        if (self.peekTag() == .ellipsis) {
            self.advance(); // consume ...
            const type_node = try self.parseType();
            return self.tree.addNode(.{
                .tag = .variadic_param,
                .main_token = tok,
                .data = .{ .lhs = type_node, .rhs = null_node },
            });
        }
        const type_node = try self.parseType();
        return self.tree.addNode(.{
            .tag = .param,
            .main_token = tok,
            .data = .{ .lhs = type_node, .rhs = null_node },
        });
    }

    fn parseFnTypeParamList(self: *Parser) Error!u32 {
        self.expectToken(.l_paren);

        var params: std.ArrayList(NodeIndex) = .empty;
        defer params.deinit(self.tree.allocator);

        while (self.peekTag() != .r_paren and !self.isAtEnd()) {
            if (params.items.len > 0) {
                self.expectToken(.comma);
                self.skipNewlines();
                if (self.peekTag() == .r_paren) break;
            }
            const start_pos = self.pos;
            const param = try self.parseFnTypeParam();
            if (param != null_node) {
                try params.append(self.tree.allocator, param);
            }
            self.recoverLoopProgress(start_pos);
        }
        self.expectToken(.r_paren);

        const start: u32 = @intCast(self.tree.extra_data.items.len);
        for (params.items) |p| {
            _ = try self.tree.addExtra(p);
        }
        _ = try self.tree.addExtra(@as(NodeIndex, @intCast(params.items.len)));
        return start;
    }

    fn parseFnTypeParam(self: *Parser) Error!NodeIndex {
        const tok = self.pos;

        if (self.isNameToken(self.peekTag()) and !self.isUnnamedFnTypeParam()) {
            self.advance();
            if (self.peekTag() == .colon) self.advance();
            if (self.peekTag() == .ellipsis) {
                self.advance();
                const type_node = try self.parseType();
                return self.tree.addNode(.{
                    .tag = .variadic_param,
                    .main_token = tok,
                    .data = .{ .lhs = type_node, .rhs = null_node },
                });
            }
            const type_node = try self.parseType();
            return self.tree.addNode(.{
                .tag = .param,
                .main_token = tok,
                .data = .{ .lhs = type_node, .rhs = null_node },
            });
        }

        if (!self.isTypeStart()) {
            try self.addError(.expected_type, self.currentLoc(), null);
            return null_node;
        }

        if (self.peekTag() == .ellipsis) {
            self.advance();
            const type_node = try self.parseType();
            return self.tree.addNode(.{
                .tag = .variadic_param,
                .main_token = tok,
                .data = .{ .lhs = type_node, .rhs = null_node },
            });
        }

        const type_node = try self.parseType();
        return self.tree.addNode(.{
            .tag = .param,
            .main_token = tok,
            .data = .{ .lhs = type_node, .rhs = null_node },
        });
    }

    fn isUnnamedFnTypeParam(self: *const Parser) bool {
        if (self.peekTag() != .identifier) return false;

        var idx = self.pos + 1;
        while (idx + 1 < self.tokens.len and self.tokens[idx].tag == .dot and self.tokens[idx + 1].tag == .identifier) {
            idx += 2;
        }

        if (idx < self.tokens.len and self.tokens[idx].tag == .question) {
            idx += 1;
        }

        if (idx >= self.tokens.len) return false;
        return self.tokens[idx].tag == .comma or self.tokens[idx].tag == .r_paren;
    }

    /// Parse an `implements(...)` or `implements { ... }` block.
    /// Writes [implements_count, iface1, ..., ifaceN] into extra_data.
    /// Returns the extra_data start index.
    fn parseImplementsBlock(self: *Parser) Error!u32 {
        const impl_start: u32 = @intCast(self.tree.extra_data.items.len);
        var implements_count: u32 = 0;
        // Reserve slot for implements_count
        const count_slot = try self.tree.addExtra(0);
        _ = count_slot;

        if (self.peekTag() == .kw_implements) {
            self.advance(); // consume 'implements'
            self.skipNewlines();
            const close_tag: Tag = if (self.peekTag() == .l_paren) blk: {
                self.advance();
                break :blk .r_paren;
            } else if (self.peekTag() == .l_brace) blk: {
                self.advance();
                break :blk .r_brace;
            } else blk: {
                try self.addError(.expected_token, self.currentLoc(), .l_brace);
                break :blk .r_brace;
            };
            self.skipNewlines();

            while (self.peekTag() != close_tag and !self.isAtEnd()) {
                self.skipNewlines();
                if (self.peekTag() == close_tag) break;

                if (!self.isNameToken(self.peekTag())) {
                    try self.addError(.expected_identifier, self.currentLoc(), null);
                    break;
                }
                const iface_node = try self.parseTypeNamePath();
                _ = try self.tree.addExtra(iface_node);
                implements_count += 1;

                self.skipNewlines();
                if (self.peekTag() == .comma) self.advance();
                self.skipNewlines();
            }
            self.expectToken(close_tag);
            self.skipNewlines();
        }
        // Patch the implements count
        self.tree.extra_data.items[impl_start] = implements_count;
        return impl_start;
    }

    fn parseStructDecl(self: *Parser) Error!NodeIndex {
        // Name struct { ... }
        const tok = self.pos; // points to the name identifier
        if (!self.isNameToken(self.peekTag())) {
            try self.addError(.expected_identifier, self.currentLoc(), null);
            return null_node;
        }
        self.advance(); // consume name
        self.expect(.kw_struct);

        self.skipNewlines();
        self.expectToken(.l_brace);
        self.skipNewlines();

        const start = try self.parseImplementsBlock();

        // Collect fields first — parseFieldDecl can call parseExpr for default
        // values, which may recursively add to extra_data.
        var field_nodes: std.ArrayList(NodeIndex) = .empty;
        defer field_nodes.deinit(self.tree.allocator);

        while (self.peekTag() != .r_brace and !self.isAtEnd()) {
            self.skipNewlines();
            if (self.peekTag() == .r_brace) break;

            const start_pos = self.pos;
            const field = try self.parseFieldDecl();
            if (field != null_node) {
                try field_nodes.append(self.tree.allocator, field);
            }
            self.recoverLoopProgress(start_pos);

            self.skipNewlines();
            // Optional comma between fields
            if (self.peekTag() == .comma) self.advance();
            self.skipNewlines();
        }
        self.expectToken(.r_brace);

        const impl_end = start + 1 + self.tree.extra_data.items[start];
        var fields_header = start;
        if (impl_end != self.tree.extra_data.items.len) {
            fields_header = @intCast(self.tree.extra_data.items.len);
            for (start..impl_end) |i| _ = try self.tree.addExtra(self.tree.extra_data.items[i]);
        }
        for (field_nodes.items) |f| {
            _ = try self.tree.addExtra(f);
        }

        return self.tree.addNode(.{
            .tag = .struct_decl,
            .main_token = tok,
            .data = .{ .lhs = fields_header, .rhs = @as(NodeIndex, @intCast(field_nodes.items.len)) },
        });
    }

    fn parseFieldDecl(self: *Parser) Error!NodeIndex {
        // Keywords can also be field names (e.g. `pub bool`).
        if (self.peekTag() == .kw_pub and self.isNameToken(self.peekTagAt(1)) and
            (self.peekTagAt(2) == .colon or isTypeStartTag(self.peekTagAt(2))))
            self.advance();
        const tok = self.pos;
        if (!self.isNameToken(self.peekTag())) {
            try self.addError(.expected_identifier, self.currentLoc(), null);
            return null_node;
        }
        self.advance(); // field name
        // Optional colon between name and type
        if (self.peekTag() == .colon) self.advance();
        const type_node = try self.parseType();

        // Optional default value
        var default_val: NodeIndex = null_node;
        if (self.peekTag() == .equal) {
            self.advance();
            default_val = try self.parseExpr();
        }

        return self.tree.addNode(.{
            .tag = .field_decl,
            .main_token = tok,
            .data = .{ .lhs = type_node, .rhs = default_val },
        });
    }

    /// Parse interface body after `type Name` has already been consumed.
    /// `type_tok` points to the `kw_type` token (name is at type_tok + 1).
    fn parseInterfaceBody(self: *Parser, type_tok: u32) Error!NodeIndex {
        self.expect(.kw_interface);
        return self.parseInterfaceBlock(type_tok);
    }

    fn parseInterfaceDeclShorthand(self: *Parser) Error!NodeIndex {
        const interface_tok = self.pos;
        self.expect(.kw_interface);

        if (!self.isNameToken(self.peekTag())) {
            try self.addError(.expected_identifier, self.currentLoc(), null);
            return null_node;
        }
        self.advance();

        return self.parseInterfaceBlock(interface_tok);
    }

    fn parseNamedInterfaceDecl(self: *Parser) Error!NodeIndex {
        const name_tok = self.pos;
        if (!self.isNameToken(self.peekTag())) {
            try self.addError(.expected_identifier, self.currentLoc(), null);
            return null_node;
        }
        self.advance();
        self.expect(.kw_interface);
        return self.parseInterfaceBlock(name_tok);
    }

    fn parseInterfaceBlock(self: *Parser, main_tok: u32) Error!NodeIndex {
        self.skipNewlines();
        self.expectToken(.l_brace);
        self.skipNewlines();

        // Collect method sigs first — parseMethodSig calls parseParamList
        // which appends to extra_data.
        var methods: std.ArrayList(NodeIndex) = .empty;
        defer methods.deinit(self.tree.allocator);

        while (self.peekTag() != .r_brace and !self.isAtEnd()) {
            self.skipNewlines();
            if (self.peekTag() == .r_brace) break;
            const start_pos = self.pos;
            const method = try self.parseMethodSig();
            if (method != null_node) {
                try methods.append(self.tree.allocator, method);
            }
            self.recoverLoopProgress(start_pos);
            self.skipNewlines();
        }
        self.expectToken(.r_brace);

        const start: u32 = @intCast(self.tree.extra_data.items.len);
        for (methods.items) |m| {
            _ = try self.tree.addExtra(m);
        }

        return self.tree.addNode(.{
            .tag = .interface_decl,
            .main_token = main_tok,
            .data = .{ .lhs = start, .rhs = @as(NodeIndex, @intCast(methods.items.len)) },
        });
    }

    /// Parse a bare method signature: `name(params) ret_type`
    fn parseMethodSig(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        if (!self.isNameToken(self.peekTag())) {
            try self.addError(.expected_identifier, self.currentLoc(), null);
            return null_node;
        }
        self.advance(); // consume method name

        // Parameters
        const params_start = try self.parseParamList();

        // Parsing a compound result may itself append to extra_data.
        const ret_slot = try self.tree.addExtra(null_node);
        if (self.isTypeStart()) {
            const ret_type = try self.parseType();
            self.tree.extra_data.items[ret_slot] = ret_type;
        }

        return self.tree.addNode(.{
            .tag = .method_sig,
            .main_token = tok,
            .data = .{ .lhs = params_start, .rhs = null_node },
        });
    }

    fn parseTypeAlias(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expect(.kw_type);

        if (!self.isNameToken(self.peekTag())) {
            try self.addError(.expected_identifier, self.currentLoc(), null);
            return null_node;
        }
        self.advance(); // type name

        // Interface declaration: type Name interface { ... }
        if (self.peekTag() == .kw_interface) {
            return self.parseInterfaceBody(tok);
        }

        // Disambiguate: `type Name = .variants` (sum type) vs `type Name <type>` (type decl)
        if (self.peekTag() == .equal) {
            self.advance(); // consume '='

            if (self.peekTag() == .dot) {
                // Parse sum type variants: .loading | .ready(Data) | .error(string)
                var variants: std.ArrayList(NodeIndex) = .empty;
                defer variants.deinit(self.tree.allocator);

                const first_variant = try self.parseVariantDef();
                try variants.append(self.tree.allocator, first_variant);

                while (true) {
                    self.skipNewlines();
                    if (self.peekTag() != .pipe) break;
                    self.advance();
                    self.skipNewlines();
                    const v = try self.parseVariantDef();
                    try variants.append(self.tree.allocator, v);
                }

                const start: u32 = @intCast(self.tree.extra_data.items.len);
                for (variants.items) |vv| {
                    _ = try self.tree.addExtra(vv);
                }
                const count: u32 = @intCast(variants.items.len);

                return self.tree.addNode(.{
                    .tag = .type_alias,
                    .main_token = tok,
                    .data = .{ .lhs = start, .rhs = count },
                });
            }
        }

        // Simple type declaration: `type Name <type>` or `type Name <type> { implements(...) }`
        if (!self.isTypeStart()) {
            try self.addError(.expected_type, self.currentLoc(), null);
            return null_node;
        }
        const type_node = try self.parseType();

        // Parse optional implements block for newtypes
        self.skipNewlines();
        var implements_rhs: NodeIndex = null_node;
        if (self.peekTag() == .l_brace) {
            self.advance(); // consume '{'
            self.skipNewlines();

            const impl_start = try self.parseImplementsBlock();
            // Bias by +1 so that extra_data index 0 is distinguishable from null_node (0)
            implements_rhs = impl_start + 1;

            self.expectToken(.r_brace);
        }

        return self.tree.addNode(.{
            .tag = .type_decl,
            .main_token = tok,
            .data = .{ .lhs = type_node, .rhs = implements_rhs },
        });
    }

    fn parseVariantDef(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expectToken(.dot);
        if (!self.isVariantNameToken(self.peekTag())) {
            try self.addError(.expected_identifier, self.currentLoc(), null);
            return null_node;
        }
        self.advance(); // variant name

        var data_type: NodeIndex = null_node;
        if (self.peekTag() == .l_paren) {
            self.advance();
            data_type = try self.parseType();
            self.expectToken(.r_paren);
        }

        return self.tree.addNode(.{
            .tag = .variant,
            .main_token = tok,
            .data = .{ .lhs = data_type, .rhs = null_node },
        });
    }

    fn parseImportDecl(self: *Parser) Error!NodeIndex {
        _ = self.pos; // skip import keyword position
        self.expect(.kw_import);

        if (self.peekTag() != .string_literal) {
            try self.addError(.expected_expression, self.currentLoc(), null);
            return null_node;
        }
        const str_tok = self.pos;
        self.advance();

        return self.tree.addNode(.{
            .tag = .import_decl,
            .main_token = str_tok,
            .data = .{ .lhs = null_node, .rhs = null_node },
        });
    }

    fn parseVarDecl(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expect(.kw_var);

        if (self.peekTag() != .identifier) {
            try self.addError(.expected_identifier, self.currentLoc(), null);
            return null_node;
        }
        self.advance();

        // Optional type
        var type_node: NodeIndex = null_node;
        if (self.isTypeStart()) {
            type_node = try self.parseType();
        }

        // Optional initializer
        var init_expr: NodeIndex = null_node;
        if (self.peekTag() == .equal) {
            self.advance();
            init_expr = try self.parseExpr();
        }

        return self.tree.addNode(.{
            .tag = .var_decl,
            .main_token = tok,
            .data = .{ .lhs = type_node, .rhs = init_expr },
        });
    }

    fn parseLetDecl(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expect(.kw_let);

        if (self.peekTag() != .identifier) {
            try self.addError(.expected_identifier, self.currentLoc(), null);
            return null_node;
        }
        self.advance();

        // Optional type
        var type_node: NodeIndex = null_node;
        if (self.isTypeStart()) {
            type_node = try self.parseType();
        }

        // Required initializer — immutable variables must be initialized
        self.expectToken(.equal);
        const init_expr = try self.parseExpr();

        return self.tree.addNode(.{
            .tag = .let_decl,
            .main_token = tok,
            .data = .{ .lhs = type_node, .rhs = init_expr },
        });
    }

    // --- Statements ---

    fn parseStmt(self: *Parser) Error!NodeIndex {
        // Check for common keyword mistakes at statement level
        if (self.peekTag() == .identifier) {
            const stmt_name = self.tokens[self.pos].slice(self.source);
            if (std.mem.eql(u8, stmt_name, "const")) {
                try self.addError(.keyword_suggestion, self.currentLoc(), .kw_let);
                // Skip to newline to avoid cascading errors
                while (!self.isAtEnd() and self.peekTag() != .newline) {
                    self.advance();
                }
                return null_node;
            }
        }
        return switch (self.peekTag()) {
            .kw_return => self.parseReturn(),
            .kw_defer => self.parseDefer(),
            .kw_break => self.parseBreak(),
            .kw_continue => self.parseContinue(),
            .kw_if => self.parseIf(),
            .kw_for => self.parseFor(),
            .kw_switch => self.parseSwitch(),
            .kw_var => self.parseVarDecl(),
            .kw_let => self.parseLetDecl(),
            .kw_run => self.parseRun(),
            else => self.parseExprOrAssign(),
        };
    }

    fn parseReturn(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expect(.kw_return);
        var expr: NodeIndex = null_node;
        if (self.peekTag() != .newline and self.peekTag() != .r_brace and !self.isAtEnd()) {
            expr = try self.parseExpr();
        }
        return self.tree.addNode(.{
            .tag = .return_stmt,
            .main_token = tok,
            .data = .{ .lhs = expr, .rhs = null_node },
        });
    }

    fn parseDefer(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expect(.kw_defer);
        const expr = try self.parseExpr();
        return self.tree.addNode(.{
            .tag = .defer_stmt,
            .main_token = tok,
            .data = .{ .lhs = expr, .rhs = null_node },
        });
    }

    fn parseBreak(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expect(.kw_break);
        return self.tree.addNode(.{
            .tag = .break_stmt,
            .main_token = tok,
            .data = .{ .lhs = null_node, .rhs = null_node },
        });
    }

    fn parseContinue(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expect(.kw_continue);
        return self.tree.addNode(.{
            .tag = .continue_stmt,
            .main_token = tok,
            .data = .{ .lhs = null_node, .rhs = null_node },
        });
    }

    fn parseRun(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expect(.kw_run);

        // Check for run(node: N) syntax for NUMA affinity
        var node_expr: NodeIndex = null_node;
        if (self.peekTag() == .l_paren) {
            // Look ahead to see if this is run(node: ...) or run(func_call)
            // Pattern: ( identifier : expr )
            if (self.peekTagAt(1) == .identifier and self.peekTagAt(2) == .colon) {
                const ident_tok = self.pos + 1;
                const ident_loc = self.tokens[ident_tok].loc;
                const ident_text = self.source[ident_loc.start..ident_loc.end];
                if (std.mem.eql(u8, ident_text, "node")) {
                    self.advance(); // consume (
                    self.advance(); // consume 'node'
                    self.advance(); // consume :
                    node_expr = try self.parseExpr();
                    self.expectToken(.r_paren);
                }
            }
        }

        const expr = try self.parseExpr();
        return self.tree.addNode(.{
            .tag = .run_stmt,
            .main_token = tok,
            .data = .{ .lhs = expr, .rhs = node_expr },
        });
    }

    fn parseIf(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expect(.kw_if);
        const prev_allow_struct_literals = self.allow_struct_literals;
        self.allow_struct_literals = false;
        const condition = try self.parseExpr();
        self.allow_struct_literals = prev_allow_struct_literals;

        // Ternary form: if cond :: then_expr else else_expr
        if (self.peekTag() == .colon_colon) {
            return self.parseIfExprRest(tok, condition);
        }

        self.skipNewlines();
        const then_block = try self.parseBlock();

        var else_node: NodeIndex = null_node;
        self.skipNewlines();
        if (self.peekTag() == .kw_else) {
            self.advance();
            self.skipNewlines();
            if (self.peekTag() == .kw_if) {
                else_node = try self.parseIf();
            } else {
                else_node = try self.parseBlock();
            }
        }

        // Store then and else in extra_data so both are retrievable
        const start: u32 = @intCast(self.tree.extra_data.items.len);
        _ = try self.tree.addExtra(then_block);
        _ = try self.tree.addExtra(else_node);

        return self.tree.addNode(.{
            .tag = .if_stmt,
            .main_token = tok,
            .data = .{ .lhs = condition, .rhs = start },
        });
    }

    /// Parse the rest of a ternary if-expression after condition has been parsed.
    /// Expects `::` as the current token.
    fn parseIfExprRest(self: *Parser, tok: u32, condition: NodeIndex) Error!NodeIndex {
        self.expectToken(.colon_colon);
        const then_expr = try self.parseExpr();
        self.expectToken(.kw_else);
        const else_expr = try self.parseExpr();

        // Store then and else in extra_data so both are retrievable
        const start: u32 = @intCast(self.tree.extra_data.items.len);
        _ = try self.tree.addExtra(then_expr);
        _ = try self.tree.addExtra(else_expr);

        return self.tree.addNode(.{
            .tag = .if_expr,
            .main_token = tok,
            .data = .{ .lhs = condition, .rhs = start },
        });
    }

    fn parseFor(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expect(.kw_for);

        self.skipNewlines();

        // `for { }` — infinite loop
        if (self.peekTag() == .l_brace) {
            const body = try self.parseBlock();
            return self.tree.addNode(.{
                .tag = .for_stmt,
                .main_token = tok,
                .data = .{ .lhs = null_node, .rhs = body },
            });
        }

        // Parse first expression — could be condition or iterator variable
        const prev_allow_struct_literals = self.allow_struct_literals;
        self.allow_struct_literals = false;
        const first = try self.parseExpr();
        self.allow_struct_literals = prev_allow_struct_literals;

        // Keep the binding nodes so resolution and type checking share their identity.
        var second: NodeIndex = null_node;
        if (self.peekTag() == .comma) {
            self.advance();
            self.skipNewlines();
            second = try self.parseExpr();
            self.skipNewlines();
        }
        if (second != null_node or self.peekTag() == .kw_in) {
            self.expectToken(.kw_in);
            self.allow_struct_literals = false;
            const iterable = try self.parseExpr();
            self.allow_struct_literals = prev_allow_struct_literals;
            const header = try self.tree.addExtra(first);
            _ = try self.tree.addExtra(second);
            _ = try self.tree.addExtra(iterable);
            self.skipNewlines();
            const body = try self.parseBlock();
            return self.tree.addNode(.{
                .tag = .for_in_stmt,
                .main_token = tok,
                .data = .{ .lhs = header, .rhs = body },
            });
        }

        // `for condition { body }`
        self.skipNewlines();
        const body = try self.parseBlock();
        return self.tree.addNode(.{
            .tag = .for_stmt,
            .main_token = tok,
            .data = .{ .lhs = first, .rhs = body },
        });
    }

    fn parseSwitch(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expect(.kw_switch);
        // Disable struct literals so `switch x { ... }` isn't parsed as `switch x{...}`.
        const prev_allow_struct_literals = self.allow_struct_literals;
        self.allow_struct_literals = false;
        const subject = try self.parseExpr();
        self.allow_struct_literals = prev_allow_struct_literals;
        self.skipNewlines();
        self.expectToken(.l_brace);
        self.skipNewlines();

        // Collect arms first — parseSwitchArm can call parseBlock/parseExpr
        // which append to extra_data, so we batch-append afterwards.
        var arms: std.ArrayList(NodeIndex) = .empty;
        defer arms.deinit(self.tree.allocator);

        while (self.peekTag() != .r_brace and !self.isAtEnd()) {
            self.skipNewlines();
            if (self.peekTag() == .r_brace) break;
            const arm = try self.parseSwitchArm();
            try arms.append(self.tree.allocator, arm);
            self.skipNewlines();
            if (self.peekTag() == .comma) self.advance();
            self.skipNewlines();
        }
        self.expectToken(.r_brace);

        const start: u32 = @intCast(self.tree.extra_data.items.len);
        for (arms.items) |a| {
            _ = try self.tree.addExtra(a);
        }
        _ = try self.tree.addExtra(@as(NodeIndex, @intCast(arms.items.len)));

        return self.tree.addNode(.{
            .tag = .switch_stmt,
            .main_token = tok,
            .data = .{ .lhs = subject, .rhs = start },
        });
    }

    fn parseSwitchArm(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        var pattern = try self.parseExpr();

        // Multi-pattern arm: `2, 3 :: body`. Stored as a tuple_literal so the
        // arm keeps a single pattern node; lowering treats the elements as
        // alternatives.
        if (self.peekTag() == .comma) {
            var patterns: std.ArrayList(NodeIndex) = .empty;
            defer patterns.deinit(self.tree.allocator);
            try patterns.append(self.tree.allocator, pattern);
            while (self.peekTag() == .comma) {
                self.advance();
                self.skipNewlines();
                try patterns.append(self.tree.allocator, try self.parseExpr());
            }
            const start: u32 = @intCast(self.tree.extra_data.items.len);
            for (patterns.items) |p| {
                _ = try self.tree.addExtra(p);
            }
            _ = try self.tree.addExtra(@as(NodeIndex, @intCast(patterns.items.len)));
            pattern = try self.tree.addNode(.{
                .tag = .tuple_literal,
                .main_token = tok,
                .data = .{ .lhs = null_node, .rhs = start },
            });
        }

        self.expectToken(.colon_colon);
        self.skipNewlines();

        var body: NodeIndex = null_node;
        if (self.peekTag() == .l_brace) {
            body = try self.parseBlock();
        } else {
            body = try self.parseExpr();
        }

        return self.tree.addNode(.{
            .tag = .switch_arm,
            .main_token = tok,
            .data = .{ .lhs = pattern, .rhs = body },
        });
    }

    fn parseExprOrAssign(self: *Parser) Error!NodeIndex {
        const lhs = try self.parseExpr();

        // Short variable declaration: `name := expr`
        if (self.peekTag() == .colon_equal) {
            const tok = self.pos;
            self.advance();
            const rhs = try self.parseExpr();
            return self.tree.addNode(.{
                .tag = .short_var_decl,
                .main_token = tok,
                .data = .{ .lhs = lhs, .rhs = rhs },
            });
        }

        // Assignment: `lhs = rhs`
        if (self.peekTag() == .equal) {
            const tok = self.pos;
            self.advance();
            const rhs = try self.parseExpr();
            return self.tree.addNode(.{
                .tag = .assign,
                .main_token = tok,
                .data = .{ .lhs = lhs, .rhs = rhs },
            });
        }

        // Channel send: `ch <- val`
        if (self.peekTag() == .arrow_left) {
            const tok = self.pos;
            self.advance();
            const val = try self.parseExpr();
            return self.tree.addNode(.{
                .tag = .chan_send,
                .main_token = tok,
                .data = .{ .lhs = lhs, .rhs = val },
            });
        }

        // Expression statement
        return self.tree.addNode(.{
            .tag = .expr_stmt,
            .main_token = self.pos,
            .data = .{ .lhs = lhs, .rhs = null_node },
        });
    }

    fn parseBlock(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expectToken(.l_brace);
        self.skipNewlines();

        // Collect statements in a local list first, then batch-append to
        // extra_data.  Appending inline would interleave with extra_data
        // written by nested blocks/calls inside the statements, corrupting
        // the contiguous index range this block expects.
        var stmts: std.ArrayList(NodeIndex) = .empty;
        defer stmts.deinit(self.tree.allocator);

        while (self.peekTag() != .r_brace and !self.isAtEnd()) {
            self.skipNewlines();
            if (self.peekTag() == .r_brace) break;
            // Skip stray semicolons with a helpful error
            if (self.peekTag() == .semicolon) {
                try self.addError(.unnecessary_semicolon, self.currentLoc(), null);
                self.advance();
                continue;
            }
            const stmt = try self.parseStmt();
            if (stmt != null_node) {
                try stmts.append(self.tree.allocator, stmt);
            }
            // Also skip semicolons after statements
            if (self.peekTag() == .semicolon) {
                try self.addError(.unnecessary_semicolon, self.currentLoc(), null);
                self.advance();
            }
            self.skipNewlines();
        }
        self.expectToken(.r_brace);

        const start: u32 = @intCast(self.tree.extra_data.items.len);
        for (stmts.items) |s| {
            _ = try self.tree.addExtra(s);
        }
        const count: u32 = @intCast(stmts.items.len);

        return self.tree.addNode(.{
            .tag = .block,
            .main_token = tok,
            .data = .{ .lhs = start, .rhs = count },
        });
    }

    // --- Expressions (precedence climbing) ---

    fn parseExpr(self: *Parser) Error!NodeIndex {
        return self.parseOr();
    }

    fn parseOr(self: *Parser) Error!NodeIndex {
        var lhs = try self.parseAnd();
        while (self.peekTag() == .kw_or) {
            const tok = self.pos;
            self.advance();
            const rhs = try self.parseAnd();
            lhs = try self.tree.addNode(.{
                .tag = .binary_op,
                .main_token = tok,
                .data = .{ .lhs = lhs, .rhs = rhs },
            });
        }
        return lhs;
    }

    fn parseAnd(self: *Parser) Error!NodeIndex {
        var lhs = try self.parseComparison();
        while (self.peekTag() == .kw_and) {
            const tok = self.pos;
            self.advance();
            const rhs = try self.parseComparison();
            lhs = try self.tree.addNode(.{
                .tag = .binary_op,
                .main_token = tok,
                .data = .{ .lhs = lhs, .rhs = rhs },
            });
        }
        return lhs;
    }

    fn parseComparison(self: *Parser) Error!NodeIndex {
        var lhs = try self.parseRange();
        while (self.peekTag() == .equal_equal or
            self.peekTag() == .bang_equal or
            self.peekTag() == .less or
            self.peekTag() == .greater or
            self.peekTag() == .less_equal or
            self.peekTag() == .greater_equal)
        {
            const tok = self.pos;
            self.advance();
            const rhs = try self.parseRange();
            lhs = try self.tree.addNode(.{
                .tag = .binary_op,
                .main_token = tok,
                .data = .{ .lhs = lhs, .rhs = rhs },
            });
        }
        return lhs;
    }

    fn parseRange(self: *Parser) Error!NodeIndex {
        const lhs = try self.parseAddSub();
        return if (self.peekTag() == .dot_dot) self.parseRangeTail(lhs) else lhs;
    }

    fn parseRangeTail(self: *Parser, lhs: NodeIndex) Error!NodeIndex {
        const tok = self.pos;
        self.advance(); // ..
        const rhs = switch (self.peekTag()) {
            .r_bracket, .r_paren, .comma => null_node,
            else => try self.parseAddSub(),
        };
        return self.tree.addNode(.{
            .tag = .range,
            .main_token = tok,
            .data = .{ .lhs = lhs, .rhs = rhs },
        });
    }

    fn parseAddSub(self: *Parser) Error!NodeIndex {
        var lhs = try self.parseMulDiv();
        while (self.peekTag() == .plus or self.peekTag() == .minus) {
            const tok = self.pos;
            self.advance();
            const rhs = try self.parseMulDiv();
            lhs = try self.tree.addNode(.{
                .tag = .binary_op,
                .main_token = tok,
                .data = .{ .lhs = lhs, .rhs = rhs },
            });
        }
        return lhs;
    }

    fn parseMulDiv(self: *Parser) Error!NodeIndex {
        var lhs = try self.parseUnary();
        while (self.peekTag() == .star or self.peekTag() == .slash or self.peekTag() == .percent) {
            const tok = self.pos;
            self.advance();
            const rhs = try self.parseUnary();
            lhs = try self.tree.addNode(.{
                .tag = .binary_op,
                .main_token = tok,
                .data = .{ .lhs = lhs, .rhs = rhs },
            });
        }
        return lhs;
    }

    fn parseUnary(self: *Parser) Error!NodeIndex {
        if (self.peekTag() == .minus or self.peekTag() == .bang or self.peekTag() == .kw_not) {
            const tok = self.pos;
            self.advance();
            const operand = try self.parseUnary();
            return self.tree.addNode(.{
                .tag = .unary_op,
                .main_token = tok,
                .data = .{ .lhs = operand, .rhs = null_node },
            });
        }
        if (self.peekTag() == .ampersand) {
            const tok = self.pos;
            self.advance();
            const operand = try self.parseUnary();
            return self.tree.addNode(.{
                .tag = .addr_of,
                .main_token = tok,
                .data = .{ .lhs = operand, .rhs = null_node },
            });
        }
        if (self.peekTag() == .at) {
            const tok = self.pos;
            self.advance();
            const operand = try self.parseUnary();
            return self.tree.addNode(.{
                .tag = .addr_of_const,
                .main_token = tok,
                .data = .{ .lhs = operand, .rhs = null_node },
            });
        }
        if (self.peekTag() == .arrow_left) {
            const tok = self.pos;
            self.advance();
            const operand = try self.parseUnary();
            return self.tree.addNode(.{
                .tag = .chan_recv,
                .main_token = tok,
                .data = .{ .lhs = operand, .rhs = null_node },
            });
        }
        if (self.peekTag() == .kw_try) {
            const tok = self.pos;
            self.advance();
            const operand = try self.parseUnary();
            var context_node: NodeIndex = null_node;
            if (self.peekTag() == .colon_colon) {
                self.advance();
                if (self.peekTag() == .string_literal) {
                    context_node = try self.tree.addNode(.{
                        .tag = .string_literal,
                        .main_token = self.pos,
                        .data = .{ .lhs = null_node, .rhs = null_node },
                    });
                    self.advance();
                } else {
                    try self.addError(.expected_string_literal, self.currentLoc(), null);
                }
            }
            return self.tree.addNode(.{
                .tag = .try_expr,
                .main_token = tok,
                .data = .{ .lhs = operand, .rhs = context_node },
            });
        }
        return self.parsePostfix();
    }

    fn parsePostfix(self: *Parser) Error!NodeIndex {
        var node = try self.parsePrimary();

        while (true) {
            switch (self.peekTag()) {
                .l_paren => {
                    // Function call
                    node = try self.parseCall(node);
                },
                .dot => {
                    const tok = self.pos;
                    self.advance();
                    if (self.peekTag() == .star) {
                        // Dereference: expr.*
                        self.advance();
                        node = try self.tree.addNode(.{
                            .tag = .deref,
                            .main_token = tok,
                            .data = .{ .lhs = node, .rhs = null_node },
                        });
                    } else if (self.isNameToken(self.peekTag())) {
                        // Field access: expr.field
                        self.advance();
                        node = try self.tree.addNode(.{
                            .tag = .field_access,
                            .main_token = tok,
                            .data = .{ .lhs = node, .rhs = null_node },
                        });
                    } else {
                        try self.addError(.expected_identifier, self.currentLoc(), null);
                        return node;
                    }
                },
                .l_brace => {
                    // Aggregate literal: struct literal or SIMD literal.
                    // Only valid after an identifier (type name) or field access.
                    const node_tag = self.tree.nodes.items[node].tag;
                    if (self.allow_struct_literals and (node_tag == .ident or node_tag == .field_access)) {
                        node = try self.parseAggregateLiteral(node);
                    } else {
                        break;
                    }
                },
                .l_bracket => {
                    // Index access
                    const tok = self.pos;
                    self.advance();
                    const index = if (self.peekTag() == .dot_dot) try self.parseRangeTail(null_node) else try self.parseExpr();
                    self.expectToken(.r_bracket);
                    node = try self.tree.addNode(.{
                        .tag = .index_access,
                        .main_token = tok,
                        .data = .{ .lhs = node, .rhs = index },
                    });
                },
                .question => {
                    // Nullable postfix (in type position)
                    // Skip for now in expression context
                    break;
                },
                else => break,
            }
        }
        return node;
    }

    fn parseCall(self: *Parser, callee: NodeIndex) Error!NodeIndex {
        const tok = self.pos;
        self.expectToken(.l_paren);

        // Collect args first — arg expressions can contain nested calls
        // that would interleave extra_data.
        var args: std.ArrayList(NodeIndex) = .empty;
        defer args.deinit(self.tree.allocator);

        while (self.peekTag() != .r_paren and !self.isAtEnd()) {
            if (args.items.len > 0) {
                self.expectToken(.comma);
                self.skipNewlines();
                if (self.peekTag() == .r_paren) break;
            }
            const arg = try self.parseExpr();
            try args.append(self.tree.allocator, arg);
        }
        self.expectToken(.r_paren);

        const start: u32 = @intCast(self.tree.extra_data.items.len);
        for (args.items) |a| {
            _ = try self.tree.addExtra(a);
        }
        _ = try self.tree.addExtra(@as(NodeIndex, @intCast(args.items.len)));

        return self.tree.addNode(.{
            .tag = .call,
            .main_token = tok,
            .data = .{ .lhs = callee, .rhs = start },
        });
    }

    fn parseAggregateLiteral(self: *Parser, type_node: NodeIndex) Error!NodeIndex {
        if (self.aggregateLiteralStartsWithFieldInit()) {
            return self.parseStructLiteral(type_node);
        }
        return self.parseSimdLiteral(type_node);
    }

    fn aggregateLiteralStartsWithFieldInit(self: *const Parser) bool {
        var idx = self.pos + 1; // token after '{'
        while (idx < self.tokens.len and self.tokens[idx].tag == .newline) : (idx += 1) {}
        if (idx >= self.tokens.len) return false;
        if (!self.isNameToken(self.tokens[idx].tag)) return false;
        idx += 1;
        while (idx < self.tokens.len and self.tokens[idx].tag == .newline) : (idx += 1) {}
        return idx < self.tokens.len and self.tokens[idx].tag == .colon;
    }

    fn parseStructLiteral(self: *Parser, type_node: NodeIndex) Error!NodeIndex {
        const tok = self.pos;
        self.expectToken(.l_brace);
        self.skipNewlines();

        // Collect field inits first — field values can be calls/nested
        // expressions that append to extra_data.
        var fields: std.ArrayList(NodeIndex) = .empty;
        defer fields.deinit(self.tree.allocator);

        while (self.peekTag() != .r_brace and !self.isAtEnd()) {
            self.skipNewlines();
            if (self.peekTag() == .r_brace) break;

            if (fields.items.len > 0) {
                self.expectToken(.comma);
                self.skipNewlines();
                if (self.peekTag() == .r_brace) break;
            }

            // field_name: value
            const field_tok = self.pos;
            if (!self.isNameToken(self.peekTag())) {
                try self.addError(.expected_identifier, self.currentLoc(), null);
                break;
            }
            self.advance();
            self.expectToken(.colon);
            const val = try self.parseExpr();

            const field_init = try self.tree.addNode(.{
                .tag = .struct_field_init,
                .main_token = field_tok,
                .data = .{ .lhs = val, .rhs = null_node },
            });
            try fields.append(self.tree.allocator, field_init);
            self.skipNewlines();
        }
        self.expectToken(.r_brace);

        const start: u32 = @intCast(self.tree.extra_data.items.len);
        for (fields.items) |f| {
            _ = try self.tree.addExtra(f);
        }
        _ = try self.tree.addExtra(@as(NodeIndex, @intCast(fields.items.len)));

        return self.tree.addNode(.{
            .tag = .struct_literal,
            .main_token = tok,
            .data = .{ .lhs = type_node, .rhs = start },
        });
    }

    fn parseSimdLiteral(self: *Parser, type_node: NodeIndex) Error!NodeIndex {
        const tok = self.pos;
        self.expectToken(.l_brace);
        self.skipNewlines();

        var lanes: std.ArrayList(NodeIndex) = .empty;
        defer lanes.deinit(self.tree.allocator);

        while (self.peekTag() != .r_brace and !self.isAtEnd()) {
            self.skipNewlines();
            if (self.peekTag() == .r_brace) break;

            if (lanes.items.len > 0) {
                self.expectToken(.comma);
                self.skipNewlines();
                if (self.peekTag() == .r_brace) break;
            }

            const lane_expr = try self.parseExpr();
            try lanes.append(self.tree.allocator, lane_expr);
            self.skipNewlines();
        }

        self.expectToken(.r_brace);

        const start: u32 = @intCast(self.tree.extra_data.items.len);
        for (lanes.items) |lane_expr| {
            _ = try self.tree.addExtra(lane_expr);
        }
        _ = try self.tree.addExtra(@as(NodeIndex, @intCast(lanes.items.len)));

        return self.tree.addNode(.{
            .tag = .simd_literal,
            .main_token = tok,
            .data = .{ .lhs = type_node, .rhs = start },
        });
    }

    fn parseAnonStructLiteral(self: *Parser, dot_tok: u32) Error!NodeIndex {
        self.expectToken(.l_brace);
        self.skipNewlines();

        var fields: std.ArrayList(NodeIndex) = .empty;
        defer fields.deinit(self.tree.allocator);

        while (self.peekTag() != .r_brace and !self.isAtEnd()) {
            self.skipNewlines();
            if (self.peekTag() == .r_brace) break;

            if (fields.items.len > 0) {
                self.expectToken(.comma);
                self.skipNewlines();
                if (self.peekTag() == .r_brace) break;
            }

            // field_name: value
            const field_tok = self.pos;
            if (!self.isNameToken(self.peekTag())) {
                try self.addError(.expected_identifier, self.currentLoc(), null);
                break;
            }
            self.advance();
            self.expectToken(.colon);
            const val = try self.parseExpr();

            const field_init = try self.tree.addNode(.{
                .tag = .struct_field_init,
                .main_token = field_tok,
                .data = .{ .lhs = val, .rhs = null_node },
            });
            try fields.append(self.tree.allocator, field_init);
            self.skipNewlines();
        }
        self.expectToken(.r_brace);

        const start: u32 = @intCast(self.tree.extra_data.items.len);
        for (fields.items) |f| {
            _ = try self.tree.addExtra(f);
        }
        _ = try self.tree.addExtra(@as(NodeIndex, @intCast(fields.items.len)));

        return self.tree.addNode(.{
            .tag = .anon_struct_literal,
            .main_token = dot_tok,
            .data = .{ .lhs = null_node, .rhs = start },
        });
    }

    fn parseAllocExpr(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expect(.kw_alloc);
        self.expectToken(.l_paren);

        const alloc_type = try self.parseType();
        if (!self.isAllocType(alloc_type)) {
            try self.addError(.invalid_alloc_type, self.currentLoc(), null);
        }

        var capacity: NodeIndex = null_node;
        var allocator_expr: NodeIndex = null_node;

        if (self.peekTag() == .comma) {
            self.advance();

            if (self.isAllocatorArgStart()) {
                allocator_expr = try self.parseAllocatorArg();
            } else {
                capacity = try self.parseExpr();

                if (self.peekTag() == .comma) {
                    self.advance();
                    if (self.isAllocatorArgStart()) {
                        allocator_expr = try self.parseAllocatorArg();
                    } else {
                        // Third alloc argument must be named for readability:
                        // alloc([]int, 64, allocator: mem.arena)
                        try self.addError(.expected_identifier, self.currentLoc(), null);
                        _ = try self.parseExpr();
                    }
                }
            }
        }

        self.expectToken(.r_paren);

        const extra_start: u32 = @intCast(self.tree.extra_data.items.len);
        _ = try self.tree.addExtra(capacity);
        _ = try self.tree.addExtra(allocator_expr);

        return self.tree.addNode(.{
            .tag = .alloc_expr,
            .main_token = tok,
            .data = .{ .lhs = alloc_type, .rhs = extra_start },
        });
    }

    fn isAllocatorArgStart(self: *const Parser) bool {
        if (self.peekTag() != .identifier) return false;
        if (self.peekTagAt(1) != .colon) return false;

        const name = self.tokens[self.pos].slice(self.source);
        return std.mem.eql(u8, name, "allocator");
    }

    fn parseAllocatorArg(self: *Parser) Error!NodeIndex {
        if (!self.isAllocatorArgStart()) {
            try self.addError(.expected_identifier, self.currentLoc(), null);
            return null_node;
        }

        self.advance(); // allocator
        self.expectToken(.colon);
        return self.parseExpr();
    }

    fn parsePrimary(self: *Parser) Error!NodeIndex {
        return switch (self.peekTag()) {
            .int_literal => {
                const tok = self.pos;
                self.advance();
                return self.tree.addNode(.{
                    .tag = .int_literal,
                    .main_token = tok,
                    .data = .{ .lhs = null_node, .rhs = null_node },
                });
            },
            .char_literal => {
                const tok = self.pos;
                const text = self.tokens[tok].slice(self.source);
                const value = Lexer.scanCharLiteral(text).value catch unreachable;
                self.advance();
                return self.tree.addNode(.{
                    .tag = .char_literal,
                    .main_token = tok,
                    .data = .{ .lhs = value, .rhs = null_node },
                });
            },
            .float_literal => {
                const tok = self.pos;
                self.advance();
                return self.tree.addNode(.{
                    .tag = .float_literal,
                    .main_token = tok,
                    .data = .{ .lhs = null_node, .rhs = null_node },
                });
            },
            .string_literal => {
                const tok = self.pos;
                self.advance();
                return self.tree.addNode(.{
                    .tag = .string_literal,
                    .main_token = tok,
                    .data = .{ .lhs = null_node, .rhs = null_node },
                });
            },
            .kw_true, .kw_false => {
                const tok = self.pos;
                self.advance();
                return self.tree.addNode(.{
                    .tag = .bool_literal,
                    .main_token = tok,
                    .data = .{ .lhs = null_node, .rhs = null_node },
                });
            },
            .kw_null => {
                const tok = self.pos;
                self.advance();
                return self.tree.addNode(.{
                    .tag = .null_literal,
                    .main_token = tok,
                    .data = .{ .lhs = null_node, .rhs = null_node },
                });
            },
            .identifier, .kw_map, .kw_syscall, .kw_pub => {
                const tok = self.pos;
                self.advance();
                return self.tree.addNode(.{
                    .tag = .ident,
                    .main_token = tok,
                    .data = .{ .lhs = null_node, .rhs = null_node },
                });
            },
            .dot => {
                const tok = self.pos;
                self.advance();

                // Anonymous struct literal: .{ field: val, ... }
                if (self.peekTag() == .l_brace) {
                    return self.parseAnonStructLiteral(tok);
                }

                // Variant literal: .loading, .ready(data)
                if (!self.isVariantNameToken(self.peekTag())) {
                    try self.addError(.expected_identifier, self.currentLoc(), null);
                    return null_node;
                }
                self.advance();

                var data: NodeIndex = null_node;
                if (self.peekTag() == .l_paren) {
                    self.advance();
                    data = try self.parseExpr();
                    self.expectToken(.r_paren);
                }

                return self.tree.addNode(.{
                    .tag = .variant,
                    .main_token = tok,
                    .data = .{ .lhs = data, .rhs = null_node },
                });
            },
            .l_paren => {
                return self.parseParenExpr();
            },
            .kw_if => {
                // Ternary if-expression: if cond :: then_expr else else_expr
                const tok = self.pos;
                self.expect(.kw_if);
                const condition = try self.parseExpr();
                return self.parseIfExprRest(tok, condition);
            },
            .kw_fun => {
                // Closure: fn(params) ret { body }
                return self.parseClosure();
            },
            .kw_alloc => {
                return self.parseAllocExpr();
            },
            .kw_asm => {
                return self.parseAsmExpr();
            },
            .l_bracket => {
                return self.parseBracketLiteral();
            },
            .eof => {
                try self.addError(.unexpected_eof, self.currentLoc(), null);
                return null_node;
            },
            else => {
                try self.addError(.expected_expression, self.currentLoc(), null);
                self.advance();
                return null_node;
            },
        };
    }

    fn parseParenExpr(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expectToken(.l_paren);

        const first = try self.parseExpr();
        if (self.peekTag() != .comma) {
            self.expectToken(.r_paren);
            return first;
        }

        var items: std.ArrayList(NodeIndex) = .empty;
        defer items.deinit(self.tree.allocator);
        try items.append(self.tree.allocator, first);

        while (self.peekTag() == .comma and !self.isAtEnd()) {
            self.advance();
            self.skipNewlines();
            if (self.peekTag() == .r_paren) break;
            try items.append(self.tree.allocator, try self.parseExpr());
        }

        self.expectToken(.r_paren);

        const start: u32 = @intCast(self.tree.extra_data.items.len);
        for (items.items) |item| {
            _ = try self.tree.addExtra(item);
        }
        _ = try self.tree.addExtra(@as(NodeIndex, @intCast(items.items.len)));

        return self.tree.addNode(.{
            .tag = .tuple_literal,
            .main_token = tok,
            .data = .{ .lhs = null_node, .rhs = start },
        });
    }

    fn parseBracketLiteral(self: *Parser) Error!NodeIndex {
        if (try self.parseTypedArrayLiteral()) |typed_literal| {
            return typed_literal;
        }
        return self.parseArrayLiteralElements(null_node, self.pos, .l_bracket, .r_bracket);
    }

    fn parseTypedArrayLiteral(self: *Parser) Error!?NodeIndex {
        const saved_pos = self.pos;
        const saved_nodes_len = self.tree.nodes.items.len;
        const saved_extra_len = self.tree.extra_data.items.len;
        const saved_errors_len = self.tree.errors.items.len;
        const tok = self.pos;

        const type_node = try self.parseType();
        self.skipNewlines();

        if (type_node != null_node and self.peekTag() == .l_brace) {
            return @as(?NodeIndex, try self.parseArrayLiteralElements(type_node, tok, .l_brace, .r_brace));
        }

        self.pos = saved_pos;
        self.tree.nodes.items.len = saved_nodes_len;
        self.tree.extra_data.items.len = saved_extra_len;
        self.tree.errors.items.len = saved_errors_len;
        return null;
    }

    fn parseArrayLiteralElements(
        self: *Parser,
        type_node: NodeIndex,
        tok: u32,
        open_tag: Tag,
        close_tag: Tag,
    ) Error!NodeIndex {
        self.expectToken(open_tag);
        self.skipNewlines();

        var elements: std.ArrayList(NodeIndex) = .empty;
        defer elements.deinit(self.tree.allocator);

        while (self.peekTag() != close_tag and !self.isAtEnd()) {
            self.skipNewlines();
            if (self.peekTag() == close_tag) break;

            if (elements.items.len > 0) {
                self.expectToken(.comma);
                self.skipNewlines();
                if (self.peekTag() == close_tag) break;
            }

            const element = try self.parseExpr();
            try elements.append(self.tree.allocator, element);
            self.skipNewlines();
        }

        self.expectToken(close_tag);

        const start: u32 = @intCast(self.tree.extra_data.items.len);
        for (elements.items) |element| {
            _ = try self.tree.addExtra(element);
        }
        _ = try self.tree.addExtra(@as(NodeIndex, @intCast(elements.items.len)));

        return self.tree.addNode(.{
            .tag = .array_literal,
            .main_token = tok,
            .data = .{ .lhs = type_node, .rhs = start },
        });
    }

    /// Parse inline assembly expression: `asm(inputs; clobber: regs) ret_type { body }`
    fn parseAsmExpr(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expect(.kw_asm);
        self.expectToken(.l_paren);

        // Parse input list: expr -> register, ...
        var inputs: std.ArrayList(NodeIndex) = .empty;
        defer inputs.deinit(self.tree.allocator);

        while (self.peekTag() != .r_paren and self.peekTag() != .semicolon and !self.isAtEnd()) {
            const expr = try self.parseExpr();

            if (self.peekTag() != .arrow_right) {
                try self.addError(.expected_arrow_right, self.currentLoc(), null);
                break;
            }
            self.advance(); // consume ->

            if (self.peekTag() != .identifier) {
                try self.addError(.expected_asm_register, self.currentLoc(), null);
                break;
            }
            const reg_tok = self.pos;
            self.advance(); // consume register name

            const input_node = try self.tree.addNode(.{
                .tag = .asm_input,
                .main_token = reg_tok,
                .data = .{ .lhs = expr, .rhs = null_node },
            });
            try inputs.append(self.tree.allocator, input_node);

            if (self.peekTag() == .comma) {
                self.advance();
            } else {
                break;
            }
        }

        // Parse optional clobber list: ; clobber: reg1, reg2, memory
        var clobbers: std.ArrayList(NodeIndex) = .empty;
        defer clobbers.deinit(self.tree.allocator);

        if (self.peekTag() == .semicolon) {
            self.advance(); // consume ;
            self.skipNewlines();
            if (self.peekTag() == .kw_clobber) {
                self.advance(); // consume clobber
                self.expectToken(.colon);
                while (self.peekTag() == .identifier and !self.isAtEnd()) {
                    const clobber_tok = self.pos;
                    self.advance();
                    const clobber_node = try self.tree.addNode(.{
                        .tag = .ident,
                        .main_token = clobber_tok,
                        .data = .{ .lhs = null_node, .rhs = null_node },
                    });
                    try clobbers.append(self.tree.allocator, clobber_node);
                    if (self.peekTag() == .comma) {
                        self.advance();
                    } else {
                        break;
                    }
                }
            }
        }

        self.expectToken(.r_paren);

        // Parse optional return type
        var ret_type: NodeIndex = null_node;
        if (self.isTypeStart()) {
            ret_type = try self.parseType();
        }

        self.skipNewlines();

        // Parse assembly body block
        const body = try self.parseAsmBody();

        // Build extra_data: [input_count, input1, ..., inputN, clobber_count, clobber1, ..., clobberM, ret_type_node]
        const extra_start: u32 = @intCast(self.tree.extra_data.items.len);
        _ = try self.tree.addExtra(@intCast(inputs.items.len));
        for (inputs.items) |input| {
            _ = try self.tree.addExtra(input);
        }
        _ = try self.tree.addExtra(@intCast(clobbers.items.len));
        for (clobbers.items) |clobber| {
            _ = try self.tree.addExtra(clobber);
        }
        _ = try self.tree.addExtra(ret_type);

        return self.tree.addNode(.{
            .tag = .asm_expr,
            .main_token = tok,
            .data = .{ .lhs = extra_start, .rhs = body },
        });
    }

    /// Parse assembly body: `{ instructions }` with optional `#platform { ... }` sections
    fn parseAsmBody(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expectToken(.l_brace);
        self.skipNewlines();

        var items: std.ArrayList(NodeIndex) = .empty;
        defer items.deinit(self.tree.allocator);

        while (self.peekTag() != .r_brace and !self.isAtEnd()) {
            self.skipNewlines();
            if (self.peekTag() == .r_brace) break;

            if (self.peekTag() == .hash) {
                // Platform conditional: #x86_64 { ... } or #arm64 { ... }
                const hash_tok = self.pos;
                self.advance(); // consume #

                if (self.peekTag() != .identifier) {
                    try self.addError(.expected_identifier, self.currentLoc(), null);
                    break;
                }
                self.advance(); // consume platform name
                self.skipNewlines();

                // Parse the platform body
                if (self.peekTag() != .l_brace) {
                    try self.addError(.expected_block, self.currentLoc(), null);
                    break;
                }
                // Record source positions of the inner body
                self.advance(); // consume {
                const body_start = self.pos;
                var depth: u32 = 1;
                while (depth > 0 and !self.isAtEnd()) {
                    if (self.peekTag() == .l_brace) depth += 1;
                    if (self.peekTag() == .r_brace) depth -= 1;
                    if (depth > 0) self.advance();
                }
                const body_end = self.pos;
                if (self.peekTag() == .r_brace) self.advance(); // consume }

                // Use token positions to capture source range
                const src_start = if (body_start < self.tokens.len) self.tokens[body_start].loc.start else 0;
                const src_end = if (body_end < self.tokens.len) self.tokens[body_end].loc.start else src_start;

                const platform_node = try self.tree.addNode(.{
                    .tag = .asm_platform,
                    .main_token = hash_tok,
                    .data = .{ .lhs = src_start, .rhs = src_end },
                });
                try items.append(self.tree.allocator, platform_node);
            } else {
                // Raw assembly text — collect tokens until we hit a # or }
                const text_start_tok = self.pos;
                const src_start = self.tokens[text_start_tok].loc.start;
                while (self.peekTag() != .r_brace and self.peekTag() != .hash and !self.isAtEnd()) {
                    self.advance();
                }
                const src_end = if (self.pos < self.tokens.len) self.tokens[self.pos].loc.start else src_start;

                const text_node = try self.tree.addNode(.{
                    .tag = .asm_simple_body,
                    .main_token = text_start_tok,
                    .data = .{ .lhs = src_start, .rhs = src_end },
                });
                try items.append(self.tree.allocator, text_node);
            }
            self.skipNewlines();
        }
        self.expectToken(.r_brace);

        const extra_start: u32 = @intCast(self.tree.extra_data.items.len);
        for (items.items) |item| {
            _ = try self.tree.addExtra(item);
        }
        const count: u32 = @intCast(items.items.len);

        return self.tree.addNode(.{
            .tag = .asm_body,
            .main_token = tok,
            .data = .{ .lhs = extra_start, .rhs = count },
        });
    }

    fn parseClosure(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expect(.kw_fun);
        const params_start = try self.parseParamList();

        // Parsing a compound result may itself append to extra_data.
        const ret_slot = try self.tree.addExtra(null_node);
        if (self.isTypeStart()) {
            const ret_type = try self.parseType();
            self.tree.extra_data.items[ret_slot] = ret_type;
        }

        self.skipNewlines();
        const body = try self.parseBlock();

        return self.tree.addNode(.{
            .tag = .closure,
            .main_token = tok,
            .data = .{ .lhs = params_start, .rhs = body },
        });
    }

    // --- Types ---

    fn parseType(self: *Parser) Error!NodeIndex {
        // Error union: !T or bare ! (void error union)
        if (self.peekTag() == .bang) {
            const tok = self.pos;
            self.advance();
            // Bare `!` means error union with void success type
            const inner = if (self.isTypeStart()) try self.parseType() else null_node;
            return self.tree.addNode(.{
                .tag = .type_error_union,
                .main_token = tok,
                .data = .{ .lhs = inner, .rhs = null_node },
            });
        }

        if (self.peekTag() == .l_paren) {
            return self.parseNullableSuffix(try self.parseParenType());
        }

        // Pointer: &T
        if (self.peekTag() == .ampersand) {
            const tok = self.pos;
            self.advance();
            const inner = try self.parseType();
            return self.tree.addNode(.{
                .tag = .type_ptr,
                .main_token = tok,
                .data = .{ .lhs = inner, .rhs = null_node },
            });
        }

        // Const pointer: @T
        if (self.peekTag() == .at) {
            const tok = self.pos;
            self.advance();
            const inner = try self.parseType();
            return self.tree.addNode(.{
                .tag = .type_const_ptr,
                .main_token = tok,
                .data = .{ .lhs = inner, .rhs = null_node },
            });
        }

        // Slice: []T
        if (self.peekTag() == .l_bracket) {
            const tok = self.pos;
            self.advance();
            if (self.peekTag() == .int_literal) {
                const len_tok = self.pos;
                const len_text = self.tokens[len_tok].slice(self.source);
                const array_len = std.fmt.parseUnsigned(u32, len_text, 10) catch 0;
                self.advance();
                self.expectToken(.r_bracket);
                const inner = try self.parseType();
                return self.tree.addNode(.{
                    .tag = .type_array,
                    .main_token = tok,
                    .data = .{ .lhs = inner, .rhs = array_len },
                });
            }
            self.expectToken(.r_bracket);
            const inner = try self.parseType();
            return self.tree.addNode(.{
                .tag = .type_slice,
                .main_token = tok,
                .data = .{ .lhs = inner, .rhs = null_node },
            });
        }

        // Function type: fun(params) ret_type
        if (self.peekTag() == .kw_fun) {
            const tok = self.pos;
            self.advance();

            const params_start = try self.parseFnTypeParamList();
            var ret_type: NodeIndex = null_node;
            if (self.isTypeStart()) {
                ret_type = try self.parseType();
            }

            return self.tree.addNode(.{
                .tag = .type_fn,
                .main_token = tok,
                .data = .{ .lhs = params_start, .rhs = ret_type },
            });
        }

        // Channel: chan T or chan[T]
        if (self.peekTag() == .kw_chan) {
            const tok = self.pos;
            self.advance();

            var inner: NodeIndex = null_node;
            if (self.peekTag() == .l_bracket) {
                self.advance();
                inner = try self.parseType();
                self.expectToken(.r_bracket);
            } else {
                inner = try self.parseType();
            }

            return self.tree.addNode(.{
                .tag = .type_chan,
                .main_token = tok,
                .data = .{ .lhs = inner, .rhs = null_node },
            });
        }

        // Map: map[K]V
        if (self.peekTag() == .kw_map) {
            const tok = self.pos;
            self.advance();
            self.expectToken(.l_bracket);
            const key_type = try self.parseType();
            self.expectToken(.r_bracket);
            const value_type = try self.parseType();

            const extra_start: u32 = @intCast(self.tree.extra_data.items.len);
            _ = try self.tree.addExtra(key_type);
            _ = try self.tree.addExtra(value_type);

            return self.tree.addNode(.{
                .tag = .type_map,
                .main_token = tok,
                .data = .{ .lhs = extra_start, .rhs = null_node },
            });
        }

        // Anonymous struct type: struct { field1 type1, field2 type2 }
        if (self.peekTag() == .kw_struct) {
            const tok = self.pos;
            self.advance(); // consume 'struct'
            self.skipNewlines();
            self.expectToken(.l_brace);
            self.skipNewlines();

            var field_nodes: std.ArrayList(NodeIndex) = .empty;
            defer field_nodes.deinit(self.tree.allocator);

            while (self.peekTag() != .r_brace and !self.isAtEnd()) {
                self.skipNewlines();
                if (self.peekTag() == .r_brace) break;

                const start_pos = self.pos;
                const field = try self.parseFieldDecl();
                if (field != null_node) {
                    try field_nodes.append(self.tree.allocator, field);
                }
                self.recoverLoopProgress(start_pos);

                self.skipNewlines();
                if (self.peekTag() == .comma) self.advance();
                self.skipNewlines();
            }
            self.expectToken(.r_brace);

            const start: u32 = @intCast(self.tree.extra_data.items.len);
            for (field_nodes.items) |f| {
                _ = try self.tree.addExtra(f);
            }

            return self.tree.addNode(.{
                .tag = .type_anon_struct,
                .main_token = tok,
                .data = .{ .lhs = start, .rhs = @as(NodeIndex, @intCast(field_nodes.items.len)) },
            });
        }

        // Named type: int, string, MyStruct, etc.
        if (self.isNameToken(self.peekTag())) {
            return self.parseNullableSuffix(try self.parseTypeNamePath());
        }

        try self.addError(.expected_type, self.currentLoc(), null);
        return null_node;
    }

    fn parseNullableSuffix(self: *Parser, inner: NodeIndex) Error!NodeIndex {
        if (self.peekTag() != .question) return inner;
        const tok = self.pos;
        self.advance();
        return self.tree.addNode(.{
            .tag = .type_nullable,
            .main_token = tok,
            .data = .{ .lhs = inner, .rhs = null_node },
        });
    }

    fn parseParenType(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.expectToken(.l_paren);
        const first = try self.parseType();
        if (self.peekTag() != .comma) {
            self.expectToken(.r_paren);
            return first;
        }

        var items: std.ArrayList(NodeIndex) = .empty;
        defer items.deinit(self.tree.allocator);
        try items.append(self.tree.allocator, first);

        while (self.peekTag() == .comma and !self.isAtEnd()) {
            self.advance();
            self.skipNewlines();
            if (self.peekTag() == .r_paren) break;
            try items.append(self.tree.allocator, try self.parseType());
        }

        self.expectToken(.r_paren);

        const start: u32 = @intCast(self.tree.extra_data.items.len);
        for (items.items) |item| {
            _ = try self.tree.addExtra(item);
        }

        return self.tree.addNode(.{
            .tag = .type_tuple,
            .main_token = tok,
            .data = .{ .lhs = start, .rhs = @as(NodeIndex, @intCast(items.items.len)) },
        });
    }

    fn parseTypeNamePath(self: *Parser) Error!NodeIndex {
        const tok = self.pos;
        self.advance();

        var node = try self.tree.addNode(.{
            .tag = .type_name,
            .main_token = tok,
            .data = .{ .lhs = null_node, .rhs = null_node },
        });

        while (self.peekTag() == .dot) {
            const dot_tok = self.pos;
            self.advance();

            if (!self.isNameToken(self.peekTag())) {
                try self.addError(.expected_identifier, self.currentLoc(), null);
                break;
            }

            self.advance();
            node = try self.tree.addNode(.{
                .tag = .field_access,
                .main_token = dot_tok,
                .data = .{ .lhs = node, .rhs = null_node },
            });
        }

        return node;
    }

    fn isAllocType(self: *const Parser, node: NodeIndex) bool {
        if (node == null_node) return false;
        const tag = self.tree.nodes.items[node].tag;
        return tag == .type_slice or tag == .type_map or tag == .type_chan or tag == .type_array;
    }

    fn isTypeStart(self: *const Parser) bool {
        return isTypeStartTag(self.peekTag());
    }

    fn isTypeStartTag(tag: Tag) bool {
        return tag == .identifier or tag == .ampersand or tag == .at or
            tag == .bang or tag == .l_bracket or tag == .l_paren or
            tag == .kw_chan or tag == .kw_map or tag == .kw_struct or tag == .kw_fun;
    }

    fn isNameToken(_: *const Parser, tag: Tag) bool {
        return tag == .identifier or tag.isKeyword();
    }

    fn isVariantNameToken(_: *const Parser, tag: Tag) bool {
        return tag == .identifier or tag.isKeyword();
    }

    // --- Helpers ---

    fn peekTag(self: *const Parser) Tag {
        if (self.pos >= self.tokens.len) return .eof;
        return self.tokens[self.pos].tag;
    }

    fn peekTagAt(self: *const Parser, offset: u32) Tag {
        const idx = self.pos + offset;
        if (idx >= self.tokens.len) return .eof;
        return self.tokens[idx].tag;
    }

    fn advance(self: *Parser) void {
        if (self.pos < self.tokens.len) {
            self.pos += 1;
        }
    }

    fn expect(self: *Parser, tag: Tag) void {
        if (self.peekTag() == tag) {
            self.advance();
        }
    }

    fn expectToken(self: *Parser, tag: Tag) void {
        if (self.peekTag() == tag) {
            self.advance();
        } else {
            self.addError(.expected_token, self.currentLoc(), tag) catch {};
        }
    }

    fn currentLoc(self: *const Parser) Token.Loc {
        if (self.pos >= self.tokens.len) {
            return .{ .start = @intCast(self.source.len), .end = @intCast(self.source.len) };
        }
        return self.tokens[self.pos].loc;
    }

    fn isAtEnd(self: *const Parser) bool {
        return self.pos >= self.tokens.len or self.tokens[self.pos].tag == .eof;
    }

    fn skipNewlines(self: *Parser) void {
        while (self.peekTag() == .newline) {
            self.advance();
        }
    }

    fn recoverLoopProgress(self: *Parser, start_pos: u32) void {
        if (self.pos == start_pos and !self.isAtEnd()) {
            self.advance();
        }
    }

    fn addError(self: *Parser, tag: Ast.ErrorTag, loc: Token.Loc, expected: ?Tag) !void {
        const found: ?Tag = if (self.pos < self.tokens.len) self.tokens[self.pos].tag else .eof;
        try self.tree.errors.append(self.tree.allocator, .{
            .tag = tag,
            .loc = loc,
            .expected = expected,
            .found = found,
        });
    }
};

// --- Tests ---

test "parse var declaration" {
    const source = "var x int = 42";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_var = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .var_decl) {
            found_var = true;
            break;
        }
    }
    try std.testing.expect(found_var);
}

test "parse var declaration without init" {
    const source = "var x int";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);
}

test "parse let declaration" {
    const source = "let x int = 42";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_let = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .let_decl) {
            found_let = true;
            break;
        }
    }
    try std.testing.expect(found_let);
}

test "parse let declaration without type" {
    const source = "let x = 42";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);
}

test "parse short variable declaration" {
    const source = "fn main() {\n    x := 42\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);
}

test "parse var and let in function body" {
    const source = "fn main() {\n    var x int = 0\n    let y int = 42\n    x = 10\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);
}

test "parse function definition" {
    const source = "pub fn add(a int, b int) int {\n    return a + b\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);
}

test "parse function named map" {
    const source = "pub fun map(it Iterator) Iterator {\n    return it\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);
}

test "parse struct" {
    const source = "Point struct {\n    x f64,\n    y f64\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);
}

test "parse pub struct" {
    const source = "pub Rectangle struct {\n    x int\n    y int\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);
}

test "parse struct with implements" {
    const source = "pub Rectangle struct {\n    implements (\n        Figure,\n    )\n\n    x int\n    y int\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    // Verify a struct_decl node was created
    var found_struct = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .struct_decl) {
            found_struct = true;
            break;
        }
    }
    try std.testing.expect(found_struct);
}

test "parse struct with implements braces" {
    const source = "pub Rectangle struct {\n    implements {\n        Figure\n        Writer\n    }\n\n    x int\n    y int\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_struct = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .struct_decl) {
            found_struct = true;
            break;
        }
    }
    try std.testing.expect(found_struct);
}

test "parse struct with qualified implements" {
    const source = "pub Buffer struct {\n    implements {\n        io.Reader\n        io.Writer\n    }\n\n    buf []byte\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);
}

test "parse struct with implements and colons" {
    const source = "pub Point struct {\n    implements (\n        Stringer,\n        Writer,\n    )\n\n    x: f64\n    y: f64\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_struct = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .struct_decl) {
            found_struct = true;
            break;
        }
    }
    try std.testing.expect(found_struct);
}

test "parse interface" {
    const source = "pub type Stringer interface {\n    string() string\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    // Verify an interface_decl and method_sig node were created
    var found_interface = false;
    var found_method_sig = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .interface_decl) found_interface = true;
        if (node.tag == .method_sig) found_method_sig = true;
    }
    try std.testing.expect(found_interface);
    try std.testing.expect(found_method_sig);
}

test "parse interface with multiple methods" {
    const source = "type ReadWriter interface {\n    read(buf: []byte) !int\n    write(buf: []byte) !int\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var method_sig_count: u32 = 0;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .method_sig) method_sig_count += 1;
    }
    try std.testing.expectEqual(@as(u32, 2), method_sig_count);
}

test "parse shorthand pub interface" {
    const source = "pub interface Error {\n    message() string\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);
}

test "parse sum type" {
    const source = "type State = .loading | .ready(Data) | .error(string)";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);
}

test "parse sum type with keyword variants" {
    const source = "type Value = .null | .bool(bool)\ntype Status = .continue | .ok";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);
}

test "parse method with receiver" {
    const source = "fn (p &Point) distance(other @Point) f64 {\n    return 0.0\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);
}

test "parse method with receiver using colons" {
    const source = "fn (self: @Point) string() string {\n    return \"point\"\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);
}

test "parse fun keyword as alias for fn" {
    const source = "pub fun main() {\n    return\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_fn = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .fn_decl) {
            found_fn = true;
            break;
        }
    }
    try std.testing.expect(found_fn);
}

test "parse ternary if expression in assignment" {
    const source = "fn main() {\n    x := if a < b :: 1 else 2\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    // Verify an if_expr node was created
    var found_if_expr = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .if_expr) {
            found_if_expr = true;
            break;
        }
    }
    try std.testing.expect(found_if_expr);
}

test "parse ternary if expression as statement" {
    const source = "fn main() {\n    if x > 0 :: foo() else bar()\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);
}

test "parse nested ternary if expression" {
    const source = "fn main() {\n    x := if a :: if b :: 1 else 2 else 3\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);
}

test "parse for-in string iteration" {
    const source = "fn main() {\n    for ch in s {\n        foo(ch)\n    }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    // Verify a for_in_stmt node was created
    var found_for = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .for_in_stmt) {
            found_for = true;
            break;
        }
    }
    try std.testing.expect(found_for);
}

test "parse for-in string.bytes iteration" {
    const source = "fn main() {\n    for b in s.bytes {\n        foo(b)\n    }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    // Verify for_in_stmt and field_access nodes were created
    var found_for = false;
    var found_field_access = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .for_in_stmt) found_for = true;
        if (node.tag == .field_access) found_field_access = true;
    }
    try std.testing.expect(found_for);
    try std.testing.expect(found_field_access);
}

test "parse function returning anonymous struct" {
    const source = "fn divmod(a int, b int) struct { quotient int, remainder int } {\n    return .{ quotient: a / b, remainder: a % b }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_fn = false;
    var found_anon_struct_type = false;
    var found_anon_struct_literal = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .fn_decl) found_fn = true;
        if (node.tag == .type_anon_struct) found_anon_struct_type = true;
        if (node.tag == .anon_struct_literal) found_anon_struct_literal = true;
    }
    try std.testing.expect(found_fn);
    try std.testing.expect(found_anon_struct_type);
    try std.testing.expect(found_anon_struct_literal);
}

test "parse anonymous struct literal" {
    const source = "fn main() {\n    result := .{ x: 1, y: 2 }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_anon_struct = false;
    var field_init_count: u32 = 0;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .anon_struct_literal) found_anon_struct = true;
        if (node.tag == .struct_field_init) field_init_count += 1;
    }
    try std.testing.expect(found_anon_struct);
    try std.testing.expectEqual(@as(u32, 2), field_init_count);
}

test "parse struct literal with trailing comma" {
    const source =
        \\fn main() {
        \\    p := Point{
        \\        x: 1,
        \\        y: 2,
        \\    }
        \\}
    ;
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var found_struct_lit = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .struct_literal) found_struct_lit = true;
    }
    try std.testing.expect(found_struct_lit);
}

test "parse SIMD literal" {
    const source = "fn main() {\n    v := v4f32{ 1.0, 2.0, 3.0, 4.0 }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var found_simd = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .simd_literal) found_simd = true;
    }
    try std.testing.expect(found_simd);
}

test "parse struct literal still uses named fields" {
    const source = "fn main() {\n    p := Point{ x: 1, y: 2 }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var found_struct_lit = false;
    var found_simd = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .struct_literal) found_struct_lit = true;
        if (node.tag == .simd_literal) found_simd = true;
    }
    try std.testing.expect(found_struct_lit);
    try std.testing.expect(!found_simd);
}

test "parse anonymous struct type with field colons" {
    const source = "fn swap(a int, b int) struct { first: int, second: int } {\n    return .{ first: b, second: a }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_type = false;
    var field_count: u32 = 0;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_anon_struct) found_type = true;
        if (node.tag == .field_decl) field_count += 1;
    }
    try std.testing.expect(found_type);
    try std.testing.expectEqual(@as(u32, 2), field_count);
}

test "parse error union of anonymous struct" {
    const source = "fn parse(s string) !struct { value int, rest string } {\n    return .{ value: 0, rest: s }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_error_union = false;
    var found_anon_struct_type = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_error_union) found_error_union = true;
        if (node.tag == .type_anon_struct) found_anon_struct_type = true;
    }
    try std.testing.expect(found_error_union);
    try std.testing.expect(found_anon_struct_type);
}

test "parse bare ! void error union return type" {
    const source = "fn save(path string) ! {\n    try writeFile(path)\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_error_union = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_error_union) {
            found_error_union = true;
            // lhs should be null_node (void) for bare !
            try std.testing.expect(node.data.lhs == 0);
        }
    }
    try std.testing.expect(found_error_union);
}

test "parse anonymous struct in closure return type" {
    const source = "fn main() {\n    f := fn(x int) struct { doubled int, tripled int } {\n        return .{ doubled: x * 2, tripled: x * 3 }\n    }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_closure = false;
    var found_anon_struct_type = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .closure) found_closure = true;
        if (node.tag == .type_anon_struct) found_anon_struct_type = true;
    }
    try std.testing.expect(found_closure);
    try std.testing.expect(found_anon_struct_type);
}

test "parse anonymous struct with newline-separated fields" {
    const source = "fn coords() struct {\n    x int\n    y int\n    z int\n} {\n    return .{ x: 1, y: 2, z: 3 }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var field_count: u32 = 0;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .field_decl) field_count += 1;
    }
    try std.testing.expectEqual(@as(u32, 3), field_count);
}

test "parse syscall keyword builtin call" {
    const source = "fn main() {\n    _ = syscall.getpid()\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var found_call = false;
    var found_field_access = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .call) found_call = true;
        if (node.tag == .field_access) found_field_access = true;
    }
    try std.testing.expect(found_call);
    try std.testing.expect(found_field_access);
}

test "parse pointer to anonymous struct type" {
    const source = "fn make() &struct { x int, y int } {\n    return .{ x: 0, y: 0 }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_ptr = false;
    var found_anon_struct = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_ptr) found_ptr = true;
        if (node.tag == .type_anon_struct) found_anon_struct = true;
    }
    try std.testing.expect(found_ptr);
    try std.testing.expect(found_anon_struct);
}

test "parse method returning anonymous struct" {
    const source = "fn (p @Point) decompose() struct { x f64, y f64 } {\n    return .{ x: p.x, y: p.y }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_receiver = false;
    var found_anon_struct_type = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .receiver) found_receiver = true;
        if (node.tag == .type_anon_struct) found_anon_struct_type = true;
    }
    try std.testing.expect(found_receiver);
    try std.testing.expect(found_anon_struct_type);
}

test "parse public method with receiver" {
    const source = "pub fn (p &Point) translate(dx f64, dy f64) {\n    p.x = p.x + dx\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_pub = false;
    var found_fn = false;
    var found_receiver = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .pub_decl) found_pub = true;
        if (node.tag == .fn_decl) found_fn = true;
        if (node.tag == .receiver) found_receiver = true;
    }
    try std.testing.expect(found_pub);
    try std.testing.expect(found_fn);
    try std.testing.expect(found_receiver);
}

test "parse method with value receiver" {
    const source = "fn (p Point) area() f64 {\n    return 0.0\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_receiver = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .receiver) {
            found_receiver = true;
            // Value receiver type should be type_name (not type_ptr or type_const_ptr)
            const type_node = parser.tree.nodes.items[node.data.lhs];
            try std.testing.expectEqual(.type_name, type_node.tag);
            // Verify the type name is "Point"
            const type_name = tokens.items[type_node.main_token].slice(source);
            try std.testing.expectEqualStrings("Point", type_name);
        }
    }
    try std.testing.expect(found_receiver);
}

test "parse method with error union return type" {
    const source = "fn (c &Connection) read(buf []byte) !int {\n    return 0\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_receiver = false;
    var found_error_union = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .receiver) found_receiver = true;
        if (node.tag == .type_error_union) found_error_union = true;
    }
    try std.testing.expect(found_receiver);
    try std.testing.expect(found_error_union);
}

test "parse method with no params" {
    const source = "fn (s @Circle) area() f64 {\n    return 0.0\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_receiver = false;
    var param_count: u32 = 0;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .receiver) found_receiver = true;
        if (node.tag == .param) param_count += 1;
    }
    try std.testing.expect(found_receiver);
    try std.testing.expectEqual(@as(u32, 0), param_count);
}

test "receiver main_token points to name identifier" {
    const source = "fn (self &Point) origin() {\n    return\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    for (parser.tree.nodes.items) |node| {
        if (node.tag == .receiver) {
            // main_token should point to the receiver name "self"
            const name = tokens.items[node.main_token].slice(source);
            try std.testing.expectEqualStrings("self", name);
            break;
        }
    }
}

test "parse multiple methods on same type" {
    const source = "fn (p &Point) getX() f64 {\n    return 0.0\n}\nfn (p &Point) getY() f64 {\n    return 0.0\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var fn_count: u32 = 0;
    var receiver_count: u32 = 0;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .fn_decl) fn_count += 1;
        if (node.tag == .receiver) receiver_count += 1;
    }
    try std.testing.expectEqual(@as(u32, 2), fn_count);
    try std.testing.expectEqual(@as(u32, 2), receiver_count);
}

test "parse type declaration with simple type" {
    const source = "type A int";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_type_decl = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_decl) {
            found_type_decl = true;
            break;
        }
    }
    try std.testing.expect(found_type_decl);
}

test "parse pub type declaration" {
    const source = "pub type A int";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_pub = false;
    var found_type_decl = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .pub_decl) found_pub = true;
        if (node.tag == .type_decl) found_type_decl = true;
    }
    try std.testing.expect(found_pub);
    try std.testing.expect(found_type_decl);
}

test "parse type declaration with float type" {
    const source = "type B f64";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);
}

test "parse type declaration with pointer type" {
    const source = "type Ref &int";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_type_decl = false;
    var found_type_ptr = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_decl) found_type_decl = true;
        if (node.tag == .type_ptr) found_type_ptr = true;
    }
    try std.testing.expect(found_type_decl);
    try std.testing.expect(found_type_ptr);
}

test "parse type declaration with slice type" {
    const source = "type Bytes []byte";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_type_decl = false;
    var found_type_slice = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_decl) found_type_decl = true;
        if (node.tag == .type_slice) found_type_slice = true;
    }
    try std.testing.expect(found_type_decl);
    try std.testing.expect(found_type_slice);
}

test "parse type declaration with equals and function type" {
    const source = "type CancelFunc = fun()";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var found_type_decl = false;
    var found_type_fn = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_decl) found_type_decl = true;
        if (node.tag == .type_fn) found_type_fn = true;
    }
    try std.testing.expect(found_type_decl);
    try std.testing.expect(found_type_fn);
}

test "parse function type with unnamed params" {
    const source = "type Mapper = fun(any) any";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var found_type_fn = false;
    var param_count: u32 = 0;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_fn) found_type_fn = true;
        if (node.tag == .param) param_count += 1;
    }
    try std.testing.expect(found_type_fn);
    try std.testing.expectEqual(@as(u32, 1), param_count);
}

test "parse array type" {
    const source = "type Digest [32]byte";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var found_type_array = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_array) {
            found_type_array = true;
            try std.testing.expectEqual(@as(u32, 32), node.data.rhs);
        }
    }
    try std.testing.expect(found_type_array);
}

test "parse bracket array literal" {
    const source = "fn main() {\n    parts := [wd, path]\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    for (parser.tree.nodes.items) |node| {
        if (node.tag == .array_literal) {
            try std.testing.expectEqual(null_node, node.data.lhs);
            const extra = parser.tree.extra_data.items;
            const count = extra[node.data.rhs + 2];
            try std.testing.expectEqual(@as(u32, 2), count);
            return;
        }
    }

    return error.TestUnexpectedResult;
}

test "parse typed array literal" {
    const source = "fn main() {\n    return [32]byte{}\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var found_array_literal = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .array_literal) {
            found_array_literal = true;
            try std.testing.expect(parser.tree.nodes.items[node.data.lhs].tag == .type_array);
        }
    }
    try std.testing.expect(found_array_literal);
}

test "parse multiple type declarations" {
    const source = "pub type A int\ntype B f64";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var type_decl_count: u32 = 0;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_decl) type_decl_count += 1;
    }
    try std.testing.expectEqual(@as(u32, 2), type_decl_count);
}

test "parse try without context" {
    const source = "fn main() {\n    x := try do_work()\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    for (parser.tree.nodes.items) |node| {
        if (node.tag == .try_expr) {
            // rhs should be null_node when no context is provided
            try std.testing.expectEqual(null_node, node.data.rhs);
            return;
        }
    }
    return error.TestUnexpectedResult; // no try_expr found
}

test "parse if condition ending with field access before block" {
    const source = "fn main() {\n    if br.pos < br.end {\n        return\n    }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);
}

test "parse try with context string" {
    const source = "fn main() {\n    x := try readFile(path) :: \"loading config\"\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    for (parser.tree.nodes.items) |node| {
        if (node.tag == .try_expr) {
            // rhs should point to a string_literal node (not null_node)
            try std.testing.expect(node.data.rhs != null_node);
            const context_node = parser.tree.nodes.items[node.data.rhs];
            try std.testing.expectEqual(Node.Tag.string_literal, context_node.tag);
            return;
        }
    }
    return error.TestUnexpectedResult; // no try_expr found
}

test "parse try context in return statement" {
    const source = "fn load() !int {\n    return try parse(data) :: \"parsing data\"\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    for (parser.tree.nodes.items) |node| {
        if (node.tag == .try_expr) {
            try std.testing.expect(node.data.rhs != null_node);
            return;
        }
    }
    return error.TestUnexpectedResult;
}

test "parse try context error on missing string" {
    const source = "fn main() {\n    x := try do_work() :: 42\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    // Should have an error because :: is not followed by a string literal
    try std.testing.expect(parser.tree.errors.items.len > 0);
    try std.testing.expectEqual(Ast.ErrorTag.expected_string_literal, parser.tree.errors.items[0].tag);
}

test "parse alloc expression for slice/map/channel" {
    const source =
        "fn main() {\n" ++
        "    a := alloc([]int, 50)\n" ++
        "    b := alloc(map[string]string, 10)\n" ++
        "    c := alloc(chan[int], allocator: mem.arena)\n" ++
        "}\n";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var alloc_count: u32 = 0;
    var has_map_type = false;
    var has_chan_type = false;

    for (parser.tree.nodes.items) |node| {
        if (node.tag == .alloc_expr) {
            alloc_count += 1;
        }
        if (node.tag == .type_map) has_map_type = true;
        if (node.tag == .type_chan) has_chan_type = true;
    }

    try std.testing.expectEqual(@as(u32, 3), alloc_count);
    try std.testing.expect(has_map_type);
    try std.testing.expect(has_chan_type);
}

test "parse alloc defaults without capacity" {
    const source =
        "fn main() {\n" ++
        "    s := alloc([]int)\n" ++
        "    m := alloc(map[string]string)\n" ++
        "    c := alloc(chan[int])\n" ++
        "}\n";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    for (parser.tree.nodes.items) |node| {
        if (node.tag == .alloc_expr) {
            const start = node.data.rhs;
            try std.testing.expectEqual(null_node, parser.tree.extra_data.items[start]);
            try std.testing.expectEqual(null_node, parser.tree.extra_data.items[start + 1]);
        }
    }
}

test "parse alloc rejects non-collection type" {
    const source = "fn main() {\n    a := alloc(int, 1)\n}\n";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len > 0);
    try std.testing.expectEqual(Ast.ErrorTag.invalid_alloc_type, parser.tree.errors.items[0].tag);
}

test "parse alloc named allocator after capacity" {
    const source = "fn main() {\n    s := alloc([]int, 32, allocator: mem.arena)\n}\n";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    for (parser.tree.nodes.items) |node| {
        if (node.tag == .alloc_expr) {
            const start = node.data.rhs;
            try std.testing.expect(parser.tree.extra_data.items[start] != null_node);
            try std.testing.expect(parser.tree.extra_data.items[start + 1] != null_node);
            return;
        }
    }
    return error.TestUnexpectedResult;
}

test "parse alloc rejects positional third argument" {
    const source = "fn main() {\n    s := alloc([]int, 32, mem.arena)\n}\n";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len > 0);
}

test "parse package declaration and use import" {
    const source =
        \\package main
        \\use "fmt"
        \\pub fn main() {
        \\    fmt.println("hi")
        \\}
    ;
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var saw_package = false;
    var saw_import = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .package_decl) saw_package = true;
        if (node.tag == .import_decl) saw_import = true;
    }
    try std.testing.expect(saw_package);
    try std.testing.expect(saw_import);
}

test "parse basic inline asm expression" {
    const source = "fn main() {\n    x := asm(a -> r0, b -> r1) u64 {\n        add r0, r0, r1\n    }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var found_asm = false;
    var found_inputs: u32 = 0;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .asm_expr) found_asm = true;
        if (node.tag == .asm_input) found_inputs += 1;
    }
    try std.testing.expect(found_asm);
    try std.testing.expectEqual(@as(u32, 2), found_inputs);
}

test "parse asm with clobber list" {
    const source = "fn main() {\n    asm(x -> r0; clobber: r2, r3) {\n        mov r2, r0\n    }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var found_asm = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .asm_expr) {
            found_asm = true;
            // Check extra_data: input_count=1, then input node, then clobber_count=2
            const extra = parser.tree.extra_data.items;
            const input_count = extra[node.data.lhs];
            try std.testing.expectEqual(@as(u32, 1), input_count);
            const clobber_offset = node.data.lhs + 1 + input_count;
            const clobber_count = extra[clobber_offset];
            try std.testing.expectEqual(@as(u32, 2), clobber_count);
        }
    }
    try std.testing.expect(found_asm);
}

test "parse asm with no inputs" {
    const source = "fn main() {\n    asm() {\n        nop\n    }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var found_asm = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .asm_expr) {
            found_asm = true;
            const extra = parser.tree.extra_data.items;
            const input_count = extra[node.data.lhs];
            try std.testing.expectEqual(@as(u32, 0), input_count);
        }
    }
    try std.testing.expect(found_asm);
}

test "parse asm with platform conditionals" {
    const source = "fn main() {\n    asm(data -> r0) {\n        #x86_64 {\n            popcnt r0, r0\n        }\n        #arm64 {\n            cnt v0.8b, v0.8b\n        }\n    }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var found_asm = false;
    var platform_count: u32 = 0;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .asm_expr) found_asm = true;
        if (node.tag == .asm_platform) platform_count += 1;
    }
    try std.testing.expect(found_asm);
    try std.testing.expectEqual(@as(u32, 2), platform_count);
}

test "parse inline function" {
    const source = "inline fun add(a int, b int) int {\n    return a + b\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_inline = false;
    var found_fn = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .inline_decl) found_inline = true;
        if (node.tag == .fn_decl) found_fn = true;
    }
    try std.testing.expect(found_inline);
    try std.testing.expect(found_fn);
}

test "parse inline pub function" {
    const source = "inline pub fun sub(a int, b int) int {\n    return a - b\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found_inline = false;
    var found_pub = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .inline_decl) found_inline = true;
        if (node.tag == .pub_decl) found_pub = true;
    }
    try std.testing.expect(found_inline);
    try std.testing.expect(found_pub);
}

test "parse pub inline is error" {
    const source = "pub inline fun add(a int, b int) int {\n    return a + b\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len > 0);
}

test "parse qualified type paths" {
    const source =
        \\package csv
        \\
        \\use "io"
        \\
        \\pub Reader struct {
        \\    reader io.Reader
        \\}
        \\
        \\pub fun newReader(r io.Reader) Reader {
        \\    return Reader{ reader: r }
        \\}
    ;

    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var found_field_access = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .field_access) found_field_access = true;
    }
    try std.testing.expect(found_field_access);
}

test "recover from malformed qualified type" {
    const source =
        \\package broken
        \\
        \\Bad struct {
        \\    reader io.
        \\    next int
        \\}
    ;

    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len > 0);
}

test "parse pub named interface declaration" {
    const source =
        \\pub Hash interface {
        \\    size() int
        \\}
    ;

    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var found_pub = false;
    var found_interface = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .pub_decl) found_pub = true;
        if (node.tag == .interface_decl) found_interface = true;
    }
    try std.testing.expect(found_pub);
    try std.testing.expect(found_interface);
}

test "parse keyword receiver and keyword method name" {
    const source =
        \\Key struct { data []byte }
        \\Router struct {}
        \\fun (pub @Key) bytes() []byte {
        \\    return pub.data
        \\}
        \\fun (r &Router) use(mw ...Middleware) {}
    ;

    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);
}

test "parse tuple return type and tuple literal" {
    const source =
        \\A struct {}
        \\B struct {}
        \\fun generate() !(A, B) {
        \\    return (A{}, B{})
        \\}
    ;

    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);

    var found_type_tuple = false;
    var found_tuple_literal = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_tuple) found_type_tuple = true;
        if (node.tag == .tuple_literal) found_tuple_literal = true;
    }
    try std.testing.expect(found_type_tuple);
    try std.testing.expect(found_tuple_literal);
}

test "parse struct literal in for in loop body" {
    const source =
        \\Entry struct { name string }
        \\fun main(items []Raw) {
        \\    for raw in items {
        \\        entry := Entry{ name: raw.name }
        \\    }
        \\}
    ;

    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expectEqual(@as(usize, 0), parser.tree.errors.items.len);
}

test "parse newtype with implements" {
    const source = "type Email string {\n    implements(\n        Stringer,\n    )\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_decl and node.data.rhs != null_node) {
            found = true;
            // Verify implements_count is 1
            const impl_count = parser.tree.extra_data.items[node.data.rhs - 1];
            try std.testing.expectEqual(@as(u32, 1), impl_count);
            break;
        }
    }
    try std.testing.expect(found);
}

test "parse newtype with multiple implements" {
    const source = "type ID int {\n    implements(\n        Stringer,\n        Hasher,\n    )\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_decl and node.data.rhs != null_node) {
            found = true;
            const impl_count = parser.tree.extra_data.items[node.data.rhs - 1];
            try std.testing.expectEqual(@as(u32, 2), impl_count);
            break;
        }
    }
    try std.testing.expect(found);
}

test "parse newtype with implements braces" {
    const source = "type Email string {\n    implements {\n        Stringer\n    }\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_decl and node.data.rhs != null_node) {
            found = true;
            const impl_count = parser.tree.extra_data.items[node.data.rhs - 1];
            try std.testing.expectEqual(@as(u32, 1), impl_count);
            break;
        }
    }
    try std.testing.expect(found);
}

test "parse simple newtype has no implements" {
    const source = "type UserID int";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_decl) {
            // rhs should be null_node (no implements block)
            try std.testing.expectEqual(null_node, node.data.rhs);
            break;
        }
    }
}

test "parse newtype with qualified implements" {
    const source = "type Email string {\n    implements(\n        fmt.Stringer,\n    )\n}";
    var lexer = Lexer.init(source);
    var tokens = try lexer.tokenize(std.testing.allocator);
    defer tokens.deinit(std.testing.allocator);

    var parser = Parser.init(std.testing.allocator, tokens.items, source);
    defer parser.deinit();

    _ = try parser.parseFile();
    try std.testing.expect(parser.tree.errors.items.len == 0);

    var found = false;
    for (parser.tree.nodes.items) |node| {
        if (node.tag == .type_decl and node.data.rhs != null_node) {
            found = true;
            const impl_count = parser.tree.extra_data.items[node.data.rhs - 1];
            try std.testing.expectEqual(@as(u32, 1), impl_count);
            break;
        }
    }
    try std.testing.expect(found);
}
