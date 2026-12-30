# Run runtime

The compiler builds each executable from Run sources, including the runtime.
It reads the target layouts in `abi/`, lowers the platform bindings directly
and links an image with its own object writers. A source installation contains
the compiler, these sources, the standard library and ABI metadata. For an
object or an SDK, use `run build-runtime` or `run install --runtime-only`.
The [`stage0/runtime/` directory](../../stage0/runtime/) contains the generated
C headers, translation fragments and assembly used by the seed and comparison
tests. Both `install --sdk` and `install --runtime-only` copy its public headers.

## Dependency map

| Source | Responsibility | Uses |
| --- | --- | --- |
| `src/library/unsafe/memory`, `core/`, `scalar.run` | Byte operations, UTF-8, range arithmetic, slice growth, size classes and formatting helpers | Freestanding word operations |
| `system/alloc.run`, `virtual_memory.run` | Size-class pools, generation checks, page reservations and protection | Host allocator and VM calls |
| `system/ownership.run`, `any.run`, `strings.run`, `slices.run`, `slice_copy.run` | Value lifetime, visitors, backing storage, reference counts and conversions | Allocator, core and memory |
| `system/maps.run`, `map_owners.run`, `sort.run` | Robin Hood probing, entry reuse, owned keys and values, sorting | Strings, allocation and visitors |
| `system/format.run`, `decimal.run`, `decimal_powers.run` | Primitive output, decimal conversion and rounding | Scalar helpers, memory and host streams |
| `system/atomic.run`, `channels.run`, `queues.run` | Checked atomic operations, buffered sends, rendezvous and run queues | Host synchronization, task parking and wakeup |
| `system/scheduler*.run`, `tasks.run`, `workers.run`, `numa.run` | Processor ownership, worker lifecycle, queue selection and work stealing | Current thread, stacks, queues and poller |
| `system/stacks.run`, `signals.run`, `preemption.run` | Stack reservation, growth, trimming, timer and preemption requests | VM, context switch, timer and signal APIs |
| `system/poller.run`, `events.run`, `system/timers.run`, `cancellation.run` | Wait queues, registration IDs, readiness, sleep, timers, context cancellation and cross-thread wakeup | Target event driver and clocks |
| `system/files.run`, `file_cache.run`, `directory.run`, `process*.run` | File state, directory reads, UTF-8 arguments, process lifetime and errors | Host I/O and process APIs |
| `system/native_*.run`, `simd/` | Native value ABI, frames, globals, argument marshalling and vector operations | Shared typed operations and target intrinsics |
| `system/debug.run`, `failure.run`, `symbols.run`, `trace.run` | Panic paths, diagnostics, stack capture and symbol lookup | Host unwinder where available |
| `entry.run`, `system/runtime.run`, `policy.run` | Program entry, runtime queries and startup | OS arguments, CPU query and scheduler |
| `headers/`, `system/abi.run`, `bindings.run`, `sdk.run` | SDK types, constants, linkage, signatures and layout checks | Target layout data for native builds, system headers for C exports |
| `native/syscalls.run`, `native/tcp.run`, `native/wasi_tcp.run` | File descriptors, paths, environment and TCP dialing | System file helpers, POSIX, UCRT, Win32 and Winsock, Preview 1 capability errors |
| `native/start.run`, `native/posix.run`, `native/linux.run`, `native/windows.run` | Process entry, TLS, OS ABI adaptations and thread services | Target system ABI |
| `native/processor.run`, `system/native_numa.run` | Feature detection, cache instructions, topology and region lifetime | Platform queries, instruction intrinsics and checked references |
| `native/wasi/`, `native/preview1.run`, `native/wasi_scheduler.run` | WASI memory management, I/O, directory operations and cooperative tasks | Preview 1 imports and Wasm linear memory |
| `native/exports.run`, `src/compiler/native_exports.run` | C ABI conversions for exported Run functions, references, records and callbacks | Native descriptors and target calling conventions |

The executable entry lives in a separate archive member. It records process
arguments, initializes the scheduler, spawns a task and runs the main worker.
That task initializes globals, calls `run_main__main` and exits the process
when main returns. Embedders can link the runtime without taking its `main`.

## Values and memory

