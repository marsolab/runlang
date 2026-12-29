//! Bounded expansion of leaf functions and explicit Run inline declarations in a verified module.
//! Rebase branches by instruction index, never by target machine code size.
const std = @import("std");
const ir = @import("native_ir.zig");
const A = std.mem.Allocator;
const Body = std.ArrayList(ir.Inst);
const Candidates = std.StringHashMapUnmanaged(ir.Function);

// Avoid expanding recursive call graphs or growing hosted frames past a page.
// Retain every original definition for address-taking and external callers.
const leaf = @import("native_leaf.zig");
pub const hosted_slots = 448;
const Limits = struct { slots: usize = hosted_slots, code: usize = 1024, machine: leaf.Machine = .none };
fn eligible(f: ir.Function, comptime limits: Limits) bool {
    if (f.slots > limits.slots or f.body.len > limits.code) return false;
    // A small helper can force its entire caller onto the stack. Implicit
    // expansion is restricted to freestanding callers proven spill-free below.
    if (!f.inline_hint and (limits.machine == .none or f.body.len > 20 or f.slots > 16 or f.params > 4)) return false;
    for (f.body) |i| {
        if (i.op == .indirect and !f.inline_hint) return false;
        if (i.op == .call and !std.mem.eql(u8, i.symbol, "run_morestack") and
            !std.mem.eql(u8, i.symbol, "run_preemption_check") and
            !std.mem.eql(u8, i.symbol, "run_loop_poll") and
            !std.mem.eql(u8, i.symbol, "run_atomic_word_add") and
            !std.mem.eql(u8, i.symbol, "run_atomic_word_cas") and
            !std.mem.eql(u8, i.symbol, "run_atomic_word_swap") and
            !std.mem.eql(u8, i.symbol, "run_wasi_safepoint") and
            !std.mem.eql(u8, i.symbol, "run_native_atomic_wait_word") and
            !std.mem.eql(u8, i.symbol, "run_native_atomic_wake_word")) return false;
    }
    return true;
}

fn appendCall(a: A, out: *Body, callee: ir.Function, call: ir.Inst, base: u32, comptime limits: Limits) !void {
    // Copy arguments in parallel into a disjoint range. The callee may assign
    // to its parameters or receive the same source more than once.
    for (call.args, 0..) |arg, index|
        try out.append(a, .{ .op = .copy, .a = arg, .dst = base + @as(u32, @intCast(index)) });
    const start = out.items.len;
    var labels: [limits.code]u32 = undefined;
    for (callee.body, 0..) |original, pc| {
        labels[pc] = @intCast(out.items.len);
        var i = original;
        // No frame is entered here. Keep polls in the loop body as well
        // as the probe on the original, separately callable definition.
        if (pc == 0 and i.op == .call and !i.has_value and i.args.len == 0 and
            std.mem.eql(u8, i.symbol, "run_morestack")) continue;
        switch (i.op) {
            .ret => {
                if (i.has_value) try out.append(a, .{ .op = .copy, .dst = call.dst, .a = base + i.a });
                // The final return may be a branch target too.
                try out.append(a, .{ .op = .jump, .target = limits.code });
                continue;
            },
            .call, .atomic, .indirect => {
                if (i.op == .indirect) i.a += base;
                const args = try a.dupe(u32, i.args);
                for (args) |*arg| arg.* += base;
                i.args = args;
                if (i.has_value) i.dst += base;
            },
            .jump => {},
            .jump_zero => i.a += base,
            .addr, .literal, .literal_table, .imm => i.dst += base,
            else => {
                i.dst += base;
                i.a += base;
                if (!i.op.unary()) i.b += base;
            },
        }
        try out.append(a, i);
    }
    for (out.items[start..]) |*i| {
        if (i.op == .jump or i.op == .jump_zero)
            i.target = if (i.target == limits.code) @intCast(out.items.len) else labels[i.target];
    }
}

