---
title: "Runtime Overview"
sidebar:
  order: 0
---

The Run compiler builds the runtime from source when it links a hosted
application. The runtime starts the program, manages memory, schedules
green threads and connects them to the operating system. Use `librunrt`
when embedding Run in an external application.

The library is written in Run. Its external interface uses the target's C
calling convention so that programs, native objects and existing C clients
can link against the same SDK. The Run sources live in
[`src/runtime/`](https://github.com/marsolab/runlang/tree/main/src/runtime).
Generated headers, bootstrap translations and assembly live in
[`stage0/runtime/`](https://github.com/marsolab/runlang/tree/main/stage0/runtime).
The C tests live in [`tests/runtime/`](https://github.com/marsolab/runlang/tree/main/tests/runtime).

## Inside the runtime

| Guide | Topics |
| --- | --- |
| [Architecture](/runtime/architecture/) | Program startup, the two backends, the SDK and self-hosting |
| [Memory](/runtime/memory/) | Generations, ownership, strings, slices, maps and byte operations |
| [Scheduler](/runtime/scheduler/) | Green threads, worker threads, queues, yielding, preemption and stacks |
| [Concurrency](/runtime/concurrency/) | Channel rendezvous, buffering, atomic operations and the `sync` package |
| [Platform](/runtime/platform/) | Virtual memory, I/O readiness, timers, process creation and target limits |

For commands and supported targets, see [Compiler status](/reference/compiler-status/).
To call the byte primitives from a Run program, see
[Raw memory operations](/stdlib/packages/#raw-memory-operations).
