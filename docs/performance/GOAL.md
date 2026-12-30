# Faster builds, checks and byte processing in Run

Reuse unchanged compiler work after a small edit. Scan bytes in blocks,
read only the requested JSON fields and skip impossible regex matches.
Keep Run's native backends, public ABI, generation checks, scheduler and
diagnostics intact.

All four stages have implementations and regression coverage. The two caches
are opt-in. See the [commands, trade-offs and measured results](RESULTS.md)
and [raw samples](samples.json). The largest build remains sensitive to host
load. Results apply to the stated workloads.

## Starting point

The [Blood study](../design/blood-performance.md) used Run `8b583ed` on an
Apple M5 Pro. Two runs of the experiments gave the following results.
These figures describe specific workloads and include experimental code.

| Workload | Observation | Acceptance test |
| --- | --- | --- |
| Change the number printed by a small program | Explicit reuse of `runtime.o` sped up rebuilding by 5.24–5.43× | A normal build with the cache enabled reuses the runtime, prints the new value and beats a full rebuild. |
| Count 500,000 line feeds in 50,347,177 bytes | A Run prototype sped up the loop by about 124× and the whole command by 35.7–38.0× | An installed client using `bytes.countByte` beats an ordinary byte loop both in memory and including file I/O. |
| Edit a function in a package of 2,048 functions | Run took 754–902 ms. Blood took 32–40 ms. | If the function's contract is unchanged, a warm `run check` rechecks just its body. A signature change invalidates callers. |

## P0 · Reuse the runtime across builds