Run programs import `unsafe/memory`. C clients include `run_memory.h` and call
`run_memcpy`, `run_memmove`, `run_memset` and `run_memcmp`. A zero count permits
null addresses. The Run API also treats a negative count as empty.
`unsafe.sliceData(data)` checks the generation of a writable byte slice and
returns zero for an empty slice. Keep the owner alive, validate the range and
obtain a new address after relocation.

Copies require disjoint ranges. Moves support overlap in both directions.
Fills use the low eight bits. All three return the destination. Comparisons
return the first unequal unsigned byte difference, or zero. Block operations
use unaligned loads and stores within the requested ranges. See
`tests/runtime_policy` for standalone ABI probes and `tests/runtime/test_memory.c`
for the libc oracle and inaccessible page boundaries.

The short fill path uses fixed-width stores. For up to 128 bytes near
a 4 KiB boundary it aligns interior stores to reduce page splits. Longer
fills start with a 16-byte broadcast. At 160 KiB the loop aligns to 64
bytes. For a zero byte on AArch64 it uses `DC ZVA` if the CPU permits a
64-byte operation. Other large fills use `unsafe.streamFillBlock`, a
64-byte write with a non-temporal hint on AArch64. Ordinary stores handle
other targets and the tail.

Moves read both ends before writing up to 128 bytes. For longer moves,
the forward copy loop can reread up to 32 bytes at the edges. This is
safe for disjoint ranges or when the source begins at least 32 bytes
above the destination. For closer forward moves and overlapping backward
moves the loop processes disjoint 32-byte chunks in the appropriate
direction, leaving 33 to 64 bytes for the final overlap-safe move. The
forward path aligns 32-byte blocks to the destination and uses unrolled
64-byte blocks for large disjoint copies. Backward moves of at least 512
bytes use four 32-byte blocks per iteration before the short tail.

The hosted and freestanding comparisons use the same Run implementation.
For 80 bytes or more it checks the first two words, then scans 64-byte
blocks. At 512 bytes it aligns the second stream within the already matched
prefix. When both inputs approach a 4 KiB boundary, it compares the
boundary bytes before entering the block scan. The first differing word is
located by NEON, SSE2 or scalar code.
Counting trailing zero bits in a difference locates the lowest-addressed
unequal byte on the supported little-endian targets.
String, map and file cache equality tests can stop on any mismatch. They
skip the search for its offset and the extraction of the two differing bytes.

A decoded Unicode scalar and its width travel in one word as
`scalar * 8 + width`. Invalid UTF-8 consumes one byte. An encoded U+FFFD
consumes three. String and byte-slice conversions copy embedded NULs.
An append checks mutability, borrow state and the target's byte limit before
allocation. Relocation preserves aliased input. For elements with a visitor,
only transferred slots are cleared, leaving the discarded prefix and suffix
to the old owner's visitor. A view can take ownership only on a matching
backing address and generation. Replacing a descriptor in its own slot with
a view of that same live allocation preserves the existing ownership edge.
Moving it to a different slot still checks the destination for cycles.

The C backend emits direct cleanup for string temporaries and aggregates
without generational storage. It omits owner roots for borrowed references
and maps. A fresh string returned from a function or inserted into a slice
transfers its descriptor and clears the temporary's ownership bit, avoiding
an extra allocation and copy. A string parameter is borrowed at the call
boundary. When its mutable address is taken, the function first makes an
owned copy so a replacement cannot release the caller's buffer. The same
rule applies to records whose owned fields contain no generational storage.
The string return ABI test counts copies and drops across two calls, while
end-to-end tests exercise nested records, aliases and both compiler backends.

Recycled allocations keep an addressable generation header. Free lists are
split by size class and small classes are sharded after contention. A free
invalidates the generation before reuse. Allocator counters are diagnostic
and can change between individual reads on different workers. A fresh
allocation and the unused suffix of a growing slice require zeroing. For
an aligned range of at least 32 KiB made of whole 64-byte lines, the
allocator can clear pairs of lines with the same guarded `DC ZVA` operation.

