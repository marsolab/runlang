"""Regenerate the unrolled Montgomery multipliers at the end of bigmod.run.

python3 src/library/crypto/internal/bigmod/gen_unrolled.py

Everything from the generated-section marker to the end of bigmod.run is
replaced. Run check reads single files, so the code stays in that file.
"""
from pathlib import Path
# Generate unrolled CIOS Montgomery multiplication for fixed limb counts.
def carry(a, b, s):
    return f"unsafe.shiftRight(unsafe.bitOr(unsafe.bitAnd({a}, {b}), unsafe.bitAnd(unsafe.bitOr({a}, {b}), unsafe.bitXor({s}, -1))), 63)"
def borrow(a, b, d):
    return f"unsafe.shiftRight(unsafe.bitOr(unsafe.bitAnd(unsafe.bitXor({a}, -1), {b}), unsafe.bitAnd(unsafe.bitXor(unsafe.bitXor({a}, {b}), -1), {d})), 63)"
def gen(L):
    o = []
    o.append(f"// montMul{L} is montMul unrolled for {L} limbs, keeping limbs in locals.")
    o.append(f"// Generated; constant-time (straight-line code).")
    o.append(f"fun montMul{L}(x []int, y []int, n []int, m0inv int) []int {{")
    for j in range(L): o.append(f"    x{j} := x[{j}]")
    for j in range(L): o.append(f"    n{j} := n[{j}]")
    for j in range(L + 2): o.append(f"    var t{j} = 0")
    for v in ["c", "lo", "hi", "s1", "s2", "c1", "c2", "yi", "q"]: o.append(f"    var {v} = 0")
    def step(dst, src, a, b):
        o.append(f"    lo = {a} * {b}")
        o.append(f"    hi = unsafe.mulHigh({a}, {b})")
        o.append(f"    s1 = {src} + lo")
        o.append(f"    c1 = {carry(src, 'lo', 's1')}")
        o.append(f"    s2 = s1 + c")
        o.append(f"    c2 = {carry('s1', 'c', 's2')}")
        o.append(f"    c = hi + c1 + c2")
        o.append(f"    {dst} = s2")
    for i in range(L):
        o.append(f"    yi = y[{i}]")
        o.append(f"    c = 0")
        for j in range(L): step(f"t{j}", f"t{j}", f"x{j}", "yi")
        o.append(f"    s1 = t{L} + c")
        o.append(f"    t{L+1} = {carry(f't{L}', 'c', 's1')}")
        o.append(f"    t{L} = s1")
        o.append(f"    q = t0 * m0inv")
        o.append(f"    lo = q * n0")
        o.append(f"    s1 = t0 + lo")
        o.append(f"    c = unsafe.mulHigh(q, n0) + {carry('t0', 'lo', 's1')}")
        for j in range(1, L): step(f"t{j-1}", f"t{j}", f"n{j}", "q")
        o.append(f"    s1 = t{L} + c")
        o.append(f"    t{L-1} = s1")
        o.append(f"    t{L} = t{L+1} + {carry(f't{L}', 'c', 's1')}")
    # conditional subtraction
    o.append("    var b = 0")
    o.append("    var d0 = 0")
    o.append("    var b1 = 0")
    for j in range(L): o.append(f"    var d{j}v = 0")
    for j in range(L):
        o.append(f"    d0 = t{j} - n{j}")
        o.append(f"    b1 = {borrow(f't{j}', f'n{j}', 'd0')}")
        o.append(f"    d{j}v = d0 - b")
        o.append(f"    b = unsafe.bitOr(b1, {borrow('d0', 'b', f'd{j}v')})")
    o.append(f"    mask := 0 - unsafe.bitOr(t{L}, unsafe.bitXor(b, 1))")
    o.append(f"    var out = alloc([]int, {L})")
    for j in range(L):
        o.append(f"    out = append(out, unsafe.bitXor(t{j}, unsafe.bitAnd(mask, unsafe.bitXor(t{j}, d{j}v))))")
    o.append("    return out")
    o.append("}")
    return "\n".join(o)
