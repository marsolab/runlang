#!/usr/bin/env python3
"""Exercise native task entries and compare typed channel programs to the C backend.

Supply --wasi-prefix SDK to run the callback and blocking-operation checks
with Node and the SDK built by zig build comparison-runtime -Dtarget=wasm32-wasi -p SDK.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CASES = ROOT / "tests/e2e/cases"
sys.path.insert(0, str(ROOT / "tests/bootstrap"))
from backend import expected_output, observation
from interfaces import Interfaces


class Harness:
    def __init__(self, opts, work):
        self.work = work
        self.prefix = opts.prefix.resolve()
        self.run = self.prefix / "bin/run"
        self.tools = self.prefix / "bin/run-tools"
        self.flags = ["--no-dce"] if opts.no_dce else []
        self.native_env = dict(os.environ, PATH="", RUN_RUNTIME_PREFIX=str(self.prefix))
        self.native_env.pop("RUN_TRACE", None)
        self.tools_env = dict(self.native_env, PATH=str(opts.zig.resolve().parent)
                              + os.pathsep + os.environ.get("PATH", ""))

    def invoke(self, *cmd, tools=False, check=True, env=None):
        base = self.tools_env if tools else self.native_env
        p = subprocess.run(cmd, cwd=self.work, env={**base, **(env or {})},
                           capture_output=True, timeout=120 if tools else 30)
        if check and (p.returncode or p.stderr):
            raise AssertionError((cmd, observation(p)))
        return p

    def compile(self, src, dest, native, errors=(), *, sdk=None, obj=False):
        backend = ["--backend=native"] if native else []
        target = ["--target", "wasm32-wasi"] if sdk else []
        dest.unlink(missing_ok=True)
        retained = self.work / "rejected.c"
        flags = ["-c"] if obj else []
        if errors and not native:
            flags += ["--emit-c", retained]
        result = self.invoke(self.run, "build", *backend, *target, "--runtime-prefix",
                             sdk or self.prefix, *flags, *self.flags, "-o", dest, src,
                             tools=not native, check=not errors)
        if errors:
            messages = [x for x in result.stderr.splitlines() if src.name.encode() + b":" in x]
            if (result.returncode != 1 or result.stdout or dest.exists() or retained.exists()
                    or any(not any(reason in line for line in messages) for reason in errors)):
                raise AssertionError((src, native, errors, observation(result)))
        elif not dest.is_file() or dest.stat().st_size == 0:
            raise AssertionError(f"missing output for {src}")

    def compare(self, src, expected=None, errors=(), c_export=()):
        results = []
        for native in (False, True):
            exe = self.work / (src.stem + ("-native" if native else "-C"))
            if c_export and not native:
                # The C backend rejects this feature with its own diagnostic.
                self.compile(src, exe, native, c_export)
                continue
            self.compile(src, exe, native, errors)
            if errors:
                continue
            p = self.invoke(exe, check=False)
            results.append(observation(p))
            if expected is not None and results[-1] != expected:
                raise AssertionError((src, native, expected, results[-1]))
            if native and p.returncode == 0:
                # Both single-P rendezvous and concurrent handoff must complete.
                for count in ("1", "4"):
                    again = self.invoke(exe, env={"RUN_MAXPROCS": count})
                    if observation(again) != results[-1]:
                        raise AssertionError((src, count, observation(again)))
        if not errors and len(results) == 2 and results[0] != results[1]:
            raise AssertionError((src, results))
        return None if errors else p

    def fixture(self, src):
        lines = [x.strip() for x in src.read_bytes().splitlines()]
        errors = [line.partition(b":")[2].strip() for line in lines
                  if line.startswith(b"// compile-error:")]
        c_export = [line.partition(b":")[2].strip() for line in lines
                    if line.startswith(b"// c-export-error:")]
        self.compare(src, expected_output(src, lines), errors, c_export)
        print(f"matched {src.name}", flush=True)

    def source(self, name, text):
        src = self.work / (name + ".run")
        src.write_text(text, encoding="utf-8")
        return src


def transfer_boundaries(h):
    # Reuse the actual interface fixtures. Their unchanged assertions inspect
    # the observations from both executables, including SIGABRT and stderr.
    class Boundaries(Interfaces):
        def compile(self, text, *, reject=None):
            self.source("main.run", text)
            self.executed = h.compare(self.main, errors=[reject.encode()] if reject else [])

        def invoke(self, *argv):
            self.assertEqual(argv, (self.binary,))
            return self.executed

    suite = unittest.TestSuite(Boundaries(case) for case in (
        "test_boxed_receiver_cannot_cross_tasks", "test_interface_cannot_cross_tasks"))
    if not unittest.TextTestRunner().run(suite).wasSuccessful():
        raise AssertionError("interface transfer checks failed")

    for ty, decl in (
        ("&int", ""), ("@int", ""), ("[]int", ""), ("map[string]int", ""),
        ("Envelope", "type Leaf struct { ref @int }\ntype Envelope struct { item Leaf? }"),
        ("Job", "type Fn = fun() int\ntype Job struct { callback Fn }"),
        ("Nested", "type Inner = .empty | .bad([]int)\ntype Nested struct { item Inner }"),
        ("Nested", "type Leaf struct { data &int }\ntype Nested struct { item [2]Leaf }"),
        ("Nested", "type Leaf struct { data &int }\ntype Nested struct { item !Leaf }"),
    ):
        init = "x := alloc(map[string]int)" if ty == "map[string]int" else f"var x {ty}"
        prelude = f"""package main
{decl}
fun work(item {ty}) {{}}
pub fun main() {{
    {init}
"""
        src = h.source("unsafe", prelude + "    run work(x)\n}\n")
        h.compare(src, errors=[b"spawning with a value without a safe cross-task copy"])
        channel = f"    ch := alloc(chan[{ty}], 1)\n"
        send = b"sending a value without a safe cross-task copy"
        if ty in ("&int", "@int"):
            # References fail at the channel type itself. With a send as well,
            # the native checker reports a second violation at the send.
            invalid = f"invalid channel element {ty}".encode()
            h.compare(h.source("invalid", prelude + channel + "}\n"), errors=[invalid])
            src = h.source("unsafe", prelude + channel + "    ch <- x\n}\n")
            h.compile(src, h.work / "unsafe-C", False, [invalid])
            h.compile(src, h.work / "unsafe-native", True, [invalid, send])
        else:
            h.compare(h.source("unsafe", prelude + channel + "    ch <- x\n}\n"), errors=[send])

    for ref in ("@", "&"):
        for action in ("out <- message", "run consume(message)"):
            src = h.source("erased_ref", f"""package main
type Envelope struct {{ payload any }}
fun consume(item Envelope) {{}}
pub fun main() {{
    var number = 42
    out := alloc(chan[Envelope], 1)
    message := Envelope{{payload: {ref}number}}
    {action}
}}
""")
            h.compare(src, errors=[f"cannot box {ref}int".encode()])

    boxed_trap = (-signal.SIGABRT, b"", b"run: cannot send a boxed receiver across tasks\n")
    for operation in ("queue <- item", "run consume(item)"):
        nested = """package main
type Value interface { get() int }
Box struct { implements(Value)
    n int }
fun (b Box) get() int { return b.n }
type Body = .absent | .data(any)
type Packet struct { body Body? }
fun consume(p Packet) {}
pub fun main() {
    queue := alloc(chan[Packet], 1)
    %s
    item := Packet{body: .data(view)}
    """ + operation + "\n}\n"
        for init, expected in (("let view Value = Box{n: 42}", boxed_trap),
                               ("var view Value", boxed_trap), ("var view any", (0, b"", b""))):
            src = h.source("nested", nested % init)
            h.compare(src, expected)

    for action, reason in (("close(c)", b"close of closed channel"), ("c <- 3", b"send on closed channel")):
        src = h.source("closed", """package main
pub fun main() {
    c := alloc(chan[int], 1)
    close(c)
    """ + action + "\n}\n")
        h.compare(src, (-signal.SIGABRT, b"", b"run: " + reason + b"\n"))
    print("direct, nested, erased and closed-channel boundaries passed", flush=True)


def receiver_mode(h):
    # Exercise the runtime guard independently of source-level rejection.
    # The integer tag alone is safe, but must never hide a reference mode.
    ir, obj, exe = (h.work / name for name in ("mode.ir", "mode.o", "mode"))
    for mode in (0, 1, 2):
        ir.write_text(f"""run-native 1
fn main 1 0 1 6
imm 0 0
imm 1 1
imm 2 2
imm 3 {mode}
imm 4 5
call run_native_object_new 1 5 4
call run_native_object_init 0 5 0 0 1
call run_native_object_init 0 5 2 0 3
call run_native_task_check_any 0 5
call run_native_object_drop 0 5
ret 1 0
end
""")
        h.invoke(h.tools, "run", "native-object", "native", ir, obj)
        h.invoke(h.run, "link", "--runtime-prefix", h.prefix, "-o", exe, obj)
        result = observation(h.invoke(exe, check=False))
        trap = (-signal.SIGABRT, b"", b"run: cannot send a boxed receiver across tasks\n")
        if result != (trap if mode else (0, b"", b"")):
            raise AssertionError((mode, result))


def scheduling(h):
    # A scheduler trace catches an accidental inline task execution even for
    # programs whose channel capacity is large enough to hide it.
    exe = h.work / "spawn_closure-native"
    p = h.invoke(exe, check=False, env={"RUN_TRACE": "1", "RUN_MAXPROCS": "1"})
    if p.returncode or p.stdout != b"1\n7\n20\n42\n":
        raise AssertionError(observation(p))
    events = [json.loads(line) for line in p.stderr.splitlines()]
    pinned = [e for e in events if e["event"] == "spawn_on_node"]
    switched = {e["g_id"] for e in events if e["event"] == "context_switch"}
    if (len(pinned) != 1 or pinned[0]["node_id"] != 0 or pinned[0]["g_id"] not in switched
            or len(switched) < 5):
        raise AssertionError(events)


def drain(h, sdk=None, runner=()):
    # Run's program entry exits when main returns. A small word-IR host lets
    # the real scheduler drain before reading the runtime's allocation counters.
    ir = HERE / "drain.ir"
    target = "native"
    flags = []
    if sdk:
        target = "wasm32-wasi"
        flags = ["--target", target]
        # WASI invokes _start after installing imports. Run the constructors
        # inside that entry before the scheduler touches inherited stdio.
        code = ir.read_text().replace("fn main 1 0 1", "fn _start 1 0 0")
        code = code.replace("ret 1 0", "ret 0").replace("imm 0 0", "call __wasm_call_ctors 0\nimm 0 0")
        ir = h.work / "drain-wasi.ir"
        ir.write_text(code)
    host, obj, exe = (h.work / name for name in ("host.o", "worker.o", "drain"))
    h.invoke(h.tools, "run", "native-object", target, ir, host)
    h.compile(HERE / "drain.run", obj, True, sdk=sdk, obj=True)
    h.invoke(h.run, "link", *flags, "--runtime-prefix", sdk or h.prefix, "-o", exe, host, obj)
    # The allocator counters are process-wide and intentionally non-atomic.
    p = h.invoke(*runner, exe, env={"RUN_MAXPROCS": "1"})
    reply, stats = p.stdout.splitlines()
    allocated, freed, size, released = map(int, stats.split())
    if (reply != b"delivered 42" or allocated < 33 or size <= 0
            or (allocated, size) != (freed, released)):
        raise AssertionError((target, observation(p)))
    print(f"{target}: balanced {allocated} allocations, {size} bytes after 33 tasks", flush=True)


def wasi(h, sdk):
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node is required with --wasi-prefix")
    runner = [node, "--no-warnings", ROOT / "tests/linker/wasi_command.cjs"]
    drain(h, sdk, runner)
    for action, blocked in (
        ("c <- 42\n    fmt.println(<-c)", False),
        ("fmt.println(<-c)", True),
        ("c <- 1\n    c <- 2", True),
    ):
        src = h.source("wasi", 'package main\nuse "fmt"\npub fun main() {\n'
                       '    c := alloc(chan[int], 1)\n    ' + action + '\n}\n')
        exe = h.work / "program.wasm"
        h.compile(src, exe, True, sdk=sdk)
        p = h.invoke(*runner, exe, check=False)
        if blocked:
            if (p.returncode == 0 or p.stdout or not p.stderr.startswith(
                    b"run: blocking channel operations are unsupported on WASI\n")):
                raise AssertionError(observation(p))
        elif observation(p) != (0, b"42\n", b""):
            raise AssertionError(observation(p))
    print("WASI buffered transfer and blocking diagnostics passed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, required=True)
    parser.add_argument("--zig", type=Path, default=shutil.which("zig"), required=not shutil.which("zig"))
    parser.add_argument("--wasi-prefix", type=Path)
    parser.add_argument("--no-dce", action="store_true")
    opts = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        h = Harness(opts, Path(tmp))
        for source in sorted(set(CASES.glob("chan_*.run")) | set(CASES.glob("*spawn*.run"))):
            h.fixture(source)
        h.fixture(HERE / "packets.run")
        h.fixture(HERE / "managed.run")
        scheduling(h)
        receiver_mode(h)
        drain(h)
        transfer_boundaries(h)
        if opts.wasi_prefix:
            wasi(h, opts.wasi_prefix.resolve())


if __name__ == "__main__":
    main()