Above 1 MiB, the allocator searches the large free list for an aligned
block with enough capacity. On a miss it checks the most recently freed
block. If the requested size is larger but at most about twice its
capacity, a 64-bit host can round the new capacity up to the next power
of two, then to 8 MiB multiples above 8 MiB. This limits growth in the
number of retained generation headers and payloads. An empty list,
32-bit targets and WASI use the exact size. If the larger request fails,
the allocator retries the exact size. Only the logical size enters
zeroing, counters, address ownership and element traversal.

Both backends check the map handle before using a bucket. A key expression
that can replace the receiver requires a snapshot of the handle. An update
evaluates its right-hand side first. In generated C a synchronous string
probe can borrow the key. Insertion takes an owning copy on a miss. For an
unmodified local range of a stable string parameter, the bytes stay alive
until the call returns. Copies that escape use the backing string's normal
ownership policy. Reassigning either binding or taking its address disables
the local range optimization.

The probe array grows when an insertion would exceed three quarters of
its capacity. The separate entry array needs only that many slots. Deleted
slots are reused first. Growth keeps the old storage live until the incoming
key and value have been copied, since either can refer to a previous entry.
Native maps store the key and value kinds once per map. Each slot holds
one 64-bit word. Visitors reconstruct the tagged cell when checking,
transferring or releasing a reference.

### Native descriptors and compiler support

The installed `share/run/native-abi` file lists independent capabilities.
The driver checks the target SDK before selecting a representation. A
missing entry selects the older lowering for that operation.

* `static-strings-v1` reserves a zero reference count for read-only string
  descriptors. A nonempty string handle points to two 64-bit words followed
  by the bytes. Zero is the empty handle. Literal data are interned in each
  object. The compiler can omit ownership bookkeeping for literal-only
  returns and immutable local copies. Address-taken and reassigned locals
  keep normal cleanup. A managed descriptor starts with one reference.
* `literal-tables-v1` lets a dense integer switch select nonempty literal
  results using a table of offsets in the same read-only section. Each
  entry is a 32-bit distance back from the table to the descriptor.
  Out-of-range inputs follow the original default or fall-through path.
  Sparse switches and arms with side effects use ordinary branches.
* `range-slots-v1` assigns each string range a slot in its function's
  string frame. Short ranges can reuse 16 bytes of payload on a later
  iteration. The frame marks these allocations in the low bit of its
  private slot. The public handle always points to the aligned descriptor.
  Reuse requires a different source and an acquire load of exactly one
  reference. A map, slice, call result or queued task holding a retained
  copy therefore keeps its old bytes. The slot releases its reference at
  replacement or frame close. Full ranges retain the original handle.
* `byte-count-v1` enables checked byte windows for `bytes.countByte`.
  Each window validates the slice kind, width, bounds and generation.
  A scheduler poll ends the previous borrow. The word routine handles up
  to 32 KiB and all tails. With packed instructions enabled, each group
  counts at most 255 sets of four 16-byte vectors before widening. An SDK
  without the capability uses the source implementation.
* `simd-cells-v1` exposes checked lane addresses to the ARM64, x86-64
  and Wasm SIMD128 backends. Each lane occupies one 16-byte `CCell`,
  with its value in the second word. The borrow ends after the last
  packed store. Native targets fall back to scalar operations when the
  capability is missing or `--scalar-simd` is set. WASI uses scalar
  operations by default and requires this capability for `--wasm-simd`.
* `simd-map-v1` adds `run_native_simd_words` for `simd.map2`. Numeric
  slices use one eight-byte word per element. The compiler bounds each
  block by all three lengths, polls at most 1,024 elements apart and
  renews the checked borrows after every poll. A forward dependency
  within a vector group sends the remaining elements to the scalar loop.
  Source-built x86-64 runtimes cache the CPU and OS capability check
  for AVX2. The compiler queries it once before entering either loop.
  An older SDK without this extension uses scalar code for the same API.
* `unsigned-conditions-v1` permits direct unsigned comparisons, including
  the range check before a byte load. The failed check uses the runtime
  diagnostic with the original index and length.
* `atomic-cells-v1` allows a private implementation of eligible inline
  methods on a stable local or global. It resolves the containing record
  again for every operation. Projected and escaping references use normal
  generation and access checks.
