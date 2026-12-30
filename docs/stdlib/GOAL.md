# Standard library release goal

Track the work in [#473](https://github.com/marsolab/runlang/issues/473)
and the [package issue directory](backlog/README.md). The goal is a usable
and tested public API across all shipped packages. Keep the historical
621 of 1,493 baseline comparable by reporting packages under `/internal/` separately.

## Prerequisites

The Python interoperability suite calls the `zstd` CLI to generate
reference frames, train a test dictionary and decode Run's output.
It also calls `openssl` for independent signature and chain checks.
Both tools are required by the test runner. Loopback TLS checks require
Python with SSL support for TLS 1.3. Set `RUN_TLS_PYTHON` to its executable
if the default Python uses an older SSL provider. The tests generate
disposable certificates and do not contact external hosts.
The native library runs without these tools. The harness also uses a host
C compiler for the bootstrap, Clang to check supported C exports and
Node.js to run WASI fixtures. Use Zig 0.16.0 for the repository build
and comparison tests.

Use Python 3.13 with the independent HTTP/2, HPACK and gRPC peers.
Install them in a dedicated environment. Missing peers fail the checks.

```sh
python3.13 -m venv .zig-cache/protocols
.zig-cache/protocols/bin/python -m pip install --only-binary=:all: -r tests/e2e/stdlib/protocol-requirements.txt
.zig-cache/protocols/bin/python -m pip install --only-binary=:all: gmpy2==2.3.2
export RUN_PROTOCOL_PYTHON="$PWD/.zig-cache/protocols/bin/python"
export RUN_TLS_PYTHON="$RUN_PROTOCOL_PYTHON"
export RUN_H2SPEC="$PWD/.zig-cache/h2spec"
go -C tests/e2e/stdlib/h2spec build -mod=readonly -trimpath -o "$RUN_H2SPEC" github.com/summerwind/h2spec/cmd/h2spec
```

Build the standalone HTTP/2 conformance tester with the Go version from
`tests/e2e/stdlib/h2spec/go.mod`. Prepare dependencies before running offline.
Keep `RUN_H2SPEC` and interpreter overrides absolute. Credentials and
network access to remote services are unnecessary during verification.
The extended math check uses gmpy2 and MPFR in the protocol environment.
Set `RUN_MATH_PYTHON` to another absolute Python path to isolate it.
Ordinary library tests read the checked-in reference vectors.

## Release criteria

- Every public function and method compiles from a native importing program
  using an installed SDK and an empty PATH. Preserve existing APIs. Count
  failed probes and unnameable receivers explicitly. A standalone object
  build only tests the implementation in isolation.
- Execute native clients with independent expected results for each API.
  Cover empty and malformed inputs, bounds, overflow, errors and recovery,
  repeated calls, partial I/O and concurrent use where applicable. Include
  interoperability vectors for codecs, protocols and cryptography.
- Resolve placeholder behavior before enabling a package. Preserve error
  contracts, document target restrictions and report unsupported operations
  explicitly. Review security-sensitive implementations separately.
- Keep source checks, native objects, supported C exports and existing
  end-to-end fixtures green. Verify on each supported target before claiming
  support there. Keep compilation counts separate from executed test results.

## Order of work

Start with the dependencies of other packages, including I/O, encodings,
numbers, errors and testing. Exercise them through ordinary imports, then
use them in higher-level formats, networking and application libraries.
Retain package-specific acceptance criteria and outstanding work in the
linked issues. Count behavioral coverage only for executed assertions.

## Reproducing the original audit

The fixed list in `api-baseline.tsv` records 621 successful and 872
unconfirmed calls at `73847f17238d3b6968a8ab5488fa132d2aa00127`. The replay
compares each package, receiver and name. The four internal crypto packages
are tracked separately. The original compiler diagnostics are indexed by
message in `original-diagnostics.json`. Line and column prefixes in the
generated main program and machine-specific SDK paths are stripped.

From the repository root on a supported native bootstrap host, use a fresh
directory for the historical tree and its installation.

```sh
work=$(mktemp -d)
git archive 73847f17238d3b6968a8ab5488fa132d2aa00127 | tar -x -C "$work"
(
    cd "$work" &&
    python3 bootstrap/native.py --prefix "$work/sdk" &&
    RUN_MAXPROCS=1 python3 tools/stdlib_audit.py --run "$work/sdk/bin/run" --out "$work/results"
)
python3 ecosystem/tools/stdlib_audit.py --verify-replay "$work/results/stdlib_audit.json"
```

| Original diagnostic | Calls | What to check |
| --- | ---: | --- |
| Native compiler rejected the external function | 832 | SDK package binding, native body and behavior of the imported call |
| Probe named a private receiver | 37 | Reach the method through its public constructor or interface |
| SIMD arguments | 2 | Use integer literals for shuffle and a vector type for broadcast |
| Unsupported native expression in `context.TODO` | 1 | Build and execute the client on the current SDK |

A diagnostic describes why the original client failed to compile. It cannot
establish how much of the body needs implementation. In particular the
cipher and ChaCha20-Poly1305 probes now use the public factory results
without exposing private implementation types.

## Guarding progress

```sh
python3 tests/e2e/test_stdlib_audit.py
python3 ecosystem/tools/stdlib_audit.py --check-regressions
```

The second command checks the installed library against the source tree.
It reports both original cohorts, newly added names and internal entries.
`compile-progress.json` lists the exact outstanding calls and additions.
For a newly callable API remove its name from `unconfirmed` after a
successful import probe. List new public names under `added`. The guard
fails on any removal, new failure or stale entry. A new passing call cannot
offset a lost one. The historical inventory stays fixed.

The release gate is stricter. Run
`python3 ecosystem/tools/stdlib_audit.py --require-callable` on the full
installation. Every name must compile, even if it appears in the progress
file. A passing compile check alone leaves the behavior gate open.

Check each public call again as the only probe in a fresh importing program.

```sh
python3 tests/bootstrap/sdk_call_parity.py --require-callable --out .zig-cache/stdlib_audit/stdlib_calls.json
```

Both `run check` and `run build -c` must accept each probe, with a
nonempty object on disk. The release runner matches every name and
signature in this file against the executable import audit. It rejects
missing calls even when both compiler commands give the same diagnostic.

## Native behavior checks

`tests/e2e/stdlib/contracts.json` pairs each reviewed set of expectations
with the importing Run client and the Python test that asserts its output.
Use a package-qualified function or a receiver and method within a package.
A callback passed to another function must also appear in `callbacks`.
Only register a symbol after checking the receiver and the expected results.
A source match alone cannot establish that a branch ran.

```sh
python3 ecosystem/tools/stdlib_contracts.py --inventory-only
python3 ecosystem/tools/stdlib_contracts.py --package encoding/toml
python3 ecosystem/tools/stdlib_contracts.py --jobs 2
python3 ecosystem/tools/stdlib_contracts.py --jobs 2 --require-complete
```

The first command checks references without executing clients. The second
selects matching tests. The third runs the entire standard library suite,
including package builds and integration tests. The final command blocks a
release when any public name lacks passing evidence. These checks require
the same installed SDK as the compilation audit. Use `--run PATH` and
`--out DIR` to isolate installations and results.

The full execution report is `.zig-cache/stdlib_audit/stdlib_behavior.json`.
Inventory and partial runs use separate filenames. The report distinguishes
missing contracts, absent API, unexecuted, skipped and failed tests. Each
API requires every registered test to pass. An expected failure, skip,
changing input or failure in a separate build test blocks the full run.
The SHA-256 covers the compiler, SDK, sources, clients and test inputs.
Run the independent trace on the same compiler and SDK.

```sh
python3 ecosystem/tools/stdlib_trace.py --jobs 2
```

The trace driver creates a temporary compiler. It marks direct call sites
and the entry of callbacks and interface methods, separately for each
registered client. A missing marker, a failed test or a changed SDK fails
this check. The unmodified compiler must pass the behavior suite too.
A marker confirms reachability. Assertions check the result.

## API and compatibility review

Keep all original names. [The signature ledger](api-changes.json) records
changes from the replay by receiver, arguments and result. The audit
compares the reconstructed original signatures with a fixed hash. It
rejects undocumented changes and obsolete entries. [The progress file](compile-progress.json)
tracks additions outside the original denominator. Review [warnings from
the source scan](api-review.md) against registered tests. Never edit source
to hide a warning or count the heuristic as an execution result.

- Public fields on anonymous records expose returned data. Changes labeled
  `existing` were already present when this implementation pass began.
- TOML accessors return optionals and `toml.Value` carries the parsed data.
  `fnv.new128` and `fnv.new128a` return `hash.Fnv128`.
- `template.must` accepts `!Template`. Both `must(t)` and `must(parse(s))`
  work. Update references to its function type.
- `signal.notifyContext` returns `signal.Notification` with `done` and a
  `cancel()` method. Code storing the old function field needs migration.
- `unsafe` layout queries accept types. Use either `cast(p)` or `cast(T, p)`.
  The `#embed` directive binds a typed variable and `Dir.fsys()` adapts
  a directory to `io/fs`.
- The message signing defaults, supported protocols and certificate checks
  are described in [the crypto notes](../../src/library/crypto/SECURITY.md).
  Keep independent interoperability and malformed-input checks separate
  from any machine-code or external security assessment.

Run `python3 ecosystem/tools/stdlib_reference.py` to verify the signature
reference and package guide headings. Regenerate after review with
`--write`. The full behavior suite builds the Run examples in the design
and package guides directly from Markdown. It checks the output of standalone
programs, compiles library examples to native objects without calling remote
services and builds the freestanding memory example without the runtime.
Use `python3 tests/e2e/test_stdlib_checks.py StdlibChecks.test_documentation_examples`
for this check alone. Review behavior descriptions against the contracts.

## Operational checks

| Requirement | Evidence needed for the candidate | Stop release when |
| --- | --- | --- |
| Complete inventory | Replay, two original cohorts, additions and internal imports retain independent counts. Check and emit an isolated object for every public call | A name, type decision, object or original diagnostic cannot be accounted for |
| Native execution | Every registered case passes on the production compiler and its trace has every expected visit | A result differs, hangs, is skipped or has no assertion |
| Library test discovery | Match the named tests and legacy functions in every `*_test.run` source with the verbose test log | A source test is missing or any test is skipped |
| Compiler and embedded library | Rebuild the compiler from its sources and the browser module from the installed SDK. Run the browser fixtures | Compiler generations differ, the shipped module is stale or a browser fixture fails |
| Package builds | Check and build every package without dead-code elimination. Clang must accept each supported C translation | A package fails, a supported export regresses or an expected rejection leaves a partial file |
| Lifetime and errors | Exercise EOF, partial I/O, repeated close, cancellation, deadlines, cleanup after panic, and shutdown with active requests | A fixture exceeds its timeout, leaks its listener, crashes unexpectedly or reports an ownership error |
| Interoperability | Run independent compression, certificate, signature, TLS, HTTP/1, HTTP/2 and gRPC peers on local inputs. Require all strict h2spec cases | Any peer result, required negative case or conformance case fails |
| Extended checks | Verify MPFR values, Base64, streaming gzip, DEFLATE and Zstandard encoding and long TLS transfers | A case below fails, times out or is absent |
| Repeatability | At least two independent clean runs on every claimed host with a single archive hash | A required check is absent, evidence changes, builds differ on one host or observable results differ across hosts |

The C diagnostic list in `tests/e2e/test_stdlib_checks.py` is specific to
the optional C translation. Native object emission and native import
checks must pass for all of those packages. A cross-build does not prove
execution on the target. Record toolchain, host, emulation where used and
remaining limitations in the release report.

The release runner executes `tests/e2e/stdlib/operations.py` separately
after tracing, with the installed, uninstrumented SDK. For a local run use
`RUN_COMPILER="$PWD/zig-out/bin/run" "$RUN_PROTOCOL_PYTHON" -u tests/e2e/stdlib/operations.py -v`.
Use `RUN_MATH_PYTHON` as the interpreter if configured.

- Compare 100,113 operand pairs with the MPFR oracle at 185-bit precision.
  Require exact results for rounding, square root, modulus, remainder,
  min, max and sign operations. Other finite results may differ by at most
  one unit in the last place. Check infinities and NaNs separately.
- Decode a 64 MiB member of zeros through a 4 KiB buffer. Check each byte,
  the final count and repeated EOF without collecting the decoded member.
- Encode and decode 10 MiB of seeded binary data with standard Base64 in
  under two seconds, excluding file I/O. Check the decoded bytes in Run
  and compare the encoded bytes with Python.
- Encode 16 MiB of seeded random input at DEFLATE level 6 and at Zstandard
  level 3 in under 20 seconds each. Include the file reads and writes in
  this time. Check all bytes with independent decoders outside each timed
  interval.
- Exchange 10 MiB each way on a single connection per TLS 1.2 suite with
  an independent Python peer. Exercise ChaCha20-Poly1305 and AES-128-GCM,
  one-byte I/O, record boundaries, the exact contents and close alerts.

## Freeze and verify a candidate

Run this from the checkout after replaying the original audit above.
Use a new output directory outside the source inventory. Review the
tracked and nonignored untracked files first. The archiver includes both,
normalizes ordering, timestamps and permissions and refuses linked or
missing sources. The archive SHA-256 identifies the exact input even in a
checkout with local edits. An upstream commit alone cannot identify it.

```sh
set -eu
rc=$(mktemp -d)/run-rc
digest=$(python3 ecosystem/tools/stdlib_release.py freeze --out "$rc")
for n in 1 2; do
    python3 ecosystem/tools/stdlib_release.py verify \
        --archive "$rc/candidate.tar" --sha256 "$digest" \
        --replay "$work/results/stdlib_audit.json" --jobs 7 --out "$rc/run$n"
done
python3 ecosystem/tools/stdlib_release.py compare --sha256 "$digest" "$rc/run1" "$rc/run2"
```

Only run trusted archives. Each verification extracts new sources, uses
an empty home and temporary directory, clears ambient SDK overrides,
bootstraps from the seed and compares compiler generations 2 and 3.
It checks the replay, documentation and browser module before running
the audit, native tests, uninstrumented behavior, trace, extended checks
and per-call object builds. Each result directory contains logs, per-API
reports and `verification.json`.
The latter records tool hashes, compiler hash, peer versions, elapsed times
and evidence hashes. Retain failed attempts when investigating failures.

For another host transfer the same archive, digest and replay. Extract
`ecosystem/tools/stdlib_release.py` from the archive and run that copy.
Pass all result directories to one `compare` call. It checks the evidence
again, rejects duplicate run IDs and compares build identities within a
host and API outcomes across hosts. Give the comparison the planned host
list so a missing host cannot go unnoticed. For example, a matrix covering
macOS on Apple silicon and both 64-bit Linux architectures uses
`--require-host Darwin-arm64 --require-host Linux-aarch64 --require-host Linux-x86_64`.
Record any use of emulation separately. Re-freeze and repeat after any
source change. Review remaining defects and target-specific checks before
release. Verification does not publish anything.
