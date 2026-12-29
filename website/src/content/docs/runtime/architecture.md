---
title: "Runtime Architecture"
sidebar:
  order: 1
---

## Component diagram

```text
 Application sources          Runtime sources + ABI data
         |                               |
   Checked functions             Platform bindings
         |                               |
   Native lowering                Raw ABI lowering
         +---------------+---------------+
                         |
              Target code generation
                         |
                     Run linker
                         |
                Native executable
          +--------------+---------------+
          |              |               |
        Values        Scheduler     Files and processes
          |              |               |
       Ownership      Channels         Poller
          |              |               |
       Allocation     Stacks        Event driver
          +--------------+---------------+
                         |
             System ABI and context switch
```

The native backend uses words and checked handles for managed values.
The modules under `src/runtime/system/native_*` implement these handles,
ownership transfers and calls into the shared runtime. Public entry points
in library builds use the target calling convention. The optional C
export uses the same operations through declarations in `include/run/`.

## Initialization and exit

1. The linker pulls in `entry.run` when the executable needs `main`. The
   library keeps this member separate so embedded programs can supply
   their own entry point.
2. `run_start_program` records arguments for `os.args()`. On Windows it
   converts the wide process arguments to UTF-8.
3. `run_start` initializes the scheduler, creates a task for the application
   and runs the main worker. The application task initializes globals and
   calls the program's `run_main__main`.
4. Returning from the application entry exits the process. Wait for work
   that must complete before returning from main. An embedding host can use
   the lower-level scheduler API to run tasks to completion.

Runtime checks report invalid operations such as stale references, division
by zero, out-of-bounds indexing and writes through read-only references.
Stack capture and symbol lookup live in a separate translation unit so a
host can link only the services it needs.

## Memory, strings and slices

Both backends use the Run package in `src/runtime/core/` for checked
lengths, ranges, UTF-8 decoding and slice growth. The hosted package in
`src/runtime/system/` owns descriptors, allocation, lifetime checks and
destruction. When append grows a slice, it copies the visible range and any
aliased new element before releasing the old buffer. See
[Memory](/runtime/memory/) for the ownership rules.

The [raw memory operations](/stdlib/packages/#raw-memory-operations) come
from `unsafe/memory`. The hosted ABI can specialize these operations for a
target. The same Run source also works in a freestanding package.

## Building the runtime from source

The initial compiler comes from the single snapshot `bootstrap/run.c`.
Every later generation compiles the runtime from Run sources and the
platform ABI description. This also works for cross-compilation.

| Build input | Role |
| --- | --- |
| `core/`, `scalar.run`, `unsafe/memory` | Freestanding kernels without hosted runtime calls |
| `system/`, `entry.run`, target units and `native/` | Native code for the runtime, application startup and platform services |
| `headers/`, `abi/<target>.abi` | Declarations, calling conventions, constants, sizes and offsets |
| `stage0/runtime/` | Generated SDK headers, C translations and bootstrap assembly |
| `src/compiler/raw_*.run` | Unsafe operations, foreign calls, TLS, atomics and register transitions |
| `simd/*.run.in`, `simd/host.run` | Templates and Run implementations of vector operations |

Run the build commands from the repository root.
Use `run build-runtime -o runtime.o src/runtime` for a standalone object.
Add `--archive` or `--shared` for a library. The target ABI is checked
against independent clients and platform headers by `zig build test-source-runtime`.

After changing the compiler or runtime, `zig build update-seed` regenerates
the compatibility translations and snapshot. Run `zig build verify-seed
test-runtime-policy test-runtime` followed by `zig build -Doptimize=ReleaseFast
bootstrap-native` to check the artifacts and reproduce the native compiler.