* `arm-atomic-dispatch-v1` selects Linux AArch64 word operations that check
  for LSE at runtime. Before initialization and on CPUs without LSE they use
  exclusive loads and stores. Define `RUN_DISABLE_LSE` when compiling the
  system unit to exercise that path on a newer CPU. The scheduler uses
  the same capability to claim the last item in the owner's local queue.
  A thief still uses the full fence and the portable compare-exchange.
* `loop-poll-v1` uses the fixed frame's entry stack probe and a preemption
  check at each native loop. Small acyclic scalar functions with at most
  one bounded child can use the caller's reserved stack headroom.
* `loop-poll-v2` lets both backends call `run_loop_poll`. Under the
  worker registry lock, the timer sets per-worker requests and publishes
  a shared hint with release ordering. When the hint is set, an acquire
  fence precedes the thread-local check. Only the timer updates the hint.
  A stale positive costs an extra thread-local lookup. Dispatch still
  clears just its own flag. The exported `run_preemption_check` keeps
  reading the worker flag directly for existing callers.

For AArch64 leaf functions the native emitter can combine adjacent word
accesses into `LDP` or `STP` after register allocation. Both operations
must share a base, fit the scaled displacement and execute together.
The first load cannot overwrite the base of the second. A branch entering
the second operation keeps the instructions separate.

### Waiting and time

Strings and channels release their references with a release decrement.
The last owner reads the zero count with acquire ordering before destroying
the payload. This synchronizes it with earlier releases. A reader that
publishes a string to another thread must retain it before publication.

The scheduler reconciles task parking with concurrent wakeups. Atomic wait
queues use the stable word address as a key. A waiter publishes its bucket
as active before rechecking the expected value under the queue lock. A
waker can skip an inactive bucket. Removing a waiter and placing its task
on a runnable queue happen in that order.

A sleeping task can be the only peer of a running task. When no worker is
polling, pending waiters also request preemption. Before requeuing the busy
task, the scheduler services ready descriptors and expired deadlines. This
allows timers to progress on one processor even with no other runnable work.

The poller lock protects an indexed min-heap of monotonic deadlines. An
earlier deadline wakes a blocked driver. A sleeping task lends the heap
an entry on its stack. A timer channel owns its entry and releases it on
the last channel drop. Publication and reset take the poller lock before
the channel lock. Reset discards an unread value from the old interval.
Periodic delivery skips missed periods and retains one unread timestamp.
Delivery reads the wall clock separately. A time before the Unix epoch
uses the preceding whole second and a nonnegative nanosecond remainder.
The monotonic deadline is independent of this conversion.

## Platform boundary

* `current.run` selects thread-local state and the Unix, Win32 or WASI worker
  and timer bindings. Set `RUN_MAXPROCS` before startup to limit processors.
  Windows preemption is opt-in with `RUN_PREEMPT=1`. On Android the boot
  worker runs on a thread created by Run while the caller waits. Bionic's
  GWP-ASan stack walk relies on that thread's TLS lying above its stack top.
  The scheduler commits signal headroom before starting a worker or
  restoring a signal context.
  A native WASI build uses task stacks in linear memory and resumes
  continuations at suspension points.
* Darwin uses `kqueue.run`. Linux uses `uring.run` with an epoll fallback and
  an eventfd wakeup. Windows and WASI use `descriptors.run` with `winpoll.run`
  or `wasipoll.run`. Events carry registration IDs. A closed descriptor cannot
  deliver an old notification to its replacement. `run_xev.h` and `librunxev`
  preserve existing caller and linker contracts. They use the Run event unit.
* `native/tcp.run` implements TCP, UDP and Unix-domain sockets. The
  handle registry keeps the OS descriptor alive during pending operations.
  Close invalidates every copy and wakes blocked readers and writers.
  POSIX tasks park in the event driver with a monotonic alarm. Updating
  a deadline wakes the matching waiters to recheck it. Nonblocking connects
  check `SO_ERROR` on readiness. The platform resolver and Windows socket
  waits release the scheduler processor during blocking calls. System name
  resolution can outlast the dial budget. WASI Preview 1 returns explicit
  errors for sockets and DNS. Windows supports Internet sockets and the
  system address resolver. Unix-domain sockets and DNS record queries
  require POSIX. The
  Windows runtime imports `ws2_32.dll`. Independent static clients need
  the Winsock import library (`-lws2_32` with Zig).
