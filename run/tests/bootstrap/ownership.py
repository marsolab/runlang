"""Measure allocations made by generated code after returning from Run main."""

import os
from pathlib import Path
import signal
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
PROBE = r'''
#include "run_alloc.h"
#include <stdint.h>
#include <stdio.h>
#ifdef __APPLE__
#include <malloc/malloc.h>
#elif defined(__linux__)
#include <malloc.h>
#endif

void run_main__main(void);

/* Finish the generated task entry, including its result cleanup, before
 * sampling the allocation counters. The e2e fixture uses the real scheduler. */
void run_probe_spawn(void (*task)(void *), void *arg) { task(arg); }

static size_t live_bytes(void) {
#ifdef __APPLE__
    malloc_statistics_t stats;
    malloc_zone_statistics(malloc_default_zone(), &stats);
    return stats.size_in_use;
#elif defined(__GLIBC__) && defined(__GLIBC_PREREQ)
#if __GLIBC_PREREQ(2, 33)
    struct mallinfo2 stats = mallinfo2();
    return stats.uordblks + stats.hblkhd;
#endif
#endif
    return 0;
}

int main(void) {
    size_t warm = 0;
    for (int i = 0; i < 20; ++i) {
        int64_t count = run_alloc_get_count() - run_alloc_get_free_count();
        int64_t bytes = run_alloc_get_bytes_allocated() - run_alloc_get_bytes_freed();
        run_main__main();
        if (run_alloc_get_count() - run_alloc_get_free_count() != count ||
            run_alloc_get_bytes_allocated() - run_alloc_get_bytes_freed() != bytes) {
            fprintf(stderr, "Run allocations escaped main on iteration %d\n", i);
            return 1;
        }
        if (i == 3) warm = live_bytes();
    }
    size_t final = live_bytes();
    if (warm && final > warm + 65536) {
        fprintf(stderr, "live heap grew from %zu to %zu bytes after warmup\n", warm, final);
        return 1;
    }
    return 0;
}
'''

PROGRAM = '''
package main
use "fmt"

fun collect(seed int) int {
    var names = alloc([]string, 8)
    var table = alloc(map[string]string)
    for i in 0..8 {
        name := fmt.sprintf("entry%d", seed + i)
        names = append(names, name)
        table[name] = name + " value"
    }
    table[names[0]] = names[1] + " replaced"
    delete(table, names[3])
    return len(table[names[0]])
}

pub fun main() {
    run fun() []int { return alloc([]int, 128) }
    total := 0
    for i in 0..96 { total = total + collect(i) }
    if total == 0 { fmt.println("unexpected empty collection") }
}
'''


# Exercise graph-shaped map values, captured and replaced aggregate fields,
# command handles and repeated initialization through the embedding entry.
EDGES = '''
package main
use "fmt"
use "os/exec"

type Link struct { links map[int]Link }
type Names struct { labels []string }
var visits int
let names = Names{labels: append(alloc([]string, 1), fmt.sprintf("value%d", 7))}

fun nested() [][]string {
    xs := alloc([]string, 1)
    xs = append(xs, fmt.sprint("item", 2))
    rows := alloc([][]string, 1)
    rows = append(rows, xs)
    return rows
}

pub fun main() {
    table := alloc(map[int]Link)
    table[1] = Link{links: table}
    visits = visits + 1
    rows := nested()
    cmd := exec.command("zig")
    if visits != 1 or names.labels[0] != "value7" or len(rows[0]) != 1 or len(table[1].links) != 1 {
        fmt.eprintln("invalid aggregate, collection, or global lifetime")
    }
}
'''

STALE_STACK = '''
package main
use "fmt"
fun lend() @int {
    value := 7
    return @value
}
pub fun main() { fmt.println(lend().*) }
'''

NESTED_READONLY = '''
package main
type Bag struct { rows [][]int }
fun (bag @Bag) view() [][]int { return bag.rows[..] }
pub fun main() {
    xs := append(alloc([]int), 2)
    rows := append(alloc([][]int), xs)
    bag := Bag{rows: rows}
    view := bag.view()
    view[0][0] = 9
}
'''

