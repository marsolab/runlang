# Runtime comparisons

Run the commands below from the repository’s `run/` directory.

## Native runtime

Run `zig build -Doptimize=ReleaseFast bench-runtime` to link the benchmark
clients against the archive produced from Run sources. The benchmark
executable is `zig-out/bin/runtime-bench`. Use `bench-comparison-runtime`
to run the same clients against the translated runtime. Its executable is
`zig-out/comparison/bin/runtime-bench`. The two builds write to
`bench-results.json` and `bench-comparison-results.json` respectively.
Both commands use an external C
compiler for the measuring client. Set `RUN_BENCH_RESULTS` to a new file
when running either executable to retain the raw JSON.

### Native to translated ratios

After building both ReleaseFast clients, run the following on an idle host.

```sh
python3 benchmarks/runtime/ratios.py --rounds 11 --check --output single.json
python3 benchmarks/runtime/ratios.py --rounds 11 --procs default --output default.json
```

The script warms both clients once, alternates their order each round and
reports median ns/op and the ratio of the two medians. It keeps each
client's result file in a temporary directory. For a shorter CI run, omit
`--rounds` to measure five pairs. The optional `--check` applies generous
single-processor limits calibrated on Apple Silicon. Remeasure a failure
on a quiet host. Use `--native` and `--translated` for saved executables.

The client sets `RUN_MAXPROCS=1` when the variable is absent. The literal
`default` selects the runtime CPU count. With multiple processors workers
can finish tasks during spawning, before the scheduler timer starts.
Interpret that measurement as time to drain the remaining work.

## Historical comparisons

The historical harness measures the original C and native backends
separately. Its current checkout therefore uses the comparison installation,
where both backends and the old driver are available.

Use a full Git checkout on a quiet macOS or Linux host with Zig 0.16.0,
Python 3, Clang, `nm`, `llvm-objcopy` and the native SDK. Linux also needs
the host's static `libgcc.a` for the linker control. Keep all the installations
on the same machine. The scripts only write build outputs, temporary files
and the requested results. They leave the current checkout and branch in
place. The following run includes eleven full compiler builds with warm
caches and five with empty caches per backend and installation, in
addition to the warm-ups.

```sh
scratch=$(mktemp -d)
python3 benchmarks/runtime/baselines/restore.py "$scratch/ref"
zig build -Doptimize=ReleaseFast comparison-sdk bench-comparison-runtime
python3 benchmarks/runtime/baselines/port.py "$scratch/ref"
python3 benchmarks/runtime/suite.py "$scratch/ref" --out "$scratch/data" \
  --port "$scratch/ref/Port/zig-out" --rounds 11 --fresh-rounds 5 --objcopy llvm-objcopy
python3 benchmarks/runtime/inventory.py --references "$scratch/ref"
python3 benchmarks/runtime/report.py "$scratch/data" --csv "$scratch/all.csv" \
  --publish "$scratch/results"
```

Use `--prefix` when the current installation is outside `zig-out/comparison`. Set
`RUN_BENCH_CC` to select a versioned Clang executable. On Linux, the historical
stack walker includes `libunwind.h` and links LLVM libunwind. Use the matching
headers for that library. On distributions that install the GNU implementation
by default, run in a disposable build environment with Zig's
`libunwind/include/{libunwind.h,__libunwind_config.h}` available first on the
system header search path. Keep the SDK and compiler settings identical for
all runs. Keep setup and build jobs outside timed sections. The suite reads
installed archives without rebuilding them. After a Debug or sanitizer build,
rerun `zig build -Doptimize=ReleaseFast comparison-sdk bench-comparison-runtime`
before measuring.

## Reference builds

* **C** uses `8d7c50030efaa457b624ed44f7d9f68b42bd0b6f`. This is the last
  checked-in state before the current runtime work. Its CPU-count policy
  already used Run. For the `cpu_count` row the driver compiles the original
  query from `01f3d9cd30b251acec03875350a8f1be296be36a` with its platform
  header. The remaining rows use the unmodified historical archives.