* `posix.run` and `windows.run` bind OS operations. `spawn.run` and `winexec.run`
  handle child creation on supported targets. WASI and iOS omit child launch.
  `unwind.run`, `elf.run`, `wintrace.run` and `mobile_trace.run` isolate
  platform stack and symbol APIs.
* The browser build combines the Run frontend with `api.run`, `frontend.run`
  and `execute.run` from [the playground](../../ecosystem/tools/playground/).
  It embeds the standard library as Run data.
  `native/browser.run` supplies the isolated platform boundary so the
  reactor needs no imports. The separate WASI command uses Preview 1.
* `headers/cpu_count.run` calls `sysconf(_SC_NPROCESSORS_ONLN)` or reads
  `SYSTEM_INFO.dwNumberOfProcessors` on Windows. The SDK generator exports
  the same inline `long run_cpu_count(void)` in `run_cpu_count.h`.
  `policy.run` normalizes the result for the public runtime API.
* The native compiler emits the required context-switch instructions in
  `src/compiler/raw_arm64.run`, `raw_x64.run` and `raw_narrow.run`. The five
  `stage0/runtime/run_context_*.S` files implement the same transitions for the initial
  C seed and comparison build. `run_link_ubsan.S` provides test linker
  aliases. A native build never invokes an external assembler.

## Building and testing

See [bootstrap instructions](../../bootstrap/README.md) for a build without
Zig. Compile `bootstrap/run.c` once and use the resulting compiler for
`install`, `build`, `build-runtime` and `link`. Both host and cross builds
compile `core/` and `scalar.run` as freestanding kernels. On 64-bit ARM and
x86 the compiler can inline bounded call trees and keep live values in
registers. The general emitter handles functions that need spills.

Hosted runtime packages use the raw ABI lowering in `src/compiler/raw_*.run` for
types, fields, constants, callbacks, TLS, atomics and external calls. The
compiler reads sizes and offsets from the target's `.abi` file.
`tests/native_codegen/runtime/probe.py` independently checks those entries
against a system compiler. The [ecosystem tools](../../ecosystem/tools/)
include `specialize_simd.py` for instantiating templates and `runtime_headers.py`
for collecting SDK declarations.

An unconditional `abi { cold(handler) }` marks a defined function for
out-of-line code generation. The compiler rejects a simultaneous `inline`
request. Generation checks use this feature so only a failing check needs
the diagnostic stack space. The raw C11 compare-exchange operation uses
the target's exact expected-value type. On failure it converts the observed
value back to the Run variable, including when a host typedef is narrower.

The C tests in `tests/runtime/` use `.clang-format` and `.clang-tidy` from
the repository root. After editing the Run sources, run these commands
there with Zig 0.16.

```sh
zig build update-seed
zig build test-source-runtime test-source-corpus test-source-wasm test-source-windows
zig build test-runtime-policy test-runtime
zig build test-native-codegen test-stage1-parity
zig build bootstrap verify-seed
zig build -Doptimize=ReleaseFast bootstrap-native
zig build -Doptimize=ReleaseFast bench-runtime
```

The seed update first regenerates the runtime snapshots. Use
`zig build -Doptimize=ReleaseFast comparison-sdk bench-comparison-runtime`
to compare the translated implementation with the same benchmark clients.
On Linux use `zig build test -Dsanitize=true` for ASan and UBSan. Install the
GCC sanitizer libraries and development headers. The scheduler test checks
that retiring a task clears its stack shadow before the operating system
can reuse the mapping. Direct
machine-code objects and assembly require the separate ABI, guard-page and
differential tests. On Linux AArch64, `test-runtime-policy` also runs the
same queue and reference-count races with feature detection enabled and
with LSE disabled. Set `RUN_CONTENTION_REPEATS=100` for a longer run. The
test checks the selected path against the host's hardware capabilities.
On Linux the event test repeats with `RUN_FORCE_EPOLL` and checks for leaked
poll descriptors through `/proc/self/fd` when available. To require a specific
driver in the installed archive, set `RUN_EXPECT_POLLER=io_uring` or
`RUN_EXPECT_POLLER=epoll` when running `test-runtime-policy` with procfs mounted.
See [the benchmark harness](../../benchmarks/runtime/README.md)
for per-operation comparisons and the source inventory.