NESTED_RESULT = '''
package main
use "fmt"
type Source interface { rows() [][]string }
Bag struct { implements(Source)
    rows [][]string }
fun (b Bag) rows() [][]string { return b.rows }
fun produce(n int) ![]Source {
    var inner = []string{"a", "b"}
    var rows = [][]string{inner}
    if n % 2 == 0 { return errors.new("failed") }
    return []Source{Bag{rows: rows}}
}
fun forward(n int) ![]Source { return try produce(n) }
pub fun main() {
    var ok = 0
    var errors = 0
    for n in 0..64 {
        switch forward(n) {
            .ok(v) :: { if v[0].rows()[0][0] == "a" { ok = ok + 1 } },
            .err(e) :: { if e == "failed" { errors = errors + 1 } },
        }
    }
    fmt.println(ok, errors)
}
'''


def verify(compiler, prefix, directory):
    if sys.platform != "darwin" and not sys.platform.startswith("linux"):
        return
    global_lifetime(compiler, prefix, directory)
    probe = directory / "allocation_probe.c"
    source = directory / "allocation_loop.run"
    generated = directory / "allocation_loop.c"
    binary = directory / "allocation_probe"
    probe.write_text(PROBE)
    source.write_text(PROGRAM)
    runtime = prefix / "lib/librunrt.a"
    bridge = prefix / "lib/librunxev.a"
    edges = directory / "ownership_edges.run"
    edges.write_text(EDGES)
    nested_result = directory / "nested_result.run"
    nested_result.write_text(NESTED_RESULT)
    # Supplying objects before archives keeps the probe's main on Linux.
    cc = ["zig", "cc", "-D_GNU_SOURCE", "-I", prefix / "include/run", "-c"]
    probe_obj = directory / "allocation_probe.o"
    generated_obj = directory / "allocation_loop.o"
    subprocess.run([*cc, probe, "-o", probe_obj], check=True, timeout=120)
    for fixture in (source, edges, nested_result, ROOT / "tests/e2e/cases/aggregate_ownership.run"):
        subprocess.run([compiler, "build", "--runtime-prefix", prefix, "--emit-c", generated,
                        "-o", binary, fixture], check=True, timeout=120)
        task_entry = ["-Drun_spawn=run_probe_spawn"] if fixture == source else []
        subprocess.run([*cc, *task_entry, generated, "-o", generated_obj], check=True, timeout=120)
        subprocess.run(["zig", "cc", probe_obj, generated_obj, runtime, bridge, "-lpthread", "-o", binary],
                       check=True, timeout=120)
        run = subprocess.run([binary], check=True, capture_output=True, timeout=60)
        if run.stderr:
            raise AssertionError(run.stderr.decode(errors="replace"))

    for name, program, message in [
        ("stale_stack", STALE_STACK, b"use-after-free"),
        ("readonly_child", NESTED_READONLY, b"read-only"),
    ]:
        source = directory / f"{name}.run"
        source.write_text(program)
        subprocess.run([compiler, "build", "--runtime-prefix", prefix, "-o", binary, source],
                       check=True, timeout=120)
        run = subprocess.run([binary], capture_output=True, timeout=60)
        if run.returncode != -signal.SIGABRT or message not in run.stderr:
            raise AssertionError((name, run.returncode, run.stdout, run.stderr))


def global_lifetime(compiler, prefix, directory):
    cases = ROOT / "tests/bootstrap/cases"
    generated = directory / "global_lifetime_generated.c"
    binary = directory / "global_lifetime_probe"
    subprocess.run([compiler, "build", "--runtime-prefix", prefix, "--emit-c", generated,
                    "-o", binary, cases / "global_lifetime.run"], check=True, timeout=120)
    obj = directory / "global_lifetime_probe.o"
    subprocess.run(["zig", "cc", "-D_GNU_SOURCE", "-I", prefix / "include/run", "-I", directory,
                    "-c", cases / "global_lifetime_probe.c", "-o", obj], check=True, timeout=120)
    subprocess.run(["zig", "cc", obj, prefix / "lib/librunrt.a", prefix / "lib/librunxev.a",
                    "-lpthread", "-o", binary], check=True, timeout=120)
    for mode in ("joined", "unjoined", "host", "host-unjoined"):
        result = subprocess.run([binary, mode], capture_output=True, timeout=30,
                                env={**os.environ, "RUN_MAXPROCS": "1"})
        expected = b"" if mode == "host" else b"42\n"
        if (result.returncode, result.stdout, result.stderr) != (0, expected, b""):
            raise AssertionError((mode, result.returncode, result.stdout, result.stderr))
