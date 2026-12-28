---
title: "Standard Library Design"
sidebar:
  order: 0
---

## Standard library and runtime

The standard library, compiler and runtime all use Run. Ordinary packages
use language features such as checked references and channels. The runtime
implements those features using freestanding operations and explicit
platform bindings. The compiler lowers both kinds of code to native
instructions.

### Layer 1 — Runtime

| Component | Run source under `run/src/runtime/` | Responsibility |
| --- | --- | --- |
| Allocator | `system/alloc.run`, `system/ownership.run` | Generations, recycling and ownership transfers |
| Green threads | `system/scheduler.run`, `system/workers.run`, `system/stacks.run` | Work queues, workers and stack lifetime |
| Channels | `system/channels.run` | Buffering, rendezvous and wakeups |
| Virtual memory | `system/virtual_memory.run` | Host reservations and page protection |
| Maps, strings and slices | `system/maps.run`, `system/strings.run`, `system/slices.run` | Managed storage and checked access |
| Formatting | `system/format.run`, `system/decimal.run` | Formatting and numeric conversion |
| Platform | `native/`, `abi/`, `headers/` | Calling conventions, system services and layout data |

### Layer 2 — Compiler intrinsics

The compiler recognizes selected operations and checks their signatures.
For example, it lowers `runtime.numCpu()` to a runtime query and a
channel send to a scheduler operation. Freestanding kernels can use
`unsafe.loadWord` and `unsafe.storeWord` without invoking the allocator
or scheduler. The runtime uses target instructions for atomics and
context switches.

### Layer 3 — Standard Library (Run)

The [`run/src/library/` tree](https://github.com/marsolab/runlang/tree/main/run/src/library) contains packages such as `strings`, `bytes`,
`runtime`, `fmt`, `os` and `time`. The manifest in `run/src/library/packages.txt`
identifies packages that the compiler loads directly from source.
An installation keeps these sources under `share/run/stdlib/`.
Other packages supply declarations for compiler-recognized functions.
Some declarations describe APIs still under development.

## Example

```run
package main

use "fmt"
use "runtime"

pub fun main() {
    fmt.println(runtime.numCpu() >= 1)
}
```

The CPU count comes from `headers/cpu_count.run` and `policy.run`.
The first uses a system ABI query and the second normalizes the result.
The same implementation serves the compiler, hosted applications and SDK clients.

## Why Run-in-Run

1. **Dogfooding** — The stdlib becomes the largest Run codebase, surfacing language design issues and compiler bugs early
2. **Single language** — Contributors read one language. Go's stdlib is Go, Rust's is Rust
3. **Proves the language** — If `fmt` or `http` can't be written comfortably in Run, the language needs fixing
4. **Simpler toolchain** — Users don't need a C compiler to read or extend the stdlib
5. **Testable** — Stdlib tests use the same `testing` package and `_test.run` convention as user code

## Platform boundary

An initial compiler can be built from the self-contained
`run/bootstrap/run.c` snapshot. The working compiler builds subsequent
generations, applications and the runtime from Run sources. Generated C
headers and translations support interoperability, snapshot updates and
comparisons. See the [runtime architecture](/runtime/architecture/).

## Implementation Priority

Matches the stdlib-designer agent priorities and M4 milestone:

| Priority | Packages | Notes |
|----------|----------|-------|
| **P0** | `fmt`, `io`, `os` | Exercise builtins, error unions, interfaces |
| **P1** | `strings`, `bytes`, `math`, `testing`, `time`, `log` | Mostly pure Run, minimal builtins needed |
| **P2** | `net`, `http`, `json`, `crypto`, `sync`, `unsafe` | Build on P0/P1 foundations |

## Verification

From the repository’s `run/` directory, run `zig build` to install the compiler
under `zig-out/`, then run `python3 tests/e2e/test_stdlib_checks.py`.
The script checks each shipped source and tests package builds
both natively and with an explicit C export. The [compiler status](/reference/compiler-status/)
describes the separate checks for execution and diagnostics.
