# Run performance measurements

In two trials, reusing the runtime cut the time to rebuild a small edited
program by about 80%. The largest improvement for the compiler itself was
in `run check` after a body edit. A full build still generates application
code, including the whole compiler when building `src/compiler`.

## Using the features

```sh
zig build -Doptimize=ReleaseFast
export RUN_CACHE_DIR="$(mktemp -d)"
RUN_PROFILE=1 zig-out/bin/run build -o "$RUN_CACHE_DIR/hello" examples/hello
RUN_PROFILE=1 zig-out/bin/run build -o "$RUN_CACHE_DIR/hello" examples/hello
RUN_PROFILE=1 zig-out/bin/run check src/compiler
RUN_PROFILE=1 zig-out/bin/run check src/compiler
unset RUN_CACHE_DIR
```

On the second build look for `phase=runtime` with `count=0 detail=hit` on
stderr. On the second check look for `phase=bodies` with the same count
and detail. Work counts depend on the phase. Load counts files, lex counts
tokens, parse counts nodes, check counts declarations, bodies counts function
bodies, runtime counts compilations, and link counts output bytes. Timings
include nested phases. Do not add them together.

Use a dedicated trusted local directory. The compiler creates it on demand,
publishes entries by atomic replacement, and requests directory mode 0700
and file mode 0600 on POSIX. Existing permissions are left alone. The
checksums detect accidental corruption. Anyone who can write this directory
could supply code to the linker. There is no automatic eviction. Delete the
cache directory to reclaim space. Both environment variables default to off.

The following program counts line feeds and retains only the `id` values.
Save it as `fields.run` and run `zig-out/bin/run run fields.run`.

```run
package main

use "bytes"
use "encoding/json"
use "fmt"

fun selectRows() !void {
    let data = "[{\"id\":7,\"notes\":[1,2]},{\"id\":9,\"notes\":null}]\n"
    let rows = try json.parseFields(data, []string{"id"})
    fmt.println(bytes.countByte(data, 10))
    fmt.println(try json.marshalString(rows))
}

pub fun main() {
    switch selectRows() {
        .ok :: {},
        .err(e) :: { panic(e) },
    }
}
```

The program prints the count on the first line and the projected array on the second.

```text
1
[{"id":7},{"id":9}]
```

For streamed JSON use `try decoder.decodeFields(keys)`. Existing regex
programs pick up prefix filtering when rebuilt with the updated library.

## Method

[Raw samples](samples.json) include per-run compiler digests, modes, timings
and median absolute deviations (MAD). Measurements used an Apple M5 Pro
running macOS 27.0.1 on arm64, with Zig 0.16.0 for the source build.
The starting tree was `64bf2cd2bfc0b0a73ffe9f22ffa74d10a06e21de` plus local
changes. The executables were rebuilt as the stages landed. Each comparison
uses the same compiler for both arms unless the block-size experiment
explicitly rebuilds it. Compare arms within a trial. Other processes were
active and their load varied across trials.

The first run in each compiler mode measures cold cost and warms it up.
Later rounds alternate order. Library and byte benchmarks discard two
warm-ups per case and alternate or rotate order. A and B start in separate
temporary directories. Values below are medians, with MAD in parentheses
where shown. Single cold samples describe startup cost. They cannot establish
a speedup. Elapsed time includes process startup unless labeled kernel.
Peak memory is peak process RSS from `wait4`. Allocations come from
`runtime.memStats()` inside the program.

## Builds

The [runtime object cache](../../src/compiler/runtime_cache.run) stores an
isolated relocatable object. It fingerprints the compiler executable, target
and mobile API options, SDK manifest, native capabilities, runtime and library
sources, ABI layouts including generation settings, and template inputs.
Re-enumerating the input trees detects added, removed and backdated files.
A missing, corrupt or inaccessible entry triggers compilation. Concurrent
publishers use separate temporary files. The browser reactor, explicit
objects and standalone `build-runtime` keep their normal paths. Application
adapters and the application itself are built afresh.