* **First** reconstructs the working tree at the start of this migration.
  It contains the initial Run memory, string and slice work and the C parts
  that were still present. The source delta in `baselines/initial.patch.gz`
  excludes generated C and third-party files. The restore script checks its
  digest, rebuilds the initial compiler and bootstrap snapshots, checks the
  seed hash and runs each historical runtime suite.
* **Port** is the first complete Run port before subsequent tuning. Its
  source delta in `baselines/port.patch.gz` applies to the same Git revision
  with obsolete runtime C sources excluded. The restore script uses the
  current installation to compile the intermediate compiler. That compiler
  must reproduce the recorded seed, SDK headers and runtime translations
  before the intermediate installation can be built and tested. Omit the
  `port.py` step and `--port` for a shorter comparison.
* **Run** uses the current ReleaseFast comparison installation. Some operations were
  still C in **First**. For compiler speed, the unit under test includes
  code generation, the compiler's own runtime and the selected build path.
* **libc** is a separate executable built with the system compiler and
  no Run archives. In particular, on Linux an older archive can resolve
  `memcpy` to a private compiler-rt implementation. Preserve both comparisons.

On Linux, `system_link` and `system_access` repeat the buffer, data structure
and allocation tests with `--system-link`. They use the same archives and
caller flags. The driver passes the system `libgcc.a` to `zig cc` ahead of
compiler-rt to resolve arithmetic helpers without also linking its memory
functions. The driver checks the final symbols with `nm`. All four functions
must be imported in the historical C buffer test, and none may be defined
locally in any control. Run kernels have their own ABI names and still
execute as usual. The environment records the bindings for both links and
the hash of the additional library. On macOS the ordinary link already
imports the system functions.

The environment file records tool versions, input hashes, and the hashes of
the executables and libraries used by the suite. Keep each JSON file with
its matching environment file. The individual Python drivers also accept
`label=/absolute/install/prefix` arguments to compare intermediate builds.

## Interpreting the measurements

`compare.py` compiles the same caller with `-O3 -fno-builtin` against each
installation. The caller validates results before timing. It aligns the two
storage areas to 64 KiB so changing an archive cannot move just one
implementation across a page boundary. The driver warms every executable,
rotates the starting implementation after each round, records the raw samples,
and prints the median and median absolute deviation (MAD).

* `--extended` covers lengths from zero to 4 MiB. Suffixes `_0` and `_1`
  denote an aligned pair and an unaligned pair with different offsets.
  `compare` uses equal data. `first` and `last` change one byte. `move_left`
  and `move_right` shift by two bytes. Other rows include allocation,
  generations, page protection, strings, slices, maps and decimal formatting.
* `--edges` uses `_2` for operands starting 17 and 13 bytes before a page
  boundary. In `shift_DIRECTION_LENGTH_GAP`, the final number is the distance
  in bytes. Zero is a self-move and a distance equal to the length is an
  adjacent disjoint move.
* `--mixed` changes size, alignment, overlap and mismatch position inside
  the timed loop. Each trace has 2,048 requests. A length suffix is the
  inclusive upper limit, with lengths starting at one. All installations
  receive the same sequence per round, seeded with 1337 for warm-up and
  1338 onwards for timed rounds. `disjoint` calls memmove on the same
  nonoverlapping ranges used for memcpy. For upper limits of at least
  128 bytes, `edge_*` replays the trace with each base chosen independently
  from the last 64 bytes of a page. The cost includes reading each request.
* `--kernels` compares the public ABI, hosted C and native consumers, and
  the private freestanding core on the same short list of sizes. All four
  use the historical C caller as their C reference. That SDK predates
  the Run memory package.
