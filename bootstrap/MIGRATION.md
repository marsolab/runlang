# Native bootstrap audit

This audit follows [issue #188](https://github.com/marsolab/runlang/issues/188).
The starting tree on 2026-12-22 was `codex/self-hosted-native-cutover-review`
at `8d7c500`, including the uncommitted runtime migration. Only the earlier
work is in [merged PR #471](https://github.com/marsolab/runlang/pull/471).
Of 35 open issues, 19 were assigned to the package manager core milestone
(M14) and 11 to integration (M15). The compiler issue has no milestone.

## What the original build actually used

The starting checkout had 96 compiler files in Run and 51 Zig sources under
`src/`. The scheduler, event drivers, memory management, values and most
OS queries were already Run sources. The old C implementations and libxev
bridge had been removed locally. The inventory found 87 runtime Run files,
one generated Run data file, six templates, 67 generated headers and
translations, six assembly files and one handwritten, 19-line CPU header.

The original `build.zig` compiled the C snapshot with runtime units, ran
the resulting compiler to emit another C translation of the package and
used Zig to build it. The default application path still invoked a C
toolchain. The direct path sent a slot stream to the Zig helper and linked
a prebuilt SDK. On Apple Silicon the original native check passed and
reproduced a 1,885,035-byte executable with an empty `PATH`. The helper and
SDK were still reachable through absolute paths.

## Dependency order and completion checks

P0 covers the compiler, its runtime and the bootstrap. P1 covers cross
targets and interoperability. P2 covers the remaining tools and packaging.
Each row identifies the initial dependency and the check for its replacement.

| Component | Initial implementation | Dependency | Change made | Priority | Acceptance check |
| --- | --- | --- | --- | --- | --- |
| Seed | Generated compiler C and separate runtime inputs | Headers, translations, assembler, extra build steps | Bundle generated Run exports and host context assembly in one reviewed file | P0 | A single host C invocation with only `bootstrap/run.c` produces generation 1 |
| Frontend and driver | Run parser, checker, ownership and IR | Default C generation and external driver | Make `stage1/native_driver.run` the production driver and add `run install` | P0 | A source tree stripped of C, headers, assembly and objects installs generation 2 |
| Instruction selection | Run slot stream | Zig machine encoders in `run-tools` | Lower slots, calls, spills, fixups, debug records and inline assembly in `machine_*.run` | P0 | A relocated compiler rebuilds its own package with no helper |
| Linking | Zig object readers and executable writers | SDK images, external linking and signing tools | Read objects and archives in `object_*.run`, resolve imports, emit Mach-O, ELF, PE and Wasm and ad hoc sign Mach-O in Run | P0 | Direct output and object round trips work. Invalid inputs preserve earlier output |
| CPU and memory primitives | CPU query in C, freestanding Run core and scalar kernels | Platform macros, Zig instruction encoder, C cross builds | Express the query in `headers/cpu_count.run`, encode CPU instructions, fold and inline word operations | P0 | Check Windows and POSIX results, feature predicates, overlap and inaccessible page boundaries |
| Hosted runtime | Run in `src/runtime/system/` and target units | C layouts, TLS, header macros, atomics, callbacks and OS wrappers | Direct raw ABI lowering, versioned target layouts in source control, OS entry and platform bindings in Run | P0 | Check layout probes, allocation balance, stale references, stack growth, channels, timers, files, processes and OS errors |
| Task stacks | Target assembly and sanitizer glue | External preprocessing and assembly | Emit context transitions in the native writers. Use cooperative continuations and linear-memory stacks on WASI | P0 | Switch stacks and transfer channel packets without preassembled inputs |
| SDK and public ABI | Translated C objects, SIMD templates and generated headers | Python assembly of SDK inputs, external archiver and linker | Emit archives, shared libraries, import libraries and typed wrappers in Run. Retain generated public declarations for C clients | P1 | Independently compiled clients work with both the platform linker and Run |
| Cross compilation | Target-specific comparison writers and SDKs | Mobile sysroots, startup objects and WASI libc | Install 14 source ABI profiles. Add 32-bit Android writers, Preview 1 imports and a standalone Wasm mode | P1 | Compare source installations and object formats, then link and run clients where available |
| Editor, debugger, browser | Zig adapters | External helper and browser driver | Move formatting, LSP, DAP and playground entry points to Run | P2 | Check golden formatting, protocol sessions, debugger stops and an import-free browser module |
| Distribution and tests | Zig build, C clients and Python utilities | Mixed production and comparison prefixes | Isolate comparison tools under `tests/reference/` and `zig-out/comparison`, install the production compiler and sources together | P2 | Relocate a distribution, hide its libraries and headers, then compile and execute an application |

## What remains on disk

* **Production.** The compiler has 164 Run sources in `stage1/`. The runtime
  inventory reports 111 Run files, one generated Run data file, six templates
  and 14 ABI descriptions. A normal installation includes the compiler,
  runtime and standard library source, target layouts and package metadata.
  See [the runtime dependency map](../src/runtime/README.md).
* **Bootstrap and C interoperability.** `bootstrap/run.c` is a generated
  snapshot. The 68 generated C headers and translation fragments under
  `src/runtime/` serve snapshot maintenance, independent comparisons and
  C interoperability. There is no handwritten runtime C header or translation
  unit. The explicit `--emit-c` and `--emit-c-only` commands remain available.
* **Assembly.** `run_context_{amd64,arm64,armv7,i386,win64}.S` supply context
  switches to the comparison build and supported seed hosts.
  `run_link_ubsan.S` is comparison-only. Native compilation needs none
  of these files. It encodes the necessary instructions directly.
* **Controls.** `build.zig`, `build_tools.zig`, the Zig runners and 45
  comparison sources in [tests/reference](../tests/reference/README.md)
  support verification. The runtime test directory has 19 C clients and
  one harness header. C benchmarks and ABI fixtures stay independent of
  the implementation. The retired frontend and six former production
  adapters live in `archive/stage0/`.
* **Maintenance tools.** Python regenerates the seed, compatibility headers,
  SIMD specializations and decimal tables, assembles playground inputs and
  drives cross-target tests. The mobile wrapper delegates installation
  to Run. The optional `src/runtime/run_gdb.py` supports GDB sessions.
  Interactive debugging needs a debugger. Signed publication and
  notarization require the release tools and credentials.

Count the runtime groups with `python3 benchmarks/runtime/inventory.py --json`.
The native executable imports system APIs. A separate Run shared
library is needed only for clients that explicitly link it.


### Inventory outside the runtime

Counts include source, tests and archives in this checkout, excluding
build directories and local caches.

| Kind | Files | Role |
| --- | ---: | --- |
| Zig | 85 | 32 archived sources, 45 comparison tools, `build.zig`, `build_tools.zig`, four runners in `tests/{debug,e2e,examples,linker}`, `benchmarks/bench.zig` and the isolated `test_list.zig` example |
| C translation units | 66 | One generated seed, 19 runtime tests, 15 benchmarks, 30 bootstrap, native code, generation and policy probes under `tests/`, and the generated tree-sitter parser |
| Headers | 50 | 44 generated runtime headers, one runtime test harness, two benchmark headers and three editor parser headers |
| C translation fragments | 24 | Generated SDK and bootstrap data |
| Assembly | 7 | Six runtime files described above and `tests/bootstrap/context32/registers.S` for ABI verification |

The previous Zig comparison paths and SDK translations are maintained to
run the existing tests and to keep the C export option available. The
Run-only installation contains no Zig files, C translation units, headers,
object files, assembly files, libraries or `run-tools` executable.

## Reproduce the isolation checks

Start with the [shell bootstrap](README.md#from-a-fresh-checkout) in a new
checkout. Generation 1 is a host build of the 10,800,940-byte snapshot
(SHA-256 `c13a292a18c73dd871c674cc6a2e59387b4b8225b21cc189cb9be5e5adfa4872`).
Only generation 1 uses a C compiler. From here an installed Run can build
its successor with `run install --prefix next .` or build the compiler
package with `run build -o next/bin/run stage1` against installed sources.

The following checks isolate different dependencies.

* `zig build -Doptimize=ReleaseFast bootstrap-native` gives each generation
  a fresh home, temporary directory, source tree and empty search path.
  It checks system imports, the complete file inventory and every executable
  byte. It edits the runtime to change observable behavior, adds invalid
  prebuilt libraries, then breaks the runtime source and requires an error.
  It also checks that a separately supplied runtime object remains usable.
* On Linux, `sh tests/native_codegen/source_linux.sh` in a disposable glibc
  container goes further. After the seed build, the chroot has no toolchain,
  shell or SDK. The test runs as an unprivileged user. It removes generation 1,
  changes ownership of the source installation and builds generation 3 with
  only the system loader, libc, libm, libdl and libpthread. It removes
  generation 2 before building two applications.
* `python3 tests/native_codegen/source_sdk.py --seed run-out/bin/run-seed --compiler run-out/bin/gen3`
  compares native SDKs with and without C headers. The test copies the
  executables into fresh directories without installed libraries. It also
  checks each exported product and header. Both generations compile an
  example into an object and link it against the new archive with implicit
  runtime lookup disabled. The object and resulting image must match.
* `python3 tests/native_codegen/source_wasm.py --compiler run-out/bin/run-seed --prefix run-out --bootstrap`
  uses Node as a Preview 1 host. The cross-built compiler compiles and runs
  the hello example and rebuilds the compiler package inside WASI. It must
  reproduce the starting module. Add `--zig zig` for independent object
  interoperability checks.

The test runners use Python, a shell, Node, platform inspection tools or
independent C client compilers as indicated. The production compiler invokes
none of these to build a program.

## Target receipts

These SHA-256 values identify the compiler images built from this revision.
The first generation uses the local host ABI. A cross-build and a native
rebuild for the same target must produce the same file. Generations 2 and 3
were compared byte for byte on the hosts in the execution column.

| Target | Bytes | SHA-256 | Execution |
| --- | ---: | --- | --- |
| aarch64-macos | 5,748,651 | `dde405c702b1deb0705a8cd9444e6e9fb74c3423f48e8b34e7a9129617c5a663` | Apple Silicon |
| x86_64-macos | 8,473,115 | `60cad21e9f849cf8203bbf74e6fd96942e655f7afb0da3a1a4b5f1bffa13e17b` | Cross-built and linked only |
| aarch64-linux-gnu | 5,815,317 | `3c9fa8d100b42b286c420dd28aa249d6d91d351b5e3ff62f9f42d1190c92215c` | Arm64 glibc container |
| x86_64-linux-gnu | 8,428,113 | `15544622a51720ec0d42251b2686f8cad9a5ade16592bc7ef8a37cbdc1fc8dd2` | Emulated x86-64 glibc container |
| aarch64-windows-gnu | 5,615,104 | `1ccf8d47941e1d7bf9bb97b9f19df771ce4add5bf5f5edd85513b2f2a2047779` | Arm64 Wine |
| x86_64-windows-gnu | 8,474,112 | `140ea44d00f7e70edb0179a7b86f82e0166c77385536600a13a2ed5dd73dbd3c` | x86-64 Wine |
| wasm32-wasi | 4,380,923 | `fdc24b171fae7aaea434ac16396a4b327a10d74e5def86f3d139d8003b9bf860` | Node WASI Preview 1 |

The seven mobile profiles provide libraries. There is no standalone mobile
compiler installation. One source installation also builds import-free
`wasm32-freestanding` programs and the playground, which needs no hosted SDK.

## Verification by platform

| Scope | Compilation and linking | Execution and limits |
| --- | --- | --- |
| macOS | Both Mach-O targets and both slices of the universal compiler and libraries, native object and archive link, ad hoc code signature | Arm64 host. No Intel execution environment. The universal DMG passed `hdiutil verify`. Release signing and notarization were not performed. |
| Linux | Both ELF64 targets, position-independent executables, independent archive, shared library and object clients | Both glibc containers completed the source bootstrap. The Linux sanitizer run instruments the comparison runtime on Arm64. |
| Windows | Both PE32+ targets, COFF objects and import libraries, 726 public DLL exports on each architecture | Wine on each architecture ran 177 runtime tests and 28 clients, including platform and Run links. No Windows hardware run. |
| Android | Arm64, Armv7, x86 and x86-64 objects and shared libraries. Independent NDK clients link with unresolved symbols rejected | Two ABI probes and 21 programs per target in Bionic guests. Both 64-bit guests also ran each program with GWP-ASan sampling every allocation. The 32-bit guests use QEMU. No device run. |
| iOS | Arm64 device, Arm64 simulator and x86-64 simulator builds. Xcode clients linked both ABI probes and 21 programs per target. Signatures checked | No device or installed simulator runtime. The clients were not executed. |
| WASI | Hosted and freestanding objects, archives, standalone modules and independent `wasm-ld` links | Preview 1 via Node. The corpus matched 155 programs, rejected 61 invalid inputs and diagnosed both unsupported process cases. |
| Browser | Import-free playground module built using the Run compiler | Five operations, both examples and repeated edits checked in Node. The site test suite ran without a CMS. |

`.github/workflows/platform-verify.yml` adds execution on hosted runners for
the rows above that lack it. **Pending first run:** the workflow has not run on
GitHub, so none of it is a result yet. It bootstraps from `bootstrap/run.c`
natively on `macos-15-intel` and compares generations 2 and 3. An Arm64 runner
cross-links x86-64 macOS programs and the x86-64 compiler, which the Intel
runner then executes, rebuilding itself to the native bytes. `macos-15` and
`macos-15-intel` boot an iOS Simulator and `simctl spawn` the Run-built
libraries with signatures checked. `windows-latest` and `windows-11-arm` run the
compiler, the source runtime, the DLL and C clients and the program list on
Windows hardware without Wine. Each job uploads a JSON receipt from
`tests/platforms/`. A physical iPhone and a physical Windows PC stay unverified.

`tests/native_codegen/runtime/probe.py` matched all 2,175 entries across the
14 system profiles. For mobile verification, run
`python3 tests/native_codegen/source_mobile.py --compiler run-out/bin/gen3 --prefix run-out --target aarch64-ios`
with Xcode, or select an Android triple with `ANDROID_NDK_HOME` set.
`--bionic-sdk DIR` enables execution with a prepared guest. These SDKs
provide independent callers and execution environments. Compiling Run
code for those targets requires only the target layouts.

The Android x86-64 guest occasionally exited with SIGSEGV in Bionic's
`android_unsafe_frame_pointer_chase`. GWP-ASan calls it to record sampled
allocations and frees. Without overrides one process in 128 enables
GWP-ASan and one allocation in 2,500 is sampled. x86-64 libc has no frame
pointers. Its GWP-ASan free path leaves the address of its thread-local
state in `rbp`. The walk follows any frame below the thread's `stack_top`.
On the main thread that is `argv`, and the static TLS mapping lies below
the main stack. On a Run task stack below both, the walk took the TLS
address as a frame and read eight bytes past the mapping. An NDK client
without Run code faults the same way when it frees sampled memory on an
mmap'd stack on the main thread. It does not fault on the main stack or on
a pthread, whose TLS lies above its `stack_top`. Arm64 libc keeps frame
pointers and was not affected.

On Android, `runStart` now runs the boot worker on a thread created by Run
and the calling thread waits for it. Issue
[#472](https://github.com/marsolab/runlang/issues/472) has the evidence.
`--gwp-asan` in `matrix_bionic64.py` sets `GWP_ASAN_SAMPLE_RATE=1` and
`GWP_ASAN_PROCESS_SAMPLING=1`, which makes the fault deterministic. The
mobile source test runs each 64-bit Android program with and without it.
On x86-64 it first checks that `bionic_gwp_control.c` still faults. The
previous runtime failed 18 of 21 programs with GWP-ASan. Its
`memory_buffers.run` client failed 16 of 3,000 launches without it. With
the change the same caller passed 3,000 launches and then 1,000 with
GWP-ASan. In the Docker x86-64 guest, run
`python3 tests/native_codegen/matrix_bionic64.py SDK_DIR x86_64-linux-android CALLER --source-runtime --repeat 3000 [--gwp-asan]`.
The JSON receipt beside the caller records the failing repetition and guest
status. The manual `android-device.yml` workflow repeats the check on an
x86-64 emulator with `tests/native_codegen/android_device.py`.

## Control suites

* `zig build test`, `test-e2e`, `bootstrap`, `verify-seed`,
  `test-stage1-parity`, `test-runtime-policy`, `test-runtime`,
  `test-native-codegen`, `test-native-corpus`, `test-linker`,
  `test-linker-parity` and `-Doptimize=ReleaseFast bootstrap-native` use
  Zig 0.16.0 as the test runner. The end-to-end suite covers 218 inputs.
* The production source tests are separate. On macOS Arm64, the native
  corpus matched 157 programs and rejected 61 invalid inputs. Each of
  `runtime.o`, `librunrt.a` and the shared runtime passed the 194-case
  ABI and stress suite on macOS Arm64 and both Linux architectures.
  Independent clients exercise maps, slices, path handling, interfaces,
  aggregate values and nested owner replacement with both linkers.
* The frontend suites compare 387 token and 536 AST observations. The
  formatter matches nine golden files. LSP and DAP protocol tests run
  without installed tools. Real breakpoints use LLDB on macOS and GDB on
  Linux. The editor and debugger adapters are Run programs.

### Standard library boundary

Run `python3 tests/e2e/test_stdlib_checks.py` to check all 94 non-test
sources and exercise native builds. To see just the package-by-package
measurement, append `StdlibChecks.test_shipped_objects`. It builds each
directory with `run build -c --no-dce` and an empty `PATH`, prints the
first diagnostic for failures and checks the required package list.

The original audit started with 44 passing packages. The self-hosting
cutover reached 66. Support for defaults, boxing and SDK calls raised
that to 82. Native `os`, `net` and the crypto algorithms brought the native
compiler to **96 of 96** independent objects: the original 92 packages and
four internal crypto helpers (`b2core`, `bigmod`, `field25519`, `nistec`).
Requiring a C side output as well gives 57, including `io` and
`crypto/argon2`.

Empty record literals now initialize zero values alongside declared defaults.
Native dynamic values can carry slices, maps and function signatures.
Referenced SDK globals share the module's initialization order. Selected
SDK functions use checked Run bodies while keeping their existing contract
types, including `hash.Hash32`. The native fixtures exercise these paths,
descriptor output, FNV checksums, stream bytes and a terminating panic.

The eight additional public objects are `crypto`, `crypto/argon2`, `crypto/ecdh`,
`crypto/ecdsa`, `crypto/ed25519`, `crypto/rsa`, `crypto/scrypt` and
`crypto/x25519`. Fixed-array stores now update the original array.
The native gate [checks published vectors](../tests/e2e/stdlib/crypto_vectors.md)
for SHA-2, BLAKE2b, BLAKE3, PBKDF2, HKDF, scrypt, Argon2d/i/id, X25519,
Ed25519, Poly1305, ChaCha20-Poly1305, XChaCha20-Poly1305 and JWT signatures.
See the [security notes](../stdlib/crypto/SECURITY.md) for the validation
and timing limits.

Run `python3 tests/e2e/crypto_findings.py --required` for the six new
conformance drivers. Omit the flag to also run the pending ECDH, ECDSA
and RSA probes. Those three implementations still return incorrect bytes.
JWT rejects RS and ES methods as unsupported.

The required set includes `os`, `net` and `crypto/tls`. Native file methods
use the existing descriptor, metadata and directory services plus target
bindings for open, seek, environment variables and path operations. The
executable tests cover filesystem changes, arguments, environment variables
and errors. A Python loopback peer tests IPv4, hostname resolution, IPv6
when available, byte transfer and refused connections. `net.listen` remains
unimplemented. The comparison C export reports an error for native-only
socket calls. WASI Preview 1 reports unsupported outbound TCP.

**TLS is incomplete.** Native TCP now reaches the placeholder TLS code.
Record processing returns an error and both client dial functions close
the transport on handshake failure. This package cannot establish an
authenticated or encrypted connection.

The object count measures lowering. It does not certify entire APIs or
cryptographic algorithms. Some library bodies are incomplete. Applications
can still use individual operations such as OS file access and formatting
through runtime intrinsics.

`python3 tools/stdlib_audit.py` measures what programs can call. It builds a
native program that calls every public function of every catalog package. A
call to an SDK contract (a plain `packages.txt` line) that is not allowlisted
in `nativeContractBody` fails with `unsupported external function in native
code`, even in packages that pass the object gate. The tool also flags stub
bodies. `docs/stdlib/backlog/README.md` lists, package by package, what
remains. Each `docs/stdlib/backlog/<package>.md` is a self-contained
implementation assignment.

## Local performance sample

On Apple Silicon, `zig build -Doptimize=ReleaseFast bench-runtime` and
`bench-comparison-runtime` produced the two executables. Eleven alternating
timed pairs after one warmup, with `RUN_MAXPROCS=1`, gave the following
medians in nanoseconds per operation. The benchmark client is the same for
the native and translated runtime. These are local measurements, not a
cross-platform performance guarantee.

| Operation | Native | Translated | Native ÷ translated |
| --- | ---: | ---: | ---: |
| `memcpy_31` | 2.41 | 0.94 | 2.56 |
| `memcpy_4096` | 38.15 | 104.55 | 0.36 |
| `spawn` | 4,464.88 | 4,420.09 | 1.01 |
| `context_switch` | 48.08 | 13.07 | 3.68 |
| `channel_throughput` | 25.13 | 11.04 | 2.28 |
| `work_steal` | 17.92 | 5.64 | 3.18 |
| `scheduler_throughput` | 37.88 | 36.63 | 1.03 |
| `poll_delivery` | 33,000 | 34,000 | 0.97 |

The self-built compiler needed about 57 seconds for generation 3 in the
isolated macOS test. Generation 1 produced generation 2 in about 9 seconds.
The native runtime still has measurable small-operation and scheduler
overhead. This does not affect the independence of its build chain.
