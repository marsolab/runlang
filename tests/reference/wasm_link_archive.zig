//! Lazy extraction through the wasm toolchain's GNU ar symbol index.
//! Archive offsets identify members, so aliases are activated only once.
const std = @import("std");
const obj = @import("wasm_link_object.zig");
const A = std.mem.Allocator;
const Member = struct { archive: []const u8, offset: usize };
fn readMember(contents: []const u8, offset: usize) ![]const u8 {
    if (offset > contents.len or contents.len - offset < 60) return error.InvalidArchiveOffset;
    const h = contents[offset..][0..60];
    if (!obj.same(h[58..60], "`\n")) return error.InvalidArchiveHeader;
    const size = try std.fmt.parseUnsigned(usize, std.mem.trim(u8, h[48..58], " "), 10);
    const body = contents[offset + 60 ..];
    if (size > body.len) return error.TruncatedArchive;
    return body[0..size];
}
pub const Inputs = struct {
    a: A,
    active: std.ArrayList(obj.Object) = .empty,
    defined: std.StringHashMapUnmanaged(void) = .empty,
    providers: std.StringHashMapUnmanaged(Member) = .empty,
    loaded: std.AutoHashMapUnmanaged(usize, void) = .empty,

    pub fn add(self: *Inputs, io: std.Io, path: []const u8) !void {
        const data = std.Io.Dir.cwd().readFileAlloc(io, path, self.a, .limited(256 * 1024 * 1024)) catch |err| {
            std.log.err("cannot read wasm link input {s}: {s}", .{ path, @errorName(err) });
            return err;
        };
        if (std.mem.startsWith(u8, data, "!<arch>\n")) {
            const index = try readMember(data, 8);
            if (!obj.same(std.mem.trimEnd(u8, data[8..24], " "), "/")) return error.ExpectedGnuArchiveIndex;
            if (index.len < 4) return error.TruncatedArchiveIndex;
            const count = std.mem.readInt(u32, index[0..4], .big);
            if (count > (index.len - 4) / 4) return error.TruncatedArchiveIndex;
            var names = index[4 + @as(usize, count) * 4 ..];
            for (0..count) |i| {
                const len = std.mem.indexOfScalar(u8, names, 0) orelse return error.TruncatedArchiveIndex;
                const entry = try self.providers.getOrPut(self.a, names[0..len]);
                if (!entry.found_existing) entry.value_ptr.* = .{ .archive = data, .offset = std.mem.readInt(u32, index[4 + i * 4 ..][0..4], .big) };
                names = names[len + 1 ..];
            }
        } else {
            try self.activate(data, path);
        }
    }

    fn activate(self: *Inputs, data: []const u8, name: []const u8) !void {
        const o = obj.parse(self.a, data) catch |err| {
            std.log.err("{s}: {s}", .{ name, @errorName(err) });
            return err;
        };
        for (o.symbols.items) |s| if (!s.local and !s.undefined and s.kind != .section) try self.defined.put(self.a, s.name, {});
        try self.active.append(self.a, o);
    }

    fn need(self: *Inputs, name: []const u8) !void {
        if (self.defined.contains(name)) return;
        const member = self.providers.get(name) orelse return;
        const data = try readMember(member.archive, member.offset);
        const seen = try self.loaded.getOrPut(self.a, @intFromPtr(data.ptr));
        if (!seen.found_existing) try self.activate(data, name);
    }

    pub fn hasEntry(self: *Inputs, name: []const u8) bool {
        if (self.defined.contains(name)) return true;
        for (self.active.items) |o| for (o.exports.items) |exp| if (obj.same(exp.name, name)) return true;
        return false;
    }

    pub fn select(self: *Inputs) !void {
        if (!self.hasEntry("_start") and !self.hasEntry("main") and !self.hasEntry("__main_argc_argv") and !self.hasEntry("__main_void")) {
            try self.need("_start");
            if (!self.hasEntry("_start")) try self.need("main");
            if (!self.hasEntry("_start") and !self.hasEntry("main")) try self.need("__main_argc_argv");
        }
        // The libc argc/argv adapter references the C main weakly. Select the
        // runtime's real main when the input defines the generated Run entry.
        if (self.hasEntry("_start") and self.defined.contains("run_main__main")) try self.need("__main_argc_argv");
        var i: usize = 0;
        while (i < self.active.items.len) : (i += 1) {
            for (self.active.items[i].symbols.items) |s| if (s.undefined and !s.weak and (s.kind == .data or s.kind == .function)) try self.need(s.name);
        }
    }
};
