//! Wire format shared by the native tools and the WASM reactor. Source bytes
//! stay in the caller's buffer. Only indices, spans, and syntax tags travel.
const std = @import("std");
const syntax = @import("ast.zig");
const Token = @import("token.zig").Token;
const Fields = std.mem.SplitIterator(u8, .scalar);

pub const Snapshot = struct {
    tokens: std.ArrayList(Token),
    tree: syntax.Ast,

    pub fn deinit(self: *Snapshot) void {
        self.tokens.deinit(self.tree.allocator);
        self.tree.deinit();
    }
};

fn number(fields: *Fields) !u32 {
    return std.fmt.parseInt(u32, fields.next() orelse return error.InvalidSnapshot, 10);
}

fn tag(comptime T: type, fields: *Fields) !T {
    return std.meta.stringToEnum(T, fields.next() orelse return error.InvalidSnapshot) orelse error.InvalidSnapshot;
}

fn location(fields: *Fields, len: usize) !Token.Loc {
    const start = try number(fields);
    const end = try number(fields);
    if (start > end or end > len) return error.InvalidSnapshot;
    return .{ .start = start, .end = end };
}

pub fn decode(allocator: std.mem.Allocator, source: []const u8, wire: []const u8) !Snapshot {
    var result: Snapshot = .{ .tokens = .empty, .tree = syntax.Ast.init(allocator, source) };
    errdefer result.deinit();
    result.tree.nodes.clearRetainingCapacity();
    var rows = std.mem.tokenizeScalar(u8, wire, '\n');
    if (!std.mem.eql(u8, rows.next() orelse "", "run-tool-snapshot-v1")) return error.InvalidSnapshot;
    while (rows.next()) |row| {
        if (std.mem.eql(u8, row, "end")) {
            if (rows.next() != null or result.tokens.items.len == 0 or result.tree.nodes.items.len == 0 or
                result.tokens.items[result.tokens.items.len - 1].tag != .eof or result.tree.nodes.items[0].tag != .root) return error.InvalidSnapshot;
            return result;
        }
        var fields = std.mem.splitScalar(u8, row, ' ');
        const kind = fields.next().?;
        if (kind.len != 1) return error.InvalidSnapshot;
        switch (kind[0]) {
            'T' => try result.tokens.append(allocator, .{ .tag = try tag(Token.Tag, &fields), .loc = try location(&fields, source.len) }),
            'N' => {
                const node_tag = try tag(syntax.Node.Tag, &fields);
                const token = try number(&fields);
                if (token >= result.tokens.items.len) return error.InvalidSnapshot;
                try result.tree.nodes.append(allocator, .{ .tag = node_tag, .main_token = token, .data = .{ .lhs = try number(&fields), .rhs = try number(&fields) } });
            },
            'X' => try result.tree.extra_data.append(allocator, try number(&fields)),
            'E' => try result.tree.errors.append(allocator, .{ .tag = try tag(syntax.Ast.ErrorTag, &fields), .loc = try location(&fields, source.len) }),
            else => return error.InvalidSnapshot,
        }
        if (fields.next() != null) return error.InvalidSnapshot;
    }
    return error.InvalidSnapshot;
}

pub fn formatSnapshot(allocator: std.mem.Allocator, source: []const u8, wire: []const u8) ![]const u8 {
    var parsed = try decode(allocator, source, wire);
    defer parsed.deinit();
    if (parsed.tree.errors.items.len != 0) return error.ParseFailed;
    var renderer = @import("formatter.zig").Formatter.init(allocator, &parsed.tree, parsed.tokens.items, source);
    defer renderer.deinit();
    return allocator.dupe(u8, try renderer.format());
}
