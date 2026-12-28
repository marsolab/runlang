---
title: "Channels and Synchronization"
sidebar:
  order: 2
---

## Channel operations

A channel stores an element size, capacity, ring indices, a closed flag and
two queues of suspended tasks. Its lock protects these fields. Each waiting
task records the address used for the transfer. The [scheduler](/runtime/scheduler/)
keeps that task's stack valid until the operation completes.

| Operation | State | Result |
| --- | --- | --- |
| Send | Receiver waiting | Transfer the value directly and wake the receiver |
| Send | Space in the ring | Copy into the next slot and advance the write index |
| Send | No receiver or free slot | Queue the sender and park |
| Receive | Sender waiting on an unbuffered channel | Transfer directly and wake the sender |
| Receive | Full ring and a waiting sender | Receive the oldest value and refill its slot from that sender |
| Receive | Buffered data | Remove the oldest value and advance the read index |
| Receive | Empty and open | Queue the receiver and park |
| Receive | Empty and closed | Return the zero value |

Capacity zero means every successful send must rendezvous with a receiver.
Buffered channels retain send order even when the ring wraps and blocked
senders start filling slots again.

Closing a channel wakes waiting receivers with zero values and makes
waiting sends fail. Already buffered elements remain available. Sending
to a closed channel or closing a channel twice is a runtime error.
The channel lifetime is reference-counted. When a channel with managed
elements loses its final reference, the runtime visits unread elements
and releases their resources.

The implementation lives in `run/src/runtime/system/channels.run` and
`native_channels.run`. The OS signal dispatcher also uses a nonblocking
send so a full notification channel cannot park the dispatcher thread.

## The sync package

The zero value of each synchronization object is ready for use. Keep the
object in the same location once work starts. Waiters identify it by address.

| Type | Behavior |
| --- | --- |
| `sync.Mutex` | `lock` acquires a free mutex with compare-and-swap. Contenders mark it as having waiters and park. `unlock` wakes one waiter when necessary. `tryLock` returns immediately. |
| `sync.RwMutex` | Readers increment a count behind a gate. A writer holds the gate while existing readers drain. |
| `sync.WaitGroup` | Register work with `add` before starting the tasks. Each task calls `done`. `wait` returns when the count reaches zero. Reuse the group only after all waiters have returned. |
| `sync.Once` | The first caller runs the callback. Other callers wait until it finishes. |
| `sync.Atomic` | Provides integer load, store, add, swap and compare-and-swap. |
| `sync.AtomicBool` | Provides boolean load, store and swap. |

## Atomic storage and wait queues

The public atomic operations use sequentially consistent ordering.
The runtime resolves a checked reference to its storage before performing
the operation. Native handles may identify a boxed field or a slice element.
For an inline method whose receiver is used only to address atomic fields,
the compiler can borrow a stable local or global directly. The method reads
the current record on each operation, including after a callback that
replaces the record. References that escape retain their generation checks.
On i386 a 64-bit value in a C record may have only four-byte alignment.
The runtime serializes these accesses separately to avoid issuing a
misaligned atomic instruction.

A contended operation rechecks the word under the wait-list lock before
parking. A wake removes one or all waiters for the exact address and makes
them runnable. The recheck prevents a lost wakeup between observing the
old value and joining the wait queue. Callers test their condition again
after resuming.

A mutex uses zero for unlocked, one for locked and larger values to signal
possible waiters. A contended acquisition preserves the wakeup signal when
another task acquires the lock first. A writer on `sync.RwMutex` closes
admission to new readers and waits for existing readers to leave. The last
reader wakes the writer and any readers waiting on the same count.

See `run/src/library/sync/sync.run` for the acquisition loops and
`run/src/runtime/system/atomic.run` for the word operations and wait lists.
