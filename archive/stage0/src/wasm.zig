const std = @import("std");
const Ast = @import("ast.zig");
const Token = @import("token.zig").Token;
const c = @cImport({
    @cInclude("run_fmt.h");
    @cInclude("stdlib.h");
});
const Formatter = @import("formatter.zig").Formatter;
const snapshot = @import("tool_snapshot.zig");

// The Run frontend owns its returned bytes until playground_release.
extern fn playground_frontend([*]const u8, usize, c_int, *usize) ?[*]const u8;
extern fn playground_release() void;

const heap = std.heap.c_allocator;
var result: []const u8 = "";
var owned_result: ?[]u8 = null;

export fn getResultPtr() [*]const u8 {
    return result.ptr;
}
export fn getResultLen() usize {
    return result.len;
}
export fn alloc(len: usize) ?[*]u8 {
    const bytes = heap.alloc(u8, @max(len, 1)) catch return null;
    return bytes.ptr;
}
export fn dealloc(ptr: [*]u8, len: usize) void {
    heap.free(ptr[0..@max(len, 1)]);
}

fn writeJson(value: anytype) !void {
    const bytes = try std.json.Stringify.valueAlloc(heap, value, .{});
    owned_result = bytes;
    result = bytes;
}

const Location = struct { line: u32 = 1, col: u32 = 1 };
fn advance(loc: *Location, bytes: []const u8) void {
    for (bytes) |byte| {
        if (byte == '\n') {
            loc.line += 1;
            loc.col = 1;
        } else loc.col += 1;
    }
}

const Diagnostic = struct { line: u32, col: u32, message: []const u8 };
fn diagnostic(source: []const u8, offset: usize, message: []const u8) Diagnostic {
    var loc = Location{};
    advance(&loc, source[0..@min(offset, source.len)]);
    return .{ .line = loc.line, .col = loc.col, .message = message };
}

fn checkSemantic(memory: std.mem.Allocator, source: []const u8) !?Diagnostic {
    var len: usize = 0;
    const ptr = playground_frontend(source.ptr, source.len, 2, &len);
    defer playground_release();
    if (len == 0) return null;
    const message = try memory.dupe(u8, ptr.?[0..len]);
    if (std.mem.startsWith(u8, message, "source.run:")) {
        var fields = std.mem.splitScalar(u8, message["source.run:".len..], ':');
        const line = std.fmt.parseInt(u32, fields.next() orelse "", 10) catch 0;
        const col = std.fmt.parseInt(u32, fields.next() orelse "", 10) catch 0;
        if (line != 0 and col != 0) return .{ .line = line, .col = col, .message = message };
    }
    const marker = " at byte ";
    if (std.mem.indexOf(u8, message, marker)) |at| {
        const tail = message[at + marker.len ..];
        var digits: usize = 0;
        while (digits < tail.len and std.ascii.isDigit(tail[digits])) digits += 1;
        const offset = std.fmt.parseInt(usize, tail[0..digits], 10) catch 0;
        return diagnostic(source, offset, message);
    }
    return diagnostic(source, 0, message);
}

const Action = enum { check, tokenize, parse, format, run };
const TokenEntry = struct { tag: []const u8, text: []const u8, line: u32, col: u32 };
const NodeEntry = struct { index: usize, tag: []const u8, token: []const u8, lhs: u32, rhs: u32 };