[Build and test measurements](RESULTS.md#builds) ·
[Cache tests](../../tests/e2e/test_compiler_cache.py) ·
[Bootstrap checks](../../tests/native_codegen/source_bootstrap.py)

- [x] Add opt-in timing and work counters for loading, parsing, checking,
  code generation, runtime compilation and linking. Report cache hits and
  reasons for misses separately from program output. Keep default output stable.
- [x] Introduce an opt-in local cache at the [native build](../../src/compiler/machine_image.run)
  and [implicit link](../../src/compiler/object_input.run) paths. Cache only
  the reusable output of [runtime compilation](../../src/compiler/raw_runtime.run).
  Compile application adapters separately. Keep an uncached path for comparison.
- [x] Key entries by compiler identity, target, ABI, generation mode, relevant
  flags, runtime sources, imported primitives, layouts and expanded template
  inputs. Detect added and removed inputs and edits with unchanged timestamps.
  Use private storage, atomic publication and integrity checks. Fall back to
  source when an entry is corrupt, missing or inaccessible.
- [x] Extend the [bootstrap policy test](../../tests/native_codegen/source_bootstrap.py).
  An edited runtime must change the executable. An invalid one must fail an
  implicit build or link without replacing the previous output. An explicitly
  supplied object must still work without sources. Test simultaneous writers,
  read-only installations, distinct targets and a cold cache with empty PATH.
- [x] Measure cold, unchanged and edited builds of `examples/hello`, a local
  multi-package app and `src/compiler`. Compare with explicit `build-runtime`,
  `build -c` and `link`. On a hit, require zero runtime compilations and
  verify repeated and concurrent output is reproducible.
- [x] Exercise `run test` with 1, 10 and 100 tests. The local
  [test runner](../../src/compiler/command_testing.run) now groups tests by
  package. Verify that it builds each selected package once and executes
  selected tests on every invocation. Change a transitive helper so a test
  fails, then restore it. Preserve filters, exit codes and failure reporting.
  The study's older runner only checked compilation. Retire its timing baseline.

## P1 · Count bytes in checked blocks

[Block sizes, throughput and latency](RESULTS.md#byte-counting) ·
[Installed clients](../../tests/bootstrap/count_byte.py) ·
[Guard pages](../../tests/runtime/test_memory.c) ·
[Scheduler tests](../../tests/runtime/test_scheduler.c)

- [x] Add `bytes.countByte(data []byte, value byte) int` to the
  [bytes package](../../src/library/bytes/bytes.run). Keep a portable scalar
  reference. Resolve the operation by package and declaration identity so a
  user function with the same name remains untouched.
- [x] Start with 32 KiB blocks. [Poll the scheduler](../../src/runtime/system/preemption.run)
  between blocks. Validate the element type, width, range and
  [owner generation](../../src/runtime/system/slices.run) before each block
  after any poll. Confine the raw pointer to one non-yielding call. Keep
  checks where lifetime or bounds are uncertain. Compare block sizes using
  throughput and p99 wake-up latency with a competing task on one worker.
- [x] Compare a word-at-a-time implementation with the existing
  [packed SIMD backend](../simd/GOAL.md). Run `1b3e0db` already supports
  packed integer comparisons. Implement contiguous byte loads, exact match
  counts, widening before overflow and safe tails. Verify in disassembly
  that the inner loop has no per-byte calls. Avoid reusing a first-match mask
  for counting.
  Track [unsafe/memory.indexByte](https://github.com/marsolab/runlang/issues/541)
  separately.
- [x] Check all 256 target values, empty and unaligned inputs, vector and
  page boundaries, adjacent matches, long all-match buffers, read-only views,
  stale generations and invalid ranges. Compare scalar and packed results on
  ARM64 and x86-64, supported C exports, and WASI with and without SIMD128.
  Use an installed SDK client and an independent expected count.

## P2 · Recheck only affected declarations

[Check measurements and fallback rules](RESULTS.md#incremental-checks) ·
[Incremental and clean comparisons](../../tests/e2e/test_incremental_check.py)

- [x] Reuse per-file parse results across `run check` processes. Store
  file-relative spans and stable declaration identities. Avoid persisting
  indices into the [combined syntax tree](../../src/compiler/target_c.run).
  Version records by compiler, target, SDK and semantic options.
- [x] Record what [the checker](../../src/compiler/check.run) reads. Track
  signatures, types, ownership facts, bodies, imports, method candidates and
  failed lookups separately. Propagate a change only to readers of a changed
  fact. Invalidate inlined code and test binaries when a consumed body changes.
  Fall back to a full check when dependency information is incomplete.
- [x] Generate 64 files with 32 functions per file in independent call chains.
  Check twice and require zero bodies rechecked on the unchanged run.
  Change a constant in `f0`, then change its result from `int` to `bool`.
  Require a diagnostic in unchanged `f1`, then a clean result after repair.
  Repeat on `src/compiler` with a real body edit and record work counts.
- [x] Compare incremental and full checks after every edit, including file
  moves, deletions, import changes, new methods, ownership errors, shifted
  line numbers and repairs. Require identical status, messages and locations.
  Measure cold time, warm time, peak memory and cache size.

## P3 · Avoid work in JSON and regular expressions

[JSON and regex measurements](RESULTS.md#library-workloads) ·
[Client comparisons](../../tests/e2e/test_stdlib_checks.py) ·
[JSON fixture](../../tests/e2e/stdlib/json_fields.run) ·
[Regex fixture](../../tests/e2e/stdlib/regex.run)

- [x] Verify [JSON validation](https://github.com/marsolab/runlang/issues/476)
  and [stream decoding](https://github.com/marsolab/runlang/issues/478) first.
  In [encoding/json](../../src/library/encoding/json/json.run), read selected
  fields without building a complete value tree. Validate skipped fields and
  consume exactly one value. Compare values, errors, time, allocations and
  peak memory with full decoding on arrays and NDJSON. Cover duplicate keys,
  escapes, malformed skipped values, numbers and one-byte reads.
- [x] In [regex](../../src/library/regex/regex.run), use only literals required
  on every matching path. Bypass an ineffective filter when candidates are
  dense. Compare with filtering disabled for frequent, rare and absent hits.
  Preserve captures, order, offsets, empty matches and
  [invalid-pattern behavior](https://github.com/marsolab/runlang/issues/539).

## Evidence required for completion

For each change, verify output against the reference before timing. Use the
[runtime benchmark method](../../benchmarks/runtime/README.md) with warm-ups,
alternating order and repeated samples. Save the fixture or generator, command,
revision, flags, CPU, raw times, median and median absolute deviation. Repeat
in a fresh directory. Require a gain beyond noise on the intended workload
in both runs. Report cold-start, short-input and latency regressions separately.
Keep cross-compilation, executed correctness and hardware timings distinct.

Run the relevant [repository checks](../../CLAUDE.md) and add regression
coverage next to each changed component. For compiler, runtime, SIMD or
memory changes, run `zig build update-seed` followed by
`zig build verify-seed test-runtime-policy test-runtime`. Check
[build reproducibility](../../tests/e2e/test_build_reproducibility.py),
[package loading](../../tests/e2e/test_local_packages.py),
[diagnostics](../../tests/e2e/test_rich_diagnostics.py) and
[installed library clients](../../tests/e2e/test_stdlib_checks.py) as applicable.
Keep contributors' instructions synchronized when commands change.