The initial uncached `hello` edit took 4,049 ms. An explicit `build-runtime`
took 3,483 ms once and `build -c` plus `link` took 739 ms per edit. The
following paired measurements use the runtime-cache build of the compiler.
Each executable was run and its edited output or help text checked.

| Workload | Trial | Cold full / cached (ms) | Full edit (ms) | Explicit split edit (ms) | Cached edit (ms) | Unchanged full / cached (ms) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Hello | A | 6,466 / 7,404 | 6,468 (55) | 1,147 (13) | 1,228 (17) | 6,387 / 1,239 |
| Hello | B | 5,227 / 5,522 | 5,480 (73) | 989 (9) | 1,018 (16) | 5,572 / 1,008 |
| Local imports | A | 6,710 / 8,195 | 6,320 (125) | 1,121 (40) | 1,160 (10) | 6,173 / 1,202 |
| Local imports | B | 5,449 / 5,715 | 5,670 (83) | 1,017 (13) | 1,113 (3) | 5,691 / 1,059 |
| Compiler | A | 59,097 / 58,631 | 56,161 (1,323) | 60,288 (5,884) | 57,277 (7,470) | 61,825 / 55,267 |
| Compiler | B | 54,978 / 56,769 | 51,142 (1,650) | 46,432 (4,209) | 46,423 (3,062) | 46,852 / 44,174 |

The edited hello sped up 5.27× and 5.38×. The local app sped up 5.45× and
5.10×. The first compilation pays to enumerate inputs and publish the
object. The two-round compiler builds were noisy. The first trial was
slower on the cached edit. These samples alone do not establish a gain for
rebuilding a large application.

A second experiment on the final compiler enabled profiling for three
rounds of the hello workload. Full edits took 6,215 / 5,871 ms and cached
edits took 1,097 / 1,098 ms. Runtime compilation alone took 5,247 / 4,921
ms on full edits. Each warm edit recorded **zero** runtime compilations,
2 ms to read and validate the object and 91 / 76 ms to fingerprint the
inputs. Linking still took 744 / 746 ms. That makes the linker the largest
remaining part of this example.

We also measured edited builds of `src/compiler` with profiling enabled
for four alternating rounds per trial. Each round executed
the new compiler and verified the edited help text. Cold runs are stored
separately in the raw data.

