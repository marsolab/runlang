"""Check interface conversions, runtime dispatch and ownership on installed Run."""

import argparse
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest

from ir import verify_graph
from ownership import PROBE


PREFIX = Path(__file__).resolve().parents[2] / "zig-out"
COMPILER = PREFIX / "bin/run"
NATIVE = False
ZIG = "zig"


class Interfaces(unittest.TestCase):
    actions = ("check", "ir", "build")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.main = self.root / "main.run"
        self.binary = self.root / "program"
        self.generated = self.root / "program.c"

    def source(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def invoke(self, *args):
        return subprocess.run(args, cwd=self.root, capture_output=True, timeout=120)

    def native_build(self, *flags):
        return subprocess.run(
            [COMPILER, "build", "--backend=native", "--runtime-prefix", PREFIX, "--no-color", *flags, self.main],
            cwd=self.root, capture_output=True, timeout=120, env=dict(os.environ, PATH=""),
        )

    def compile(self, text, *, reject=None):
        self.source("main.run", text)
        self.binary.unlink(missing_ok=True)
        self.generated.unlink(missing_ok=True)
        for action in self.actions:
            output = ["--emit-c", self.generated, "-o", self.binary] if action == "build" else []
            if action == "build" and NATIVE:
                proc = self.native_build("-o", self.binary)
                self.assertFalse(self.generated.exists())
            else:
                proc = self.invoke(COMPILER, action, "--runtime-prefix", PREFIX, "--no-color",
                                   *output, self.main)
            err = proc.stderr.decode(errors="replace")
            if reject is not None:
                with self.subTest(action=action):
                    self.assertFalse(self.generated.exists(), "invalid input published C")
                    self.assertFalse(self.binary.exists(), "invalid input published a binary")
                    self.assertEqual(proc.returncode, 1, err)
                    self.assertEqual(proc.stdout, b"")
                    self.assertIn("main.run:", err)
                    # A source excerpt can contain every name in the expected
                    # message, even for a completely unrelated diagnostic.
                    self.assertRegex(err.partition("\n")[0], reject, err)
            elif action == "build":
                self.assertEqual(proc.returncode, 0, err)
                self.assertGreater((self.binary if NATIVE else self.generated).stat().st_size, 0)
            else:
                with self.subTest(action=action):
                    self.assertEqual(proc.returncode, 0, err)
                    if action == "ir":
                        verify_graph(proc.stdout.decode())

    def expect(self, text, expected):
        self.compile(text)
        proc = self.invoke(self.binary)
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, expected, b""))

    def trap(self, text, reason):
        self.compile(text)
        proc = self.invoke(self.binary)
        self.assertEqual(proc.returncode, -signal.SIGABRT, (proc.stdout, proc.stderr))
        self.assertEqual(proc.stdout, b"")
        self.assertRegex(proc.stderr.decode(errors="replace"), reason)

    def test_nested_slice_in_interface_result(self):
        self.expect("""package main
use "fmt"
type Source interface { rows() ![][]string }
Holder struct { implements(Source)
    data [][]string }
fun (h Holder) rows() ![][]string { return h.data }
fun make() Source {
    var row = []string{"one", "two"}
    return Holder{data: [][]string{row}}
}
pub fun main() {
    var passed = 0
    for i in 0..128 {
        var source = make()
        switch source.rows() {
            .ok(rows) :: {
                if rows[0][0] == "one" and rows[0][1] == "two" {
                    passed = passed + 1
                }
            },
            .err(e) :: fmt.println(e),
        }
    }
    fmt.println(passed)
}
""", b"128\n")

    def test_dispatch_order_and_snapshot(self):
        # Neither declaration order nor lexical ordering identifies a method.
        self.expect("""package main
use "fmt"
type Op interface {
    upper(n int) int
    lower(n int) int
    name() string
}
Add struct { implements(Op)
    delta int }
Scale struct { implements { Op }
    factor int }

fun (s Scale) name() string { return "scale" }
fun (a Add) lower(n int) int { return n - a.delta }
fun (s Scale) lower(n int) int { return (n - 1) * s.factor }
fun (a Add) name() string { return "add" }
fun (a Add) upper(n int) int { return n + a.delta }
fun (s Scale) upper(n int) int { return n * s.factor }

fun selectOp(scale bool) Op {
    if scale { return Scale{factor: 3} }
    return Add{delta: 7}
}
fun show(op Op) { fmt.println(op.name(), op.lower(10), op.upper(10)) }
pub fun main() {
    a := Add{delta: 2}
    var current Op = a
    a.delta = 9
    show(current)
    show(a)
    current = selectOp(true)
    show(current)
    show(selectOp(false))
}
""", b"add 8 12\nadd 1 19\nscale 27 30\nadd 3 17\n")

    def test_type_prefixed_implements(self):
        for clause in ("implements(Value)", "implements { Value }"):
            with self.subTest(clause=clause):
                self.expect("""package main
use "fmt"
type Value interface { get() int }
type Box struct {
    CLAUSE
    n int
}
fun (b @Box) get() int { return b.n }
fun read(value Value) int { return value.get() }
pub fun main() { fmt.println(read(Box{n: 42})) }
""".replace("CLAUSE", clause), b"42\n")

    def test_reference_receivers_and_multiple_contracts(self):
        self.expect("""package main
use "fmt"
type Observe interface { current() int }
type Update interface {
    bump(by int)
    current() int
}
Counter struct {
    implements(Observe, Update)
    n int
}
type Pair struct { before int, counter Counter }
fun (c @Counter) current() int { return c.n }
fun (c &Counter) bump(by int) { c.n = c.n + by }
fun change(x Update) { x.bump(3) }
fun relay(x Update) Update { return x }
pub fun main() {
    pair := Pair{before: 99, counter: Counter{n: 7}}
    let view Observe = @pair.counter
    var write Update = &pair.counter
    copy := relay(write)
    change(copy)
    fmt.println(view.current(), write.current(), pair.counter.n)
    write.bump(5)
    fmt.println(pair.before, view.current(), copy.current())
}
""", b"10 10 10\n99 15 15\n")

    def test_explicit_conversions_and_narrowing(self):
        # The narrow contract reorders slots and drops one in the middle.
        self.expect("""package main
use "fmt"
type Full interface {
    first() int
    extra() string
    last() int
}
type Ends interface {
    last() int
    first() int
}
Span struct { implements(Full)
    start int }
fun (v Span) first() int { return v.start }
fun (v Span) last() int { return v.start + 8 }
fun (v Span) extra() string { return "full" }
fun narrow(f Full) Ends { return f }
fun recover(v any) Ends? { return v }
fun display(e Ends) { fmt.println(e.first(), e.last()) }
pub fun main() {
    full := Full(Span{start: 17})
    fmt.println(full.extra())
    display(full)
    display(narrow(full))
    display(Ends(full))
    switch recover(narrow(full)) {
        .some(e) :: display(e),
        .null :: fmt.println("lost interface view"),
    }
}
""", b"full\n17 25\n17 25\n17 25\n17 25\n")

    def test_receiver_and_arguments_evaluated_once(self):
        self.expect("""package main
use "fmt"
type Digits interface { join(head int, rest ...int) int }
Prefix struct { implements(Digits)
    start int }
fun (p Prefix) join(head int, rest ...int) int {
    n := p.start * 10 + head
    for digit in rest { n = n * 10 + digit }
    return n
}
var calls = 0
fun next() int {
    calls = calls + 1
    return calls
}
fun pick() Digits { return Prefix{start: next()} }
pub fun main() {
    n := pick().join(next(), next(), next())
    fmt.println(n, calls)
    d := pick()
    fmt.println(d.join(6), d.join(7, []int{8, 9}), calls)
}
""", b"1234 4\n56 5789 5\n")

    def test_package_visibility_and_identity(self):
        self.source("contract/api.run", """package contract
pub type Packet struct { pub n int }
pub type Reader interface { read(p Packet) Packet }
pub fun apply(r Reader, n int) int {
    return r.read(Packet{n: n}).n
}
""")
        self.source("model/item.run", """package model
use "contract"
pub Item struct {
    implements { contract.Reader }
    pub offset int
}
pub fun source(n int) contract.Reader { return Item{offset: n} }
""")
        # A private method implements a public interface but remains private
        # when called through a concrete receiver from another package.
        self.source("model/methods.run", """package model
use "contract"
fun (v @Item) read(p contract.Packet) contract.Packet {
    return contract.Packet{n: p.n + v.offset}
}
""")
        main = """package main
use "fmt"
use "contract"
use "model"
type Reader interface { read() int }
Item struct { implements(Reader)
    n int }
fun (v Item) read() int { return v.n }
"""
        self.expect(main + """pub fun main() {
    let local Reader = Item{n: 7}
    remote := model.source(40)
    converted := contract.Reader(model.Item{offset: 30})
    fmt.println(local.read(), contract.apply(remote, 2), contract.apply(converted, 3))
}
""", b"7 42 33\n")
        self.compile(main + """pub fun main() {
    item := model.Item{offset: 5}
    item.read(contract.Packet{n: 1})
}
""", reject=r"Item\.read.*private")

    def test_runtime_reader(self):
        self.expect("""package main
use "io"
use "fmt"
Stream struct { implements(io.Reader)
    cursor int }
fun (s &Stream) read(buf []byte) !int {
    if s.cursor == 2 { return errors.new("end of stream") }
    buf[0] = 65 + s.cursor
    s.cursor = s.cursor + 1
    return 1
}
fun pull(r io.Reader, buf []byte) !int { return try r.read(buf) }
pub fun main() {
    s := Stream{cursor: 0}
    let r io.Reader = &s
    buf := []byte{0}
    for i in 0..3 {
        switch pull(r, buf) {
            .ok(n) :: fmt.println(n, int(buf[0])),
            .err(e) :: fmt.println(e),
        }
    }
    fmt.println(s.cursor)
}
""", b"1 65\n1 66\nend of stream\n2\n")

    def test_installed_buffer(self):
        # One real stdlib type implements two runtime contracts in the SDK.
        self.expect("""package main
use "bytes"
use "fmt"
use "io"
fun roundTrip(w io.Writer, r io.Reader) !int {
    written := try w.write([]byte{65,66,67})
    buf := []byte{0,0}
    n := try r.read(buf)
    fmt.println(written, n, int(buf[0]), int(buf[1]))
    return try r.read(buf)
}
pub fun main() {
    var b bytes.Buffer
    switch roundTrip(&b, &b) {
        .ok(n) :: fmt.println(n, b.len()),
        .err(e) :: fmt.println(e),
    }
}
""", b"3 2 65 66\n1 0\n")

    def test_nullable_and_failable_dispatch(self):
        self.expect("""package main
use "fmt"
type Lookup interface {
    find(index int) string?
    require(index int) !string
}
Catalog struct { implements(Lookup)
    prefix string }
fun (c @Catalog) find(index int) string? {
    if index < 0 { return null }
    return fmt.sprintf("%s%d", c.prefix, index)
}
fun (c @Catalog) require(index int) !string {
    if index < 0 { return errors.new("missing " + c.prefix) }
    return c.prefix + "ok"
}
fun get(mode int) !Lookup? {
    if mode == 0 { return null }
    if mode == 1 { return errors.new("offline") }
    return Catalog{prefix: fmt.sprintf("id%d-", mode)}
}
fun describe(mode int) !void {
    maybe := try get(mode)
    switch maybe {
        .null :: fmt.println("absent"),
        .some(c) :: {
            for i in 0..2 {
                switch c.find(i - 1) {
                    .some(s) :: fmt.println(s),
                    .null :: fmt.println("not found"),
                }
            }
            fmt.println(try c.require(4))
            try c.require(-1)
        },
    }
}
pub fun main() {
    for mode in 0..3 {
        switch describe(mode) {
            .ok :: {},
            .err(e) :: fmt.println(e),
        }
    }
}
""", b"absent\noffline\nnot found\nid2-0\nid2-ok\nmissing id2-\n")

    def test_optional_interface_assertion(self):
        self.expect("""package main
use "fmt"
type Value interface { value() int }
type Label interface { label() string }
Number struct { implements(Value)
    n int }
Text struct { implements(Label)
    s string }
fun (x Number) value() int { return x.n }
fun (x Text) label() string { return x.s }
fun box(v Value) any { return v }
fun labelBox(v Label) any { return v }
fun probe(v any) Value? { return v }
fun show(v any) {
    switch probe(v) {
        .some(x) :: fmt.println(x.value()),
        .null :: fmt.println("null"),
    }
}
pub fun main() {
    stored := box(Number{n: 42})
    show(stored)
    show(Number{n: 17})
    show(labelBox(Text{s: "unrelated"}))
    show(13)
    show("not a number")
    show(null)
    show(stored)
}
""", b"42\n17\nnull\nnull\nnull\nnull\n42\n")

    def test_global_dependency_through_dispatch(self):
        source = """package main
use "fmt"
type Source interface { read() int }
Number struct { implements(Source)
    delta int }
let answer = useSource(Number{delta: 2})
fun useSource(s Source) int { return s.read() }
fun (n Number) read() int { return seed + n.delta }
let seed = 40
pub fun main() { fmt.println(answer) }
"""
        self.expect(source, b"42\n")
        self.compile(source.replace("let seed = 40", "let seed = answer"),
                     reject="initialization cycle")

    def test_value_box_with_mutating_receiver(self):
        self.expect("""package main
use "fmt"
type Counter interface { add(n int) int }
Sum struct { implements(Counter)
    n int }
fun (s &Sum) add(n int) int {
    s.n = s.n + n
    return s.n
}
pub fun main() {
    original := Sum{n: 4}
    var independent Counter = original
    var borrowed Counter = &original
    fmt.println(independent.add(3), independent.add(5), original.n)
    fmt.println(borrowed.add(6), original.n, independent.add(1))
}
""", b"7 12 4\n10 10 13\n")

    def test_global_dependencies_ignore_uncalled_methods(self):
        self.expect("""package main
use "fmt"
type Pair interface { first() int
    second() int }
Box struct { implements(Pair)
    n int }
let stored Pair = Box{n:42}
let answer = stored.first()
fun (x Box) first() int { return x.n }
fun (x Box) second() int { return answer + 1 }
pub fun main() { fmt.println(answer, stored.second()) }
""", b"42 43\n")

    def test_value_receiver_preserves_readonly_slice(self):
        # Copying a record does not give write access to its slice backing.
        self.trap("""package main
use "fmt"
type Update interface { touch() }
Box struct { implements(Update)
    xs []int }
fun (b Box) touch() { b.xs[0] = 8 }
fun write(x Update) { x.touch() }
pub fun main() {
    b := Box{xs: []int{2}}
    write(@b)
    fmt.println(b.xs[0])
}
""", "cannot mutate a read-only slice range")

    def test_stale_stack_reference(self):
        self.trap("""package main
use "fmt"
type Value interface { get() int }
Box struct { implements(Value)
    n int }
fun (b @Box) get() int { return b.n }
fun lend() Value {
    local := Box{n: 42}
    return @local
}
pub fun main() { fmt.println(lend().get()) }
""", "use-after-free|generation check failed")

    def test_stale_projection_after_argument_evaluation(self):
        # Even though the method ignores self, the receiver must be checked
        # after the argument invalidates its backing allocation.
        self.trap("""package main
use "fmt"
type Sink interface { accept(n int) int }
Item struct { implements(Sink)
    id int }
type Row struct { prefix int, item Item }
type Table struct { rows []Row }
fun (item &Item) accept(n int) int { return n }
fun grow(t &Table) int {
    t.rows = append(t.rows, Row{prefix: 3, item: Item{id: 4}})
    return 42
}
pub fun main() {
    t := Table{rows: alloc([]Row, 1)}
    t.rows = append(t.rows, Row{prefix: 1, item: Item{id: 2}})
    let sink Sink = &t.rows[0].item
    fmt.println(sink.accept(grow(&t)))
}
""", "use-after-free|generation check failed")

    def test_named_types_with_interfaces(self):
        self.expect("""package main
use "fmt"
type Value interface { fun value() int }
type Meter int { implements(Value) }
type Second int { implements(Value) }
type Label interface { text() string }
type Message string { implements(Label) }
fun (m Meter) value() int { return int(m) }
fun (s Second) value() int { return int(s) + 1 }
fun (m @Message) text() string { return string(m) }
fun probe(x any) Meter? { return x }
fun show(x Value) {
    switch probe(x) {
        .some(n) :: fmt.println("meter", int(n), x.value()),
        .null :: fmt.println("other", x.value()),
    }
}
pub fun main() {
    show(Meter(42))
    show(Second(42))
    var name Label = Message("m" + "sg")
    fmt.println(name.text())
}
""", b"meter 42 42\nother 43\nmsg\n")

    def test_stdlib_comparison(self):
        self.expect("""package main
use "fmt"
use "cmp"
Number struct { implements(cmp.Ordered)
    n int }
fun asNumber(v any) Number? { return v }
fun (x Number) compare(other any) cmp.Ordering {
    switch asNumber(other) {
        .some(y) :: { return cmp.compare(x.n, y.n) },
        .null :: { return .greater },
    }
}
fun show(value cmp.Ordering) {
    switch value {
        .less :: fmt.println("less"),
        .equal :: fmt.println("equal"),
        .greater :: fmt.println("greater"),
    }
}
pub fun main() {
    show(cmp.compare(Number{n: 42}, Number{n: 41}))
    show(cmp.compare(Number{n: 3}, Number{n: 3}))
    show(cmp.compare(Number{n: 5}, Number{n: 6}))
    show(cmp.compare("a", "bc"))
    show(cmp.compare(7, 8))
}
""", b"greater\nequal\nless\nless\nless\n")

    def test_global_dependencies_through_any(self):
        source = """package main
use "fmt"
type Source interface { read() int }
Box struct { implements(Source)
    n int }
let answer = call(Box{n: 2})
fun probe(v any) Source? { return v }
fun call(v any) int {
    switch probe(v) {
        .some(s) :: { return s.read() },
        .null :: { return -1 },
    }
}
fun (x Box) read() int { return seed + x.n }
let seed = 40
pub fun main() { fmt.println(answer) }
"""
        self.expect(source, b"42\n")
        self.compile(source.replace("let seed = 40", "let seed = answer"),
                     reject="initialization cycle")

    def test_narrowed_value_through_any(self):
        self.expect("""package main
use "fmt"
type Full interface { value() int
    name() string }
type Value interface { value() int }
Box struct { implements(Full)
    n int }
fun (x Box) value() int { return x.n }
fun (x Box) name() string { return "box" }
fun probe(v any) Value? { return v }
pub fun main() {
    var full Full = Box{n:42}
    var reduced Value = full
    switch probe(reduced) {
        .some(item) :: fmt.println(item.value()),
        .null :: fmt.println("missing"),
    }
}
""", b"42\n")

    def test_copied_value_box_survives_reassignment(self):
        self.expect("""package main
use "fmt"
type Counter interface { next() int }
Box struct { implements(Counter)
    x int }
fun (b &Box) next() int {
    b.x = b.x + 1
    return b.x
}
pub fun main() {
    var value Counter = Box{x: 40}
    copy := value
    value = Box{x: 1}
    fmt.println(copy.next(), copy.next(), value.next())
    var original Box = Box{x: 10}
    var ref Counter = &original
    alias := ref
    ref = Box{x: 20}
    fmt.println(alias.next(), original.x, ref.next())
}
""", b"41 42 2\n11 11 21\n")

    def test_value_conversion_keeps_local_backing(self):
        self.expect("""package main
use "fmt"
type Head interface { head() int }
List struct { implements(Head)
    items []int }
fun (x List) head() int { return x.items[0] }
fun read(x Head) int { return x.head() }
fun mainList() Head {
    data := []int{42}
    result := List{items: data}
    if true { fmt.println(read(result)) }
    fmt.println(data[0])
    return result
}
pub fun main() { fmt.println(mainList().head()) }
""", b"42\n42\n42\n")

    def test_duplicate_contracts(self):
        self.compile("""package main
type Task interface { exec() }
Job struct { implements(Task, Task) }
fun (job Job) exec() {}
pub fun main() {}
""", reject="duplicate implementation of Task")
        self.compile("""package main
type Request interface { work(n int, n int) int }
pub fun main() {}
""", reject="duplicate interface parameter n")

    def test_zero_value(self):
        self.trap("""package main
use "fmt"
type Value interface { get() int }
pub fun main() {
    var value Value
    fmt.println(value.get())
}
""", "run: method call on empty interface")

    def test_boxed_receiver_cannot_cross_tasks(self):
        # Exercise the dynamic guard through a field and a scalar control.
        prelude = """package main
use "fmt"
type Value interface { get() int }
Box struct { implements(Value)
    n int }
fun (b @Box) get() int { return b.n }
type Message struct { payload any }
fun receive(m Message) {}
pub fun main() {
    queue := alloc(chan[Message], 1)
"""
        self.expect(prelude + """    queue <- Message{payload: "safe"}
    item := <-queue
    fmt.println(item.payload)
}
""", b"safe\n")
        for transfer in ("run receive(msg)", "queue <- msg"):
            with self.subTest(transfer=transfer):
                self.trap(prelude + """    local := Box{n: 42}
    let reader Value = @local
    msg := Message{payload: reader}
    """ + transfer + "\n}\n", "run: cannot send a boxed receiver across tasks")

    def test_dynamic_assertion_preserves_readonly(self):
        self.expect("""package main
use "fmt"
type Value interface { get() int }
type Update interface { set(n int) }
Box struct { implements(Value, Update)
    n int }
fun (b @Box) get() int { return b.n }
fun (b &Box) set(n int) { b.n = n }
fun asValue(x any) Value? { return x }
fun asUpdate(x any) Update? { return x }
pub fun main() {
    b := Box{n: 42}
    let readonly Value = @b
    fmt.println(asUpdate(readonly) == null)
    switch asUpdate(&b) {
        .some(writer) :: { writer.set(9) },
        .null :: fmt.println("missing writer"),
    }
    switch asValue(readonly) {
        .some(reader) :: fmt.println(reader.get(), b.n),
        .null :: fmt.println("missing reader"),
    }
}
""", b"true\n9 9\n")

    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"),
                         "requires native runtime archives and the Unix allocation probe")
    def test_escaping_managed_payloads(self):
        # The value returned from the collection must outlive all temporary
        # containers. Each pass through main also exercises early exit cleanup.
        self.expect("""package main
use "fmt"
type Source interface {
    title() string
    items() []string
    checked(ok bool) !string
}
Record struct { implements(Source)
    labels []string }
fun (r @Record) title() string { return r.labels[0] }
fun (r @Record) items() []string { return r.labels }
fun (r @Record) checked(ok bool) !string {
    if not ok { return errors.new("invalid " + r.labels[0]) }
    return r.labels[0] + "!"
}
type Row struct { source Source }
fun create(n int) Source {
    labels := append(alloc([]string, 1), fmt.sprintf("row%d", n))
    return Record{labels: labels}
}
fun extract(n int) Source {
    rows := alloc([]Row, 1)
    rows = append(rows, Row{source: create(n + 1)})
    rows = append(rows, Row{source: create(n + 2)})
    rows[0].source = create(n)
    return rows[0].source
}
fun packed(n int) any {
    values := alloc([]any, 1)
    values = append(values, extract(n))
    return values[0]
}
fun unpack(value any) Source? { return value }
fun exercise(n int) !string {
    payload := packed(n)
    switch unpack(payload) {
        .null :: { return errors.new("missing source") },
        .some(original) :: {
            copy := original
            if copy.title() != fmt.sprintf("row%d", n) { return errors.new("bad title") }
            if original.items()[0] != copy.title() { return errors.new("bad slice") }
            return try copy.checked(n != 0)
        },
    }
}
pub fun main() {
    var passed = 0
    for n in 0..64 {
        switch exercise(n) {
            .ok(v) :: {
                if v == fmt.sprintf("row%d!", n) { passed = passed + 1 }
            },
            .err(e) :: {
                if n == 0 and e == "invalid row0" { passed = passed + 1 }
            },
        }
    }
    fmt.println(passed)
}
""", b"64\n")
        # Reuse the bounded allocation oracle. It invokes generated main 20
        # times, checks bytes and objects after each call, and samples malloc.
        probe = self.root / "probe.c"
        probe.write_text(PROBE)
        cc = [ZIG, "cc", "-D_GNU_SOURCE", "-I", PREFIX / "include/run",
              "-Werror=incompatible-function-pointer-types", "-fsanitize=undefined"]
        if NATIVE:
            proc = self.native_build("-c", "-o", self.generated.with_suffix(".o"))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertFalse(self.generated.exists())
        for src in ((probe,) if NATIVE else (probe, self.generated)):
            proc = self.invoke(*cc, "-c", src, "-o", src.with_suffix(".o"))
            self.assertEqual(proc.returncode, 0, proc.stderr)
        # Put both objects before the archives so the probe supplies main.
        exe = self.root / "probe"
        linked = self.invoke(*cc, probe.with_suffix(".o"), self.generated.with_suffix(".o"),
                             PREFIX / "lib/librunrt.a", PREFIX / "lib/librunxev.a",
                             "-lpthread", "-o", exe)
        self.assertEqual(linked.returncode, 0, linked.stderr)
        proc = self.invoke(exe)
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, b"64\n" * 20, b""))

    def test_implementation_diagnostics(self):
        for name, declaration, reason in (
            ("absent", "", "missing method read"),
            ("argument", "fun (b Box) read(n string) int { return 0 }", "wrong signature"),
            ("result", "fun (b Box) read(n int) bool { return true }", "wrong signature"),
            ("variadic", "fun (b Box) read(n ...int) int { return 0 }", "wrong signature"),
        ):
            with self.subTest(case=name):
                self.compile("""package main
type Reader interface { read(n int) int }
Box struct { implements(Reader) }
""" + declaration + "\npub fun main() {}\n", reject=reason)

    def test_sdk_contract_diagnostics(self):
        for declaration, reason in (
            ("", "missing method read"),
            ("fun (s Stream) read(buf []byte) int { return 0 }", "wrong signature"),
            ("fun (s Stream) read(buf []int) !int { return 0 }", "wrong signature"),
        ):
            with self.subTest(method=declaration):
                self.compile("""package main
use "io"
Stream struct { implements(io.Reader) }
""" + declaration + "\npub fun main() {}\n", reject=reason)

    def test_call_diagnostics(self):
        for call, reason in (
            ("v.count()", "has no field 'count'|no method 'count'"),
            ("v.read()", "expects 1 argument"),
            ('v.read("bad")', "argument 1 type mismatch"),
        ):
            with self.subTest(call=call):
                self.compile("""package main
type Reader interface { read(n int) int }
fun invoke(v Reader) { """ + call + " }\npub fun main() {}\n", reject=reason)

    def test_forbidden_conversions(self):
        prelude = """package main
type Reader interface { read(n int) int }
type Other interface { read(n string) int }
type Larger interface {
    read(n int) int
    write(n int)
}
Box struct { n int }
fun (b Box) read(n int) int { return b.n }
"""
        for expr, reason in (
            ("fun bad(b Box) Reader { return b }", "Reader.*Box|Box.*Reader"),
            ("fun bad(b Box) Reader { return Reader(b) }", "Reader.*Box|Box.*Reader"),
            ("fun bad(x Reader) Other { return x }", "Other.*Reader|Reader.*Other"),
            ("fun bad(x Reader) Larger { return x }", "Larger.*Reader|Reader.*Larger"),
            ("fun bad() Reader { return null }", "Reader.*null|null.*Reader"),
        ):
            with self.subTest(expr=expr):
                self.compile(prelude + expr + "\npub fun main() {}\n", reject=reason)

    def test_readonly_cannot_enable_mutation(self):
        for expr in ("c", "Update(c)"):
            with self.subTest(expr=expr):
                self.compile("""package main
type Update interface { bump() }
Counter struct { implements(Update)
    n int }
fun (c &Counter) bump() { c.n = c.n + 1 }
fun bad(c @Counter) Update { return """ + expr + """ }
pub fun main() {}
""", reject=r"read-only|@Counter.*Update|Update.*@Counter")

    def test_interface_cannot_cross_tasks(self):
        for stmt, reason in (
            ("run receive(env)", "spawning with a value without a safe cross-task copy"),
            ("ch := alloc(chan[Envelope], 1)\n    ch <- env",
             "sending a value without a safe cross-task copy"),
        ):
            with self.subTest(stmt=stmt):
                self.compile("""package main
type Source interface { get() int }
type Envelope struct { item Source }
fun receive(v Envelope) {}
pub fun main() {
    var env Envelope
    """ + stmt + "\n}\n", reject=reason)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=COMPILER)
    parser.add_argument("--runtime-prefix", type=Path, default=PREFIX)
    parser.add_argument("--native", action="store_true", help="compile test programs directly with an empty PATH")
    parser.add_argument("--zig", default=ZIG, help="compile the independent allocation probe only")
    args, extra = parser.parse_known_args()
    NATIVE = args.native
    ZIG = args.zig
    COMPILER = args.compiler.resolve()
    PREFIX = args.runtime_prefix.resolve()
    unittest.main(argv=[sys.argv[0], *extra])