// Returning from an inlined function can leave a jump over a dead
// fallback return. Remove only code with no possible incoming edge and
// preserve the module's final return. Running this after rebasing keeps
// original caller labels and inline-local labels in the same coordinate
// system.
fn compact(out: *Body, comptime limits: Limits) void {
    const body = out.items;
    var target = [_]bool{false} ** limits.code;
    var keep = [_]bool{false} ** limits.code;
    var reads = [_]u8{0} ** limits.slots;
    for (body) |inst| switch (inst.op) {
        .jump, .jump_zero => {
            target[inst.target] = true;
            if (inst.op == .jump_zero) reads[inst.a] +|= 1;
        },
        .imm, .literal, .literal_table, .addr => {},
        .ret => if (inst.has_value) {
            reads[inst.a] +|= 1;
        },
        .call, .indirect, .atomic => {
            if (inst.op == .indirect) reads[inst.a] +|= 1;
            for (inst.args) |arg| reads[arg] +|= 1;
        },
        else => {
            reads[inst.a] +|= 1;
            if (!inst.op.unary()) reads[inst.b] +|= 1;
        },
    };
    var falls = true;
    var previous: usize = 0;
    for (body, 0..) |i, pc| {
        if (!falls and !target[pc] and (pc + 1 < body.len or body[previous].op == .ret)) continue;
        if (pc > 0 and falls and !target[pc] and i.op == .copy and reads[i.a] == 1) {
            const producer = &body[previous];
            // The copy has no other predecessor, and no instruction
            // between production and use can observe the destination.
            if (producer.op != .jump_zero and producer.has_value and producer.dst == i.a) {
                producer.dst = i.dst;
                continue;
            }
        }
        keep[pc] = true;
        previous = pc;
        falls = i.op != .ret and i.op != .jump;
    }
    var next = body.len;
    var pos = next;
    while (pos > 0) {
        pos -= 1;
        if (!keep[pos]) continue;
        if (body[pos].op == .jump and body[pos].target == next) {
            keep[pos] = false;
            continue;
        }
        next = pos;
    }
    var labels: [limits.code]u32 = undefined;
    var count: u32 = 0;
    for (body, 0..) |i, pc| {
        labels[pc] = count;
        if (!keep[pc]) continue;
        body[count] = i;
        count += 1;
    }
    out.items = body[0..count];
    for (out.items) |*i| {
        if (i.op == .jump or i.op == .jump_zero) i.target = labels[i.target];
    }
}

fn rewrite(a: A, f: *ir.Function, candidates: *const Candidates, comptime limits: Limits) !bool {
    if (f.slots >= limits.slots or f.body.len >= limits.code) return false;
    var labels: [limits.code]u32 = undefined;
    var budget = limits.code - f.body.len;
    var slots = f.slots;
    var out: Body = .empty;
    for (f.body, 0..) |i, pc| {
        labels[pc] = if (out.items.len == 0) @intCast(pc) else @intCast(out.items.len);
        if (i.op == .call) {
            if (candidates.get(i.symbol)) |callee| {
                const cost = callee.params + 2 * callee.body.len;
                if (cost <= budget and slots + callee.slots <= limits.slots and !std.mem.eql(u8, f.name, callee.name)) {
                    if (out.items.len == 0) try out.appendSlice(a, f.body[0..pc]);
                    try appendCall(a, &out, callee, i, slots, limits);
                    slots += callee.slots;
                    budget -= cost;
                    continue;
                }
            }
        }
        if (out.items.len > 0) try out.append(a, i);
    }
    if (out.items.len == 0) return false;
    // Only the original caller branches still refer to original indices.
    for (f.body, 0..) |i, pc| {
        if (i.op == .jump or i.op == .jump_zero) out.items[labels[pc]].target = labels[i.target];
    }
    if (limits.machine == .none) compact(&out, limits);
    if (limits.machine != .none) {
        // Only exceed the normal frame budget when the entire expanded
        // function can run without a frame, spills or calls.
        var projected = f.*;
        projected.slots = slots;
        projected.body = out.items;
        var scratch = std.heap.ArenaAllocator.init(a);
        defer scratch.deinit();
        if (try limits.machine.plan(scratch.allocator(), projected) == null) {
            out.deinit(a);
            return false;
        }
    }
    f.body = try out.toOwnedSlice(a);
    f.slots = slots;
    return true;
}

pub fn expand(a: A, functions: []ir.Function, machine: leaf.Machine) !bool {
    const changed = try expandWithin(a, functions, .{});
    if (machine != .none) {
        switch (machine) {
            .none => unreachable,
            inline else => |m| if (try expandWithin(a, functions, .{ .slots = leaf.max_slots, .code = leaf.max_code, .machine = m })) return true,
        }
    }
    return changed;
}

fn expandWithin(a: A, functions: []ir.Function, comptime limits: Limits) !bool {
    var changed = false;
    // Process nested leaf helpers from the innermost calls outwards.
    for (0..4) |_| {
        var candidates: Candidates = .empty;
        defer candidates.deinit(a);
        for (functions) |f| {
            if (eligible(f, limits)) try candidates.put(a, f.name, f);
        }
        if (candidates.count() == 0) break;
        var updated = false;
        for (functions) |*f| {
            if (try rewrite(a, f, &candidates, limits)) updated = true;
        }
        if (!updated) break;
        changed = true;
    }
    return changed;
}
