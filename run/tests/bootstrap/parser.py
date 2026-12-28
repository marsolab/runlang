from frontend import main


# Exercise grammar that the end-to-end compiler cannot yet lower.
GRAMMAR = {
    "empty": "",
    "decls": """package asm
pub interface Reader { read(p: []byte) !int }
type Reader2 interface { read(p []byte) }
Named interface { done() }
inline pub fun (r @Reader) wrap(arg ...int) ! {}
type Age int { implements(Reader, io.Reader) }
type F = fun(int, @pkg.T, x string) (int, byte)
type State = .if | .ready(pkg.Data)
Point struct { implements { io.Reader } x int = f(1), y [1_2]int }
""",
    "public_fields": """type Record struct { pub bool, pub count int }
fun split() struct { pub dir: string, pub file string } {}
""",
    "expressions": """fun f() {
    a := [1, 2, g(3)]
    b := [2]int{1, 2}
    c := v4i32{1, 2, 3, 4}
    d := .{ x: a[..2], y: a[1..] }
    q := if true :: try f() :: "context" else r.*
    closure := fun(x int) struct { v int } { return .{ v: x } }
    run(node: 2) work(alloc([]int, 16, allocator: mem.arena))
    switch x { 1, 2 :: a, _ :: b }
}
""",
    "asm": """fun f(x int) int {
    return asm(x -> rax; clobber: rcx, memory) int {
        #arm64 { mov x0, x1 }
        #x86_64 { mov rax, rbx }
        ret
    }
}
""",
    "characters": r"""fun x() { return ('é', '水', '😀', '\n', '\t', '\0') }""",
    "recovery": """package
def f(x) {}
fun f() { ; try x :: 42
    v := alloc(int, 1, bad)
    return x.
}
""",
}


if __name__ == "__main__":
    main("ast", GRAMMAR)