fn operate(memory: std.mem.Allocator, action: Action, source: []const u8) !void {
    var size: usize = 0;
    const ptr = playground_frontend(source.ptr, source.len, @intFromBool(action == .tokenize), &size) orelse return error.EmptySnapshot;
    var parsed = snapshot.decode(memory, source, ptr[0..size]) catch |err| {
        playground_release();
        return err;
    };
    playground_release();
    defer parsed.deinit();
    const tokens = parsed.tokens.items;
    const tree = &parsed.tree;
    switch (action) {
        .tokenize => {
            const entries = try memory.alloc(TokenEntry, tokens.len);
            var previous: usize = 0;
            var loc = Location{};
            for (tokens, entries) |token, *entry| {
                advance(&loc, source[previous..token.loc.start]);
                previous = token.loc.start;
                entry.* = .{ .tag = @tagName(token.tag), .text = token.slice(source), .line = loc.line, .col = loc.col };
            }
            try writeJson(entries);
        },
        .parse => {
            const entries = try memory.alloc(NodeEntry, tree.nodes.items.len);
            for (tree.nodes.items, entries, 0..) |node, *entry, i| {
                entry.* = .{ .index = i, .tag = @tagName(node.tag), .token = tokens[node.main_token].slice(source), .lhs = node.data.lhs, .rhs = node.data.rhs };
            }
            try writeJson(entries);
        },
        .check => {
            var errors: std.ArrayList(Diagnostic) = .empty;
            for (tree.errors.items) |issue| {
                const name = try memory.dupe(u8, @tagName(issue.tag));
                std.mem.replaceScalar(u8, name, '_', ' ');
                const message = switch (issue.tag) {
                    .expected_package_decl => "expected package declaration",
                    .expected_asm_register => "expected register name in assembly input binding",
                    .expected_arrow_right => "expected '->' in assembly input binding",
                    .unexpected_eof => "unexpected end of file",
                    .keyword_suggestion => "unexpected keyword spelling",
                    else => name,
                };
                try errors.append(memory, diagnostic(source, issue.loc.start, message));
            }
            if (errors.items.len == 0) {
                if (try checkSemantic(memory, source)) |issue| try errors.append(memory, issue);
            }
            try writeJson(.{ .ok = errors.items.len == 0, .errors = errors.items, .nodeCount = tree.nodes.items.len });
        },
        .format => {
            if (tree.errors.items.len > 0) return writeJson(.{ .ok = false, .result = "parse error" });
            var fmt = Formatter.init(memory, tree, tokens, source);
            defer fmt.deinit();
            try writeJson(.{ .ok = true, .result = try fmt.format() });
        },
        .run => {
            if (tree.errors.items.len > 0) {
                const issue = diagnostic(source, tree.errors.items[0].loc.start, "");
                return runError("", try std.fmt.allocPrint(memory, "parse error at line {d}, col {d}", .{ issue.line, issue.col }));
            }
            if (try checkSemantic(memory, source)) |issue| return runError("", issue.message);
            var output: std.ArrayList(u8) = .empty;
            var interp = Interpreter.init(tree.nodes.items, tree.extra_data.items, tokens, source, &output, memory);
            defer interp.deinit();
            const main = interp.findFunction("main") orelse return runError("", "no main function found");
            interp.execBlock(interp.nodes[main].data.rhs);
            if (interp.has_error) return runError(output.items, interp.err_msg);
            try writeJson(.{ .ok = true, .output = output.items });
        },
    }
}

fn runError(output: []const u8, message: []const u8) !void {
    try writeJson(.{ .ok = false, .output = output, .@"error" = message });
}

fn dispatch(action: Action, ptr: [*]const u8, len: usize) void {
    if (owned_result) |previous| heap.free(previous);
    owned_result = null;
    var arena = std.heap.ArenaAllocator.init(heap);
    defer arena.deinit();
    operate(arena.allocator(), action, ptr[0..len]) catch {
        result = switch (action) {
            .check => "{\"ok\":false,\"errors\":[{\"line\":1,\"col\":1,\"message\":\"frontend failed\"}],\"nodeCount\":0}",
            .parse, .tokenize => "[]",
            .format => "{\"ok\":false,\"result\":\"frontend failed\"}",
            .run => "{\"ok\":false,\"output\":\"\",\"error\":\"frontend failed\"}",
        };
    };
}
export fn check(ptr: [*]const u8, len: usize) void {
    dispatch(.check, ptr, len);
}
export fn tokenize(ptr: [*]const u8, len: usize) void {
    dispatch(.tokenize, ptr, len);
}
export fn parse(ptr: [*]const u8, len: usize) void {
    dispatch(.parse, ptr, len);
}
export fn format(ptr: [*]const u8, len: usize) void {
    dispatch(.format, ptr, len);
}
export fn run(ptr: [*]const u8, len: usize) void {
    dispatch(.run, ptr, len);
}

