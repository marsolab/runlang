/// Unmodified file bytes occupy a distinct range of the compilation's source
/// buffer. Each file has its own EOF token and is parsed independently.
pub const File = struct {
    path: []const u8,
    source: []const u8,
    bundled: bool = false,
    start: u32,
    package: usize,
    first_node: u32,
    end_node: u32,
    decls_start: u32,
    decls_count: u32,
};

pub const Location = struct {
    path: []const u8,
    source: []const u8,
    offset: u32,
};

pub fn locate(files: []const File, source: []const u8, path: []const u8, offset: u32) Location {
    var lo: usize = 0;
    var hi = files.len;
    while (lo < hi) {
        const mid = lo + (hi - lo) / 2;
        if (files[mid].start <= offset) lo = mid + 1 else hi = mid;
    }
    if (lo == 0) return .{ .source = source, .path = path, .offset = offset };
    const file = files[lo - 1];
    return .{ .source = file.source, .path = file.path, .offset = offset - file.start };
}