* `--access` checks allocation followed by a read or write every 64 bytes,
  a complete overwrite, sustained reuse, and a dirty last byte. It includes
  string and map key equality, native maps of 1,024 and 32,768 entries,
  and slice transfers with and without repeated access checks.
  Each `large_*` trace runs in a separate process. `grow` makes 64
  steps from 1 MiB + 16 KiB to 2 MiB in 16 KiB increments. `read` and
  `write` also check or dirty every 64-byte line. `alternate` keeps the
  previous block live until its successor is ready. `fixed` repeats 2 MiB
  and `shrink` reverses the growth sequence. `batch` holds 64 allocations
  of 1 MiB + 16 KiB together until the end. `wide` makes 30 requests from
  1.5 to 16 MiB in 512 KiB steps. Each trace checks for fresh
  zeros, dirties three positions and reports elapsed ns per request,
  distinct payload addresses and peak process RSS. RSS includes process
  startup and excludes uncommitted address space.
* `--stage1` adds the concurrency and directory drivers, identifier counting
  and compiler translation. `--full-build` also links the fixed historical
  compiler sources on both backends. Every new compiler must tokenize the
  same program correctly. Repeated translations must match byte for byte
  within a build. The identifier program checks total occurrences, distinct
  keys and the sum of squared frequencies against an independent Python
  calculation.
* `cold_build.py` repeats both full builds with a new directory for each
  Zig cache on each invocation. The C path must produce one nonempty,
  byte-identical translation per installation. Both paths execute the
  resulting compiler and check tokenization outside the timed interval.
  The OS file cache remains warm. Set `--fresh-rounds 0` to skip this step.
* `language.py` measures literal use and synchronization. A historical SDK
  without the `sync` package has no values for those operations. The
  `system` control uses Clang at `-O3` and assumes a valid literal index.
  `system_threaded` uses the same Clang settings and `system_zig` uses
  `zig cc -O1` with undefined-behavior checks like a small hosted program.
  Both threaded controls create and join a thread before timing, and
  implement the switch fallback and string bounds check. Synchronization
  uses C11 atomics and pthreads. See `language.c` for the operations.
* `heap.py` rewrites direct external allocation and copy calls in private
  copies of the archive members and program objects. It runs separately
  from all timings and checks repeated output and counts. These counts
  exclude inlined operations, calls internal to the system libraries, and
  instructions that move data directly. Peak live requested bytes include
  storage retained by pools. The separately measured process peak includes
  executable mappings, stacks and allocator overhead.

`watch.c` launches each measured application, compiler and large allocation
trace from a small process. It uses a monotonic clock around `fork` through
`wait4`. The child's maximum RSS includes startup. This avoids inheriting
Python's resident size at fork as an artificial minimum on Linux. When a
compiler spawns other processes, the OS-reported high-water mark is not
the sum of their resident sizes. Allocation trace timings use the inner
clock in `access.c` so they exclude startup.

Timing rows use nanoseconds per operation unless the name specifies `_ms`.
Process high-water marks are MiB. Allocation counters are counts or bytes.
Treat sub-nanosecond differences carefully. Repeat individual cases on the
target of interest before drawing conclusions about another CPU or OS.

## Reading the comparison

`report.py --publish` writes a local Markdown summary and a compressed JSON
file containing every sample, inventory and environment record. To reconstruct
the table without rebuilding the compilers, pass that archive as the input.

```sh
python3 benchmarks/runtime/report.py "$scratch/results/samples.json.gz" --csv "$scratch/replay.csv"
cmp "$scratch/all.csv" "$scratch/replay.csv"
```

Each CSV row retains its suite, consumer, input case, unit, medians and MADs.
Percentage changes are `100 × (Run / reference − 1)`. A zero baseline or
missing measurement leaves the percentage empty. The summary counts each
case separately and flags a difference when it exceeds both 3% of the
reference and twice the sum of the two MADs. This helps identify cases to
repeat under controlled conditions. A result inside the band can also mean
that the samples were noisy. Peak memory and event counts are reported
separately from timings.

For timings the CSV also includes the median of the changes within matching
rounds and a two-sided sign interval for this median. The endpoints are
order statistics with at most 2.5% binomial probability in either tail.
Fewer than six timed rounds leave the limits blank. A zero denominator
invalidates the paired comparison. Coverage assumes independent rounds
and applies per case. Thermal drift and the large number of comparisons
make these intervals useful for deciding what to repeat, without establishing
equivalence across the entire suite.
