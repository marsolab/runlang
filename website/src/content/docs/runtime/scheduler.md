---
title: "Green Thread Scheduler"
sidebar:
  order: 5
---

## Tasks, workers and processors

A `run` statement creates a task. On a host with stack switching, each task
has its own stack and can suspend while other tasks continue on the same OS
thread. The scheduler uses three kinds of state.

| Name | Role | State |
| --- | --- | --- |
| G | A green thread, also called a goroutine | Entry function, argument, saved registers, stack bounds, status and pending operation |
| M | A worker running on an OS thread | Scheduler context `g0`, current G, current P and interrupted tasks |
| P | Permission to execute Run code | A local queue, processor ID and NUMA node |

The main worker starts with processor zero. Other processors are initially
idle. The runtime can wake or create workers as runnable work appears.
A processor can change workers when one of them enters a blocking syscall.

## Choosing the processor count

Set `RUN_MAXPROCS` before starting the process. Values from 1 through 256
override the preconfigured count. By default the scheduler uses the number
of online processors if it is in range and falls back to one otherwise.
The runtime query `gomaxprocs` can set an initial limit before scheduler
initialization. The pool size stays fixed during execution. WASI uses one
processor.

Enable `RUN_TRACE=1` to trace queue activity, stealing and task switches.
The implementation is split between `system/scheduler.run`,
`system/scheduler_abi.run`, `system/scheduler_metrics.run`,
`system/tasks.run`, `system/workers.run` and `system/queues.run`.

## Selecting work

1. A spawn on the current processor pushes to its local deque. Overflow and
   work submitted without a suitable local processor go to the global queue.
2. The owner normally pops from the tail. A thief claims the head. The
   fixed-size local ring holds 256 entries and uses atomic indices to
   arbitrate the final entry.
3. When the local queue is empty the worker checks the global queue, polls
   for I/O completions and tries to steal. A randomized scan considers
   processors on the same NUMA node first.
4. When tasks are parked on descriptors, one eligible worker may wait in
   the poller. Idle workers can release their processors and park. A
   notification interrupts a blocking poll when new work arrives.

An explicit yield selects a ready peer before requeuing the current task.
Otherwise a task could push itself onto the tail and immediately pop itself
again. During repeated yields the scheduler also checks the global queue
and outstanding I/O every 64 turns.

## Parking and waking

A channel, atomic word or file descriptor can become ready while the
current task is still saving its registers. The runtime separates the
decision to wait from publication of the saved context.

- The task registers with the operation, marks itself waiting and switches
  to `g0`.
- If a peer wakes it before the switch finishes, the peer marks it runnable.
  The scheduler publishes it once the switch is complete.
- If the scheduler marks the task parked first, the waking peer changes
  it to runnable and queues it.

Only one side queues the task. This also keeps the stack-resident wait
record valid until the operation has finished.

## Context switching and stacks

The native compiler emits the context switch for the target calling
convention. It saves and restores the required registers, stack pointer and
return address. The initial bootstrap and comparison builds use the assembly
in `run/src/runtime/run_context_*.S`. The declarations in `headers/scheduler.run`
check the corresponding register offsets.

A switch through the scheduler records stack usage and lets the runtime
release unused committed pages.

A native task reserves 8 MiB by default, plus an inaccessible guard page.
The initial writable range is 8 KiB or one page, whichever is larger,
capped by the reservation. `RUN_STACK_MAX` accepts a decimal byte limit of
at least one page. The runtime rounds the limit down to a whole page.
The stack grows in place, doubling the committed range as needed. Crossing
the guard page reports a stack overflow. See [Platform](/runtime/platform/)
for targets without virtual memory.

The compiler checks stack space on function entry. A small scalar function
can use its caller's headroom when the compiler proves that the call chain
is bounded and contains no loops or callbacks. Native loops check for
preemption on each iteration. Their outgoing argument space is already
included in the frame.

## Sleep, timers and tickers

`time.sleep(d)` suspends the calling task for a duration in nanoseconds.
Nonpositive durations return immediately. The scheduler limits each I/O
wait to the nearest monotonic deadline. Use `time.monotonicNanos()` to
measure elapsed time and `time.now()` for a wall-clock timestamp.

```run
var timer = time.newTimer(2 * time.second)
timer.reset(time.millisecond)
stamp := <-timer.c
fmt.println(stamp.unixSeconds())
```

`time.after(d)` returns a one-shot channel. `timer.stop()` reports whether
it removed a pending deadline. Reset replaces the deadline and discards an
unread timestamp. `time.newTicker(d)` requires a positive period. A ticker
keeps one unread timestamp and skips missed ticks while preserving the
original schedule. Call `ticker.stop()` when periodic work is complete.
Releasing the final channel reference also removes the deadline.

## Preemption and blocking calls

The timer requests preemption at 10 ms intervals. Compiler checks let a
task yield at a safe point. On supported POSIX hosts, a compute region
entered through `run_compute` can also be interrupted by `SIGURG`. A compute
region must avoid runtime and libc calls and must not hold pthread locks.
An interrupted signal frame resumes on its original OS thread.
Windows timer preemption is opt-in with `RUN_PREEMPT=1`.

`run_entersyscall` hands the processor back before a blocking operation.
`run_exitsyscall` tries to reacquire one and yields if none is available.
Readiness-based I/O can instead park a task on the event driver.

WASI Preview 1 has one host stack. A waiting invocation runs newly spawned
tasks on nested calls. A wakeup resumes the suspended invocation as the
stack unwinds. A task cannot arbitrarily swap stacks or resume an outer
invocation from inside a still-running nested call.