| Trial | Full edit (ms) | Cached edit (ms) | Full runtime (ms) | Hit fingerprint + load (ms) | Cached lower / encode / link (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| A | 55,225 (1,891) | 51,509 (1,407) | 4,748 | 71 + 8 | 14,735 / 14,578 / 4,124 |
| B | 58,031 (3,292) | 50,566 (1,735) | 5,086 | 86 + 2 | 14,410 / 14,362 / 4,004 |

All eight cached edits avoided runtime compilation. Full application
checking, lowering, machine-code generation and linking still run for a
build. The median fell by 6.7% in A and 12.9% in B. In the last round of A,
the cached edit took 81.8 s against 69.6 s for the full edit. The amount
of runtime work avoided is consistent. The wall-time saving depends on the
program and the machine load.

## Test execution

The cache reuses the runtime object only. Every invocation builds the
selected test package once and executes the selected tests. The
[regression suite](../../tests/e2e/test_compiler_cache.py) also changes a
transitive helper, checks the expected failure and filter, and repairs it.
Five repeated invocations per trial gave these results.

| Tests | Full A (ms) | Cached A (ms) | Full B (ms) | Cached B (ms) |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 8,653 (99) | 4,584 (72) | 6,984 (42) | 3,850 (22) |
| 10 | 7,608 (139) | 4,205 (147) | 7,209 (36) | 3,956 (14) |
| 100 | 7,881 (27) | 4,694 (19) | 7,931 (55) | 4,675 (61) |

## Byte counting

The [installed client](../../benchmarks/performance/count_byte.run) counts
500,000 line feeds in 50,347,177 bytes. Python `bytes.count` supplies the
independent reference. The source loop and the portable SDK fallback retain
ordinary slice semantics. The compiler recognizes only the resolved SDK
declaration. It polls before taking a new checked window. The word path
isolates all eight lane matches without borrowing from adjacent lanes.
On ARM64 and x86-64, four 16-byte vectors accumulate up to 255 matches
per lane, then widen and reduce. WASI SIMD128 uses a mask and population
count. The final partial block uses exact bounded loads. The ARM64 inner
loop contains paired loads, comparisons, byte subtraction and a branch.
No call occurs inside that loop.

| Mode | Scan A / B (ms) | Whole process A / B (ms) | 7-byte call A / B (ns) | Wake-up p99 A / B (ms) |
| --- | ---: | ---: | ---: | ---: |
| Indexed loop | 909.47 / 1,130.97 | 938.82 / 1,159.65 | 143.6 / 177.9 | 14.02 / 21.58 |
| Word, 32,768 bytes | 9.75 / 11.56 | 31.65 / 37.09 | 122.7 / 141.9 | 14.03 / 19.76 |
| Packed, 4,096 | 0.913 / 1.013 | 22.74 / 27.81 | 123.1 / 143.3 | 14.02 / 19.62 |
| Packed, 8,192 | 0.898 / 0.868 | 22.74 / 27.00 | 123.3 / 140.5 | 14.02 / 19.92 |
| Packed, 16,320 | 0.838 / 0.822 | 23.87 / 27.35 | 124.2 / 142.2 | 14.02 / 20.71 |

The default had the lowest median scan time in both trials. The whole
command, including reading a warm file, improved 39.3× and 42.4×. Block
sizes were much closer once I/O was included. The short case repeats
50,000 calls inside the measured interval.

With `RUN_MAXPROCS=1` a competing task slept for 1 ms 160 times while
another kept counting for three seconds. The table reports the median of
three p99 delays **beyond** the requested sleep. Pending deadlines now
request preemption even when the runnable queue is empty. The scheduler
services the poller before requeuing the busy task. Trial B shows up to
1.09 ms more delay for 16,320 bytes than for 4,096. The timer tick and host
load dominate these observations. They are not latency guarantees.

ARM64 measurements are native on macOS. The [correctness tests](../../tests/bootstrap/count_byte.py)
also cover all byte values, offsets, stale slices, operand evaluation,
the fallback SDK, C export and WASI with and without SIMD128. Separate
Linux arm64 and emulated amd64 executions check scalar and packed results.
No Linux, Windows or WASI performance claim follows from those checks.

## Incremental checks

The [snapshot](../../src/compiler/check_cache.run) stores the outline of each
successfully checked file. Function and simple record IDs use file identity
and declaration order. Spans are relative to the file. On a fresh process
the resolver enumerates files and replays import positions for unchanged
sources. The checker reparses changed files to establish safe boundaries,
then [selects affected bodies](../../src/compiler/check_incremental.run).
It still parses necessary signatures and declarations. An unchanged graph
can return immediately.

A body change dirties that function. Signature changes, including receiver
and parameter ownership, also dirty callers and users of the function as
a value. The snapshot records simple numeric and boolean record layouts,
resolved method references and unsuccessful method lookups. Introducing a
method with the same name as a callable field can change dispatch.
In graphs with only free functions, the lexer also retains newly referenced
names even if the previous version did not use them.

The cache deliberately falls back to a complete check for changed file
sets, declaration order, imports, visibility, complex types and incomplete
dependencies. This includes changes affecting global initialization.
Embedded files, assembly inputs and lazily loaded contracts can disable reuse.
An unsuccessful partial check reruns the complete checker for identical
diagnostics, including suggestions and locations. `diagnostic-bodies` counts
that extra work. Only successful checks replace the snapshot. Builds always
lower current application bodies, including inline code and test helpers.

The synthetic package has 64 files of 32 functions with independent call
chains. Editing the constant in `f0` checks 1 of 2,048 bodies. Changing its
result to `bool` rechecks `f1` and locates the type error in that unchanged
caller. The real edit changes the help text in `src/compiler/main.run`.
It checks 1 of 1,883 bodies across 206 files. An immediate repeat checks
zero in both packages. The snapshots occupy 142,620 and 175,528 bytes.

| Input | Trial | Full cold (ms) | Cached cold (ms) | Full edit (ms) | Cached edit (ms) | Unchanged hit (ms) | Edit gain | Peak MiB, full edit / cached cold / edit / hit |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2,048 functions | A | 1,464.0 | 1,695.8 | 1,265.0 (18.5) | 158.6 (4.9) | 47.0 (1.4) | 7.98× | 25.2 / 43.9 / 25.9 / 22.6 |
| 2,048 functions | B | 1,171.3 | 1,408.2 | 1,192.2 (25.6) | 158.1 (3.5) | 42.5 (1.4) | 7.54× | 25.4 / 42.8 / 25.8 / 21.8 |
| Compiler | A | 12,928.2 | 13,584.3 | 13,404.7 (930.9) | 859.3 (32.8) | 49.3 (4.7) | 15.60× | 215.4 / 228.4 / 51.6 / 24.0 |
| Compiler | B | 15,845.0 | 16,254.6 | 18,544.8 (318.4) | 1,046.0 (10.6) | 70.5 (2.1) | 17.73× | 222.1 / 228.8 / 65.3 / 25.2 |

The baseline full check before implementation took 814 ms for the synthetic
edit and 12,495 ms for the compiler. Each trial above compares the two modes
of the updated compiler under the same host load. Separate loaded runs are
preserved as `check-scale-loaded-a` and `check-scale-loaded-b`. Their cold
full checks reached 17,743 and 4,670 ms during concurrent release testing.
Even in those runs the repeated edits took 453 and 224 ms with the cache
versus 1,487 and 1,400 ms without it.

## Library workloads

### JSON

The [client](../../benchmarks/performance/library.run) reads `id` from
1,024 objects containing nested discarded fields and checks the sum. Both
paths use the same iterative parser. `parseFields` validates the whole
document, decodes object keys and keeps the last value for duplicate keys.
Selected subtrees are complete. An empty selection yields empty objects.
`decodeFields` consumes one value and shares buffering and errors with
`decode`. Projection still buffers the current input value.

| Case | Full A / B (ms) | Selected A / B (ms) | Allocations full / selected | Allocated MiB full / selected | Peak MiB full / selected, A |
| --- | ---: | ---: | ---: | ---: | ---: |
| Array | 835.89 / 807.92 | 602.53 / 568.32 | 1,478,766 / 970,861 | 151.10 / 104.36 | 17.56 / 6.42 |
| NDJSON | 1,126.56 / 1,082.87 | 871.34 / 827.70 | 1,588,017 / 1,042,225 | 163.32 / 112.51 | 7.20 / 7.22 |

Projection saved 28–30% of the array time and 23–24% of the NDJSON time.
NDJSON releases each decoded record as it advances. Its peak RSS stayed
near 7 MiB, including a small increase in trial A.

### Regex

The filter follows at most 16 initial literal bytes along one mandatory
path in the compiled NFA. A branch, assertion or nonliteral stops it. It
skips impossible starts only with no active threads, checks shifted block
boundaries, and leaves match priority and captures to the original NFA.
It bypasses short inputs and disables itself when candidate bytes are
too frequent. The [benchmark](../../benchmarks/performance/library.py)
uses a temporary SDK with the prefix disabled as its control.

| Case for `(?P<word>NEEDLE):([0-9]+)` | Unfiltered A / B (ms) | Filtered A / B (ms) |
| --- | ---: | ---: |
| No matches in 32 KiB | 1,003.735 / 925.250 | 0.029 / 0.026 |
| Four sparse matches | 1,000.251 / 928.146 | 2.604 / 2.489 |
| 512 frequent matches | 291.065 / 293.687 | 280.259 / 281.540 |
| Short string | 0.723 / 0.785 | 0.728 / 0.781 |

These kernel times exclude regex compilation and startup. The absent case
is a synthetic best case. It skips millions of NFA allocations. Short
inputs showed no reliable improvement. The tests compare captures, empty
matches, invalid patterns and ordering with the filter disabled.

## Reproduction

Run from the repository root with Python 3 and the installed native SDK.
Each invocation creates a fresh temporary project. The tests and measurements
use the ordinary native backends. Run the commands twice with separate output
directories. Each script records the compiler digest and flags.

```sh
zig build -Doptimize=ReleaseFast
cc="$PWD/zig-out/bin/run"
dest="$(mktemp -d)"
for trial in a b
do
  out="$dest/$trial"
  mkdir -p "$out"
  for program in hello local compiler
  do
    rounds=5
    if [ "$program" = compiler ]
    then
      rounds=2
    fi
    python3 benchmarks/performance/compiler.py "$cc" --case "$program" \
      --rounds "$rounds" --modes plain,split,cached --out "$out/$program.json"
  done
  python3 benchmarks/performance/compiler.py "$cc" --case hello --profile \
    --rounds 3 --out "$out/hello-profile.json"
  python3 benchmarks/performance/compiler.py "$cc" --case compiler --profile \
    --edits-only --rounds 4 --out "$out/build-repeat.json"
  for size in 1 10 100
  do
    python3 benchmarks/performance/compiler.py "$cc" --case test --count "$size" \
      --profile --rounds 5 --out "$out/test-$size.json"
  done
  python3 benchmarks/performance/compiler.py "$cc" --case scale --rounds 7 \
    --profile --out "$out/scale.json"
  python3 benchmarks/performance/compiler.py "$cc" --case compiler --check \
    --profile --rounds 3 --out "$out/check.json"
  python3 benchmarks/performance/count_byte.py "$cc" --blocks --rounds 11 \
    --latency 3 --out "$out/bytes.json"
  python3 benchmarks/performance/library.py "$cc" --rounds 9 --rows 1024 \
    --out "$out/library.json"
done
```

For the original compiler, use `--modes plain,split` on the two small
programs and `--modes plain` for checks, without profiling. For phase-by-phase
build counts add `--profile` to the build comparison. The implementation
and further acceptance criteria are listed in the [goal](GOAL.md).

## Regression checks

On macOS arm64, the native test suite, bootstrap fixed point, seed
verification, runtime policy and 200 runtime tests passed. Generations 2
and 3 were byte-identical. The source seed checks a file twice with an
explicit cache directory. A separate runtime test verifies that releasing
one environment lookup preserves the other copy and the original value.
A clean build with the cache enabled passed all 234 end-to-end cases and
three examples. The command-line tests cover diagnostics and local package
loading. Concurrent builds produced reproducible output
with caching on and off. The SDK audit compiled all 66 public functions
and methods across `bytes`, `encoding/json` and `regex`. Five client tests
exercised these packages.

The byte counter also ran through the independent Zig module reader, which
lowers the operation to a scalar runtime call. The source Windows checks
cross-compiled binaries. WASI modules ran under Node. In a Linux arm64
container both `zig build test -Dsanitize=true` and a separate
`zig build test-runtime -Dsanitize=true` passed, including 201 runtime tests.

```sh
zig build -Doptimize=ReleaseFast verify-seed test-runtime-policy test-runtime test
zig build -Doptimize=ReleaseFast bootstrap-native comparison-sdk
RUN_CACHE_DIR="$(mktemp -d)" zig build -Doptimize=ReleaseFast test-e2e test-examples
zig build -Doptimize=ReleaseFast test-source-runtime test-source-corpus test-source-wasm test-source-windows
python3 tests/e2e/test_compiler_cache.py
python3 tests/e2e/test_incremental_check.py
python3 tests/bootstrap/count_byte.py --comparison-prefix zig-out/comparison --wasm
python3 tests/e2e/test_local_packages.py
python3 tests/e2e/test_rich_diagnostics.py
python3 tests/e2e/test_build_reproducibility.py
RUN_CACHE_DIR="$(mktemp -d)" python3 tests/e2e/test_build_reproducibility.py
python3 ecosystem/tools/stdlib_contracts.py --run zig-out/bin/run \
  --package bytes --package encoding/json --package regex
python3 ecosystem/tools/stdlib_audit.py --run zig-out/bin/run --require-callable \
  --package bytes --package encoding/json --package regex
```