const Value = union(enum) {
    int: i64,
    float: f64,
    string: []const u8,
    boolean: bool,
    none,
};

const Interpreter = struct {
    nodes: []const Ast.Node,
    extra_data: []const Ast.NodeIndex,
    tokens: []const Token,
    source: []const u8,
    output: *std.ArrayList(u8),
    allocator: std.mem.Allocator,
    /// Variable scope — simple flat list, push/pop for blocks.
    vars: std.ArrayList(Binding),
    returning: ?Value = null,
    call_depth: usize = 0,
    step_count: u32 = 0,
    has_error: bool = false,
    err_msg: []const u8 = "",

    const Binding = struct {
        name: []const u8,
        value: Value,
    };

    const max_steps: u32 = 100_000;

    fn init(
        nodes: []const Ast.Node,
        extra_data: []const Ast.NodeIndex,
        tokens: []const Token,
        source: []const u8,
        output: *std.ArrayList(u8),
        memory: std.mem.Allocator,
    ) Interpreter {
        return .{
            .nodes = nodes,
            .extra_data = extra_data,
            .tokens = tokens,
            .source = source,
            .output = output,
            .allocator = memory,
            .vars = .empty,
        };
    }

    fn deinit(self: *Interpreter) void {
        self.vars.deinit(self.allocator);
    }

    fn setError(self: *Interpreter, msg: []const u8) void {
        self.has_error = true;
        self.err_msg = msg;
    }

    fn stepCheck(self: *Interpreter) bool {
        self.step_count += 1;
        if (self.step_count > max_steps) {
            self.setError("execution limit exceeded (possible infinite loop)");
            return false;
        }
        return true;
    }

    fn lookupVar(self: *Interpreter, name: []const u8) ?Value {
        // Search backwards for most recent binding
        var i = self.vars.items.len;
        while (i > 0) {
            i -= 1;
            if (std.mem.eql(u8, self.vars.items[i].name, name)) {
                return self.vars.items[i].value;
            }
        }
        return null;
    }

    fn tokenText(self: *Interpreter, tok_idx: u32) []const u8 {
        if (tok_idx >= self.tokens.len) return "";
        const tok = self.tokens[tok_idx];
        if (tok.loc.start >= tok.loc.end) return "";
        return self.source[tok.loc.start..tok.loc.end];
    }

    fn findFunction(self: *Interpreter, name: []const u8) ?Ast.NodeIndex {
        for (self.nodes, 0..) |node, i| {
            if (node.tag == .fn_decl and std.mem.eql(u8, self.getFnName(node.main_token), name)) return @intCast(i);
        }
        return null;
    }

    fn getFnName(self: *Interpreter, fn_tok: u32) []const u8 {
        // Skip past kw_fun and any newlines/receiver to find function name
        var pos = fn_tok + 1;
        while (pos < self.tokens.len) {
            const tag = self.tokens[pos].tag;
            if (tag == .newline) {
                pos += 1;
                continue;
            }
            // Skip receiver: (self &Type)
            if (tag == .l_paren) {
                // Find matching r_paren
                var depth: u32 = 1;
                pos += 1;
                while (pos < self.tokens.len and depth > 0) {
                    if (self.tokens[pos].tag == .l_paren) depth += 1;
                    if (self.tokens[pos].tag == .r_paren) depth -= 1;
                    pos += 1;
                }
                // Skip newlines after receiver
                while (pos < self.tokens.len and self.tokens[pos].tag == .newline) pos += 1;
                break;
            }
            break;
        }
        if (pos < self.tokens.len and self.tokens[pos].tag == .identifier) {
            return self.tokenText(pos);
        }
        return "";
    }

    fn execBlock(self: *Interpreter, node_idx: Ast.NodeIndex) void {
        if (self.has_error) return;
        const node = self.nodes[node_idx];
        if (node.tag != .block) return;

        const start = node.data.lhs;
        const count = node.data.rhs;
        const saved_vars_len = self.vars.items.len;

        var j: u32 = 0;
        while (j < count) : (j += 1) {
            if (self.has_error or self.returning != null) break;
            const stmt_idx = self.extra_data[start + j];
            self.execStmt(stmt_idx);
        }

        // Pop scope
        self.vars.shrinkRetainingCapacity(saved_vars_len);
    }

    fn execStmt(self: *Interpreter, node_idx: Ast.NodeIndex) void {
        if (self.has_error) return;
        if (!self.stepCheck()) return;

        const node = self.nodes[node_idx];
        switch (node.tag) {
            .let_decl, .var_decl => {
                // main_token = kw_let/kw_var, next identifier is var name
                var pos = node.main_token + 1;
                while (pos < self.tokens.len and self.tokens[pos].tag == .newline) pos += 1;
                const name = self.tokenText(pos);
                const val = if (node.data.rhs != Ast.null_node) self.evalExpr(node.data.rhs) else Value{ .none = {} };
                self.vars.append(self.allocator, .{ .name = name, .value = val }) catch {
                    self.setError("out of memory");
                };
            },
            .short_var_decl => {
                // main_token = identifier, := follows
                const name = self.tokenText(node.main_token);
                const val = if (node.data.rhs != Ast.null_node) self.evalExpr(node.data.rhs) else Value{ .none = {} };
                self.vars.append(self.allocator, .{ .name = name, .value = val }) catch {
                    self.setError("out of memory");
                };
            },
            .assign => {
                // lhs = target (ident), rhs = value
                const target = self.nodes[node.data.lhs];
                if (target.tag == .ident) {
                    const name = self.tokenText(target.main_token);
                    const val = self.evalExpr(node.data.rhs);
                    // Find and update existing variable
                    var i = self.vars.items.len;
                    while (i > 0) {
                        i -= 1;
                        if (std.mem.eql(u8, self.vars.items[i].name, name)) {
                            self.vars.items[i].value = val;
                            return;
                        }
                    }
                    self.setError("undefined variable in assignment");
                }
            },
            .expr_stmt => {
                _ = self.evalExpr(node.data.lhs);
            },
            .if_stmt => {
                const cond = self.evalExpr(node.data.lhs);
                const is_true = switch (cond) {
                    .boolean => |b| b,
                    .int => |n| n != 0,
                    .none => false,
                    else => true,
                };
                // extra_data: [then_block, else_node]
                const then_node = self.extra_data[node.data.rhs];
                const else_node = self.extra_data[node.data.rhs + 1];
                if (is_true) {
                    self.execBlock(then_node);
                } else if (else_node != Ast.null_node) {
                    const else_n = self.nodes[else_node];
                    if (else_n.tag == .block) {
                        self.execBlock(else_node);
                    } else if (else_n.tag == .if_stmt) {
                        self.execStmt(else_node);
                    }
                }
            },
            .for_stmt, .for_in_stmt => {
                self.execFor(node_idx);
            },
            .return_stmt => {
                self.returning = self.evalExpr(node.data.lhs);
            },
            .block => {
                self.execBlock(node_idx);
            },
            else => {
                self.setError("unsupported statement in playground");
            },
        }
    }

    fn execFor(self: *Interpreter, node_idx: Ast.NodeIndex) void {
        const node = self.nodes[node_idx];
        if (node.tag == .for_in_stmt) {
            const header = node.forIn(self.extra_data);
            const lhs_node = self.nodes[header.iterable];
            if (header.second != Ast.null_node or lhs_node.tag != .range) {
                self.setError("unsupported iterable in playground");
                return;
            }
            const iter_name = self.tokenText(self.nodes[header.first].main_token);

            const start_val = self.evalExpr(lhs_node.data.lhs);
            const end_val = self.evalExpr(lhs_node.data.rhs);

            const start_int = switch (start_val) {
                .int => |n| n,
                else => {
                    self.setError("range start must be an integer");
                    return;
                },
            };
            const end_int = switch (end_val) {
                .int => |n| n,
                else => {
                    self.setError("range end must be an integer");
                    return;
                },
            };

            const saved_vars_len = self.vars.items.len;
            self.vars.append(self.allocator, .{ .name = iter_name, .value = .{ .int = start_int } }) catch {
                self.setError("out of memory");
                return;
            };
            const var_idx = self.vars.items.len - 1;

            var i = start_int;
            while (i < end_int) : (i += 1) {
                if (self.has_error or self.returning != null) break;
                if (!self.stepCheck()) break;
                self.vars.items[var_idx].value = .{ .int = i };
                self.execBlock(node.data.rhs);
            }

            self.vars.shrinkRetainingCapacity(saved_vars_len);
        } else if (node.data.lhs == Ast.null_node) {
            // Infinite loop: for { body } — run with step limit
            while (!self.has_error and self.returning == null) {
                if (!self.stepCheck()) break;
                self.execBlock(node.data.rhs);
            }
        } else {
            // Conditional loop: for cond { body }
            while (!self.has_error and self.returning == null) {
                if (!self.stepCheck()) break;
                const cond = self.evalExpr(node.data.lhs);
                const is_true = switch (cond) {
                    .boolean => |b| b,
                    .int => |n| n != 0,
                    .none => false,
                    else => true,
                };
                if (!is_true) break;
                self.execBlock(node.data.rhs);
            }
        }
    }

    // Match the Run literal grammar, including \0 followed by a digit.
    fn stringValue(self: *Interpreter, token: []const u8) Value {
        if (token.len < 2) return self.fail("invalid string literal");
        const text = token[1 .. token.len - 1];
        const out = self.allocator.alloc(u8, text.len) catch return self.fail("out of memory");
        var i: usize = 0;
        var used: usize = 0;
        while (i < text.len) : (i += 1) {
            if (text[i] == '\\') {
                i += 1;
                if (i == text.len) return self.fail("invalid string literal");
                out[used] = switch (text[i]) {
                    '0' => 0,
                    't' => '\t',
                    'r' => '\r',
                    'n' => '\n',
                    '\\', '"' => text[i],
                    else => return self.fail("unsupported string escape"),
                };
            } else {
                out[used] = text[i];
            }
            used += 1;
        }
        return .{ .string = out[0..used] };
    }

    fn evalExpr(self: *Interpreter, node_idx: Ast.NodeIndex) Value {
        if (self.has_error) return .{ .none = {} };
        if (node_idx == Ast.null_node) return .{ .none = {} };
        if (!self.stepCheck()) return .{ .none = {} };

        const node = self.nodes[node_idx];
        switch (node.tag) {
            .char_literal => return .{ .int = node.data.lhs },
            .int_literal => {
                const text = self.tokenText(node.main_token);
                const val = std.fmt.parseInt(i64, text, 0) catch return self.fail("invalid integer literal");
                return .{ .int = val };
            },
            .float_literal => {
                const text = self.tokenText(node.main_token);
                const val = std.fmt.parseFloat(f64, text) catch return self.fail("invalid float literal");
                return .{ .float = val };
            },
            .string_literal => return self.stringValue(self.tokenText(node.main_token)),
            .bool_literal => {
                const text = self.tokenText(node.main_token);
                return .{ .boolean = std.mem.eql(u8, text, "true") };
            },
            .null_literal => {
                return .{ .none = {} };
            },
            .ident => {
                const name = self.tokenText(node.main_token);
                if (self.lookupVar(name)) |val| return val;
                self.setError("undefined variable");
                return .{ .none = {} };
            },
            .binary_op => {
                return self.evalBinaryOp(node_idx);
            },
            .unary_op => {
                const op_text = self.tokenText(node.main_token);
                const child = self.nodes[node.data.lhs];
                if (child.tag == .int_literal and std.mem.eql(u8, op_text, "-")) {
                    const magnitude = std.fmt.parseInt(u64, self.tokenText(child.main_token), 0) catch return self.fail("invalid integer literal");
                    if (magnitude == 1 << 63) return .{ .int = std.math.minInt(i64) };
                }
                const operand = self.evalExpr(node.data.lhs);
                if (std.mem.eql(u8, op_text, "-")) {
                    switch (operand) {
                        .int => |n| return .{ .int = -%n },
                        .float => |n| return .{ .float = -n },
                        else => return .{ .none = {} },
                    }
                }
                if (std.mem.eql(u8, op_text, "!") or std.mem.eql(u8, op_text, "not")) {
                    switch (operand) {
                        .boolean => |b| return .{ .boolean = !b },
                        else => return .{ .none = {} },
                    }
                }
                return .{ .none = {} };
            },
            .call => {
                return self.evalCall(node_idx);
            },
            .if_expr => {
                const cond = self.evalExpr(node.data.lhs);
                const is_true = switch (cond) {
                    .boolean => |b| b,
                    .int => |n| n != 0,
                    .none => false,
                    else => true,
                };
                const then_expr = self.extra_data[node.data.rhs];
                const else_expr = self.extra_data[node.data.rhs + 1];
                return if (is_true) self.evalExpr(then_expr) else self.evalExpr(else_expr);
            },
            else => return self.fail("unsupported expression in playground"),
        }
    }

    fn evalBinaryOp(self: *Interpreter, node_idx: Ast.NodeIndex) Value {
        const node = self.nodes[node_idx];
        const lhs = self.evalExpr(node.data.lhs);
        const op = self.tokens[node.main_token].tag;
        if (lhs == .boolean) {
            if (op == .kw_and and !lhs.boolean) return lhs;
            if (op == .kw_or and lhs.boolean) return lhs;
        }
        const rhs = self.evalExpr(node.data.rhs);
        if (lhs == .string and rhs == .string) {
            return switch (op) {
                .plus => .{ .string = std.mem.concat(self.allocator, u8, &.{ lhs.string, rhs.string }) catch return self.fail("out of memory") },
                .equal_equal => .{ .boolean = std.mem.eql(u8, lhs.string, rhs.string) },
                .bang_equal => .{ .boolean = !std.mem.eql(u8, lhs.string, rhs.string) },
                else => self.fail("unsupported string operator in playground"),
            };
        }
        if (lhs == .boolean and rhs == .boolean) {
            return switch (op) {
                .kw_and, .kw_or => rhs,
                .equal_equal => .{ .boolean = lhs.boolean == rhs.boolean },
                .bang_equal => .{ .boolean = lhs.boolean != rhs.boolean },
                else => self.fail("unsupported boolean operator in playground"),
            };
        }
        if (lhs == .float or rhs == .float) {
            const l: f64 = switch (lhs) {
                .float => |x| x,
                .int => |x| @floatFromInt(x),
                else => return self.fail("expected number"),
            };
            const r: f64 = switch (rhs) {
                .float => |x| x,
                .int => |x| @floatFromInt(x),
                else => return self.fail("expected number"),
            };
            return switch (op) {
                .plus => .{ .float = l + r },
                .minus => .{ .float = l - r },
                .star => .{ .float = l * r },
                .slash => .{ .float = l / r },
                .equal_equal => .{ .boolean = l == r },
                .bang_equal => .{ .boolean = l != r },
                .less => .{ .boolean = l < r },
                .greater => .{ .boolean = l > r },
                .less_equal => .{ .boolean = l <= r },
                .greater_equal => .{ .boolean = l >= r },
                else => self.fail("unsupported float operator in playground"),
            };
        }
        if (lhs != .int or rhs != .int) return self.fail("unsupported operands in playground");
        const l = lhs.int;
        const r = rhs.int;
        return switch (op) {
            .plus => .{ .int = l +% r },
            .minus => .{ .int = l -% r },
            .star => .{ .int = l *% r },
            .slash => if (r == 0) self.fail("division by zero") else .{ .int = if (r == -1) -%l else @divTrunc(l, r) },
            .percent => if (r == 0) self.fail("division by zero") else .{ .int = if (r == -1) 0 else @rem(l, r) },
            .equal_equal => .{ .boolean = l == r },
            .bang_equal => .{ .boolean = l != r },
            .less => .{ .boolean = l < r },
            .greater => .{ .boolean = l > r },
            .less_equal => .{ .boolean = l <= r },
            .greater_equal => .{ .boolean = l >= r },
            else => self.fail("unsupported integer operator in playground"),
        };
    }

    fn fail(self: *Interpreter, message: []const u8) Value {
        self.setError(message);
        return .none;
    }

    fn listSize(self: *Interpreter, start: u32) usize {
        var count: usize = 0;
        while (start + count < self.extra_data.len and self.extra_data[start + count] != count) : (count += 1) {}
        return count;
    }

    fn evalCall(self: *Interpreter, id: Ast.NodeIndex) Value {
        const node = self.nodes[id];
        const callee = self.nodes[node.data.lhs];
        const qualified = callee.tag == .field_access;
        const name = self.tokenText(callee.main_token + @intFromBool(qualified));
        const args = self.allocator.alloc(Value, self.listSize(node.data.rhs)) catch return self.fail("out of memory");
        for (args, 0..) |*v, i| v.* = self.evalExpr(self.extra_data[node.data.rhs + i]);
        if (self.has_error) return .none;
        if (qualified) {
            if (!std.mem.eql(u8, self.tokenText(self.nodes[callee.data.lhs].main_token), "fmt")) return self.fail("unsupported method in playground");
        } else if (self.findFunction(name)) |fn_id| {
            const decl = self.nodes[fn_id];
            if (self.listSize(decl.data.lhs) != args.len) return self.fail("argument count mismatch");
            if (self.call_depth >= 128) return self.fail("playground call depth exceeded");
            self.call_depth += 1;
            defer self.call_depth -= 1;
            const previous = self.vars;
            self.vars = .empty;
            defer {
                self.vars.deinit(self.allocator);
                self.vars = previous;
                self.returning = null;
            }
            for (args, 0..) |v, i| {
                const param = self.nodes[self.extra_data[decl.data.lhs + i]];
                self.vars.append(self.allocator, .{ .name = self.tokenText(param.main_token), .value = v }) catch return self.fail("out of memory");
            }
            self.execBlock(decl.data.rhs);
            return self.returning orelse .none;
        }
        const formatted = std.mem.eql(u8, name, "printf") or std.mem.eql(u8, name, "sprintf");
        const newline = std.mem.eql(u8, name, "println") or std.mem.eql(u8, name, "sprintln") or std.mem.eql(u8, name, "eprintln");
        if (!formatted and !newline and !std.mem.eql(u8, name, "print") and !std.mem.eql(u8, name, "sprint")) return self.fail("unsupported function in playground");
        const boxed = self.allocator.alloc(c.run_any_t, args.len) catch return self.fail("out of memory");
        for (args, boxed) |v, *out| out.* = switch (v) {
            .int => |i| c.run_any_int(i),
            .float => |n| c.run_any_float(n),
            .string => |str| c.run_any_string(c.run_string_from_parts(str.ptr, str.len)),
            .boolean => |b| c.run_any_bool(b),
            .none => c.run_any_null(),
        };
        const rendered = if (formatted) blk: {
            if (args.len == 0 or args[0] != .string) return self.fail("format string expected");
            break :blk c.run_fmt_sprintf_args(boxed[0].val.s, boxed[1..].ptr, args.len - 1);
        } else if (newline or !qualified) c.run_fmt_sprintln_args(boxed.ptr, args.len) else c.run_fmt_sprint_args(boxed.ptr, args.len);
        defer c.free(@constCast(rendered.ptr));
        const bytes = if (rendered.len == 0) "" else rendered.ptr[0..rendered.len];
        if (name[0] == 's') return .{ .string = self.allocator.dupe(u8, bytes) catch return self.fail("out of memory") };
        const output = if (!qualified and !newline and bytes.len > 0) bytes[0 .. bytes.len - 1] else bytes;
        self.output.appendSlice(self.allocator, output) catch return self.fail("out of memory");
        return .none;
    }
};