def gen_add(L):
    o = [f"// add{L} is add unrolled for {L} limbs. Generated; straight-line code.",
         f"fun add{L}(x []int, y []int, n []int) []int {{"]
    for j in range(L): o.append(f"    x{j} := x[{j}]")
    for j in range(L): o.append(f"    y{j} := y[{j}]")
    for j in range(L): o.append(f"    n{j} := n[{j}]")
    o += ["    var c = 0", "    var s0 = 0", "    var c1 = 0", "    var b = 0", "    var d0 = 0", "    var b1 = 0"]
    for j in range(L):
        o.append(f"    s0 = x{j} + y{j}")
        o.append(f"    c1 = {carry(f'x{j}', f'y{j}', 's0')}")
        o.append(f"    s{j}v := s0 + c")
        o.append(f"    c = unsafe.bitOr(c1, {carry('s0', 'c', f's{j}v')})")
    for j in range(L):
        o.append(f"    d0 = s{j}v - n{j}")
        o.append(f"    b1 = {borrow(f's{j}v', f'n{j}', 'd0')}")
        o.append(f"    d{j}v := d0 - b")
        o.append(f"    b = unsafe.bitOr(b1, {borrow('d0', 'b', f'd{j}v')})")
    o.append("    mask := 0 - unsafe.bitOr(c, unsafe.bitXor(b, 1))")
    o.append(f"    var out = alloc([]int, {L})")
    for j in range(L):
        o.append(f"    out = append(out, unsafe.bitXor(s{j}v, unsafe.bitAnd(mask, unsafe.bitXor(s{j}v, d{j}v))))")
    o += ["    return out", "}"]
    return "\n".join(o)


def gen_sub(L):
    o = [f"// sub{L} is sub unrolled for {L} limbs. Generated; straight-line code.",
         f"fun sub{L}(x []int, y []int, n []int) []int {{"]
    for j in range(L): o.append(f"    x{j} := x[{j}]")
    for j in range(L): o.append(f"    y{j} := y[{j}]")
    for j in range(L): o.append(f"    n{j} := n[{j}]")
    o += ["    var b = 0", "    var d0 = 0", "    var b1 = 0", "    var c = 0", "    var s0 = 0", "    var s1 = 0", "    var c1 = 0", "    var nj = 0"]
    for j in range(L):
        o.append(f"    d0 = x{j} - y{j}")
        o.append(f"    b1 = {borrow(f'x{j}', f'y{j}', 'd0')}")
        o.append(f"    d{j}v := d0 - b")
        o.append(f"    b = unsafe.bitOr(b1, {borrow('d0', 'b', f'd{j}v')})")
    o.append("    mask := 0 - b")
    o.append(f"    var out = alloc([]int, {L})")
    for j in range(L):
        o.append(f"    nj = unsafe.bitAnd(n{j}, mask)")
        o.append(f"    s0 = d{j}v + nj")
        o.append(f"    c1 = {carry(f'd{j}v', 'nj', 's0')}")
        o.append(f"    s1 = s0 + c")
        o.append(f"    out = append(out, s1)")
        o.append(f"    c = unsafe.bitOr(c1, {carry('s0', 'c', 's1')})")
    o += ["    return out", "}"]
    return "\n".join(o)


MARKER = "// --- Generated by the montMul unroller"
if __name__ == "__main__":
    path = Path(__file__).with_name("bigmod.run")
    text = path.read_text()
    head = text[:text.index(MARKER)] if MARKER in text else text.rstrip("\n") + "\n\n"
    section = MARKER + " (src/library/crypto/internal/bigmod/gen_unrolled.py). ---\n\n"
    section += "\n\n".join([gen(4), gen(6), gen_add(4), gen_add(6), gen_sub(4), gen_sub(6)]) + "\n"
    path.write_text(head + section)
