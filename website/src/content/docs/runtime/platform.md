---
title: "Runtime Platform Support"
sidebar:
  order: 4
---

The runtime selects the platform at build time. The host compiler reads
the target SDK declarations for native records, field offsets, integer
types and calling conventions. A successful cross build checks those
interfaces. Running the resulting program exercises the target kernel,
loader, libraries and scheduler.

## Event drivers

| Target | Readiness | Wakeup and limitations |
| --- | --- | --- |
| macOS and iOS | `kqueue` | A kernel user event wakes a waiting poller. |
| Linux | `io_uring` or `epoll` | An eventfd interrupts a wait. The ring path requires reliable completion overflow handling. |
| Android | `epoll` | Avoids invoking `io_uring_setup` under Android syscall filters. |
| Windows | CRT file descriptors and pipe readiness | `PeekNamedPipe` observes data without consuming it. An event object wakes the polling thread. |
| WASI Preview 1 | Run `poll` over Preview 1 `poll_oneoff` | A notification makes the next tick nonblocking. There is no second worker to interrupt a sleeping task. |

`system/poller.run` holds the task queues. `events.run` manages registrations
and asks the target driver to watch a descriptor. Kernel events carry
registration IDs. A notification is matched against a live registration
before any callback accesses task state. Closing a descriptor removes its
registration and wakes outstanding waiters. Reusing the descriptor number
does not transfer old events to a new caller.

Linux first tries a submission queue of 256 entries. If the ring is
unavailable or the kernel lacks `IORING_FEAT_NODROP` the driver can use
epoll. When the completion queue fills, the ring driver drains the mapped
entries before asking the kernel to publish overflow completions. A
cancellation completion has no task to wake.

The legacy `run_xev.h` entry points and `librunxev` archive use the same
Run event code as `librunrt`. The build accepts `-Dlegacy-poller=true` for
compatibility. There is one poller implementation per target.

## Virtual memory

On Unix-like systems, `mmap` reserves pages, `mprotect` changes access,
`madvise` allows the host to reclaim unused pages and `munmap` releases a
mapping. Windows uses `VirtualAlloc`, `VirtualProtect` and `VirtualFree`.
The runtime distinguishes inaccessible, read-only and writable pages.

Native green stacks use a guard page and grow inside their original
reservation. The platform fault handler first checks whether the address
belongs to the current task's reserved range. Other faults are left to the
platform handling path. WASI uses linear memory. It has no independent
page reservations, guard pages or native stack switching.

## Workers and clocks

POSIX workers use pthreads. On Linux the preemption worker waits on a
monotonic condition variable. Darwin uses a relative condition wait.
Stopping the timer wakes a sleeping worker, so shutdown need not wait
for the next interval. Windows uses a timer queue. See the
[scheduler guide](/runtime/scheduler/) for preemption and processor limits.

The native emitter supports the x86-64 System V, x86-64 Windows, arm64,
ARMv7 and i386 register conventions. The SDK checks the register layout.
`headers/cpu_count.run` supplies the platform CPU query and `policy.run`
normalizes the result.

## Process and diagnostic services

The POSIX process adapter prepares file actions, starts a child with
`posix_spawn` and decodes its `waitpid` status. Windows creates a wide
command line, environment and handle set for `CreateProcessW`. iOS and
WASI builds omit the child-launch unit. File and directory operations
share the higher-level lifetime and error handling in `system/`.

Trace capture selects the platform unwinder, Windows trace support or
the mobile implementation. On Linux, the native runtime walks frame
pointers and reads ELF symbol information. A trace can be partial when
symbols or frame information are missing.

See [Compiler status](/reference/compiler-status/) for target triples,
SDK layout, link commands and cross-compilation requirements.
