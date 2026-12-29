# Bootstrapping Run

The starting point is one generated file, `bootstrap/run.c`. It includes the
compiler, a snapshot of its Run runtime and the context switch for the host.
The file needs only the host C toolchain and its system headers. The resulting
generation 1 executable can build the compiler, libraries and applications
from source, even when the C compiler is no longer available.

## From a fresh checkout

On macOS or Linux (Arm64 or x86-64), use a host C compiler once. Run these
commands from the repository root. The final `.` on the install command
selects the current checkout.

```sh
mkdir -p run-out/bin
cc -O1 -fno-inline-functions -fno-stack-protector -pthread \
  bootstrap/run.c -ldl -lm -o run-out/bin/run-seed
PATH="" ./run-out/bin/run-seed install --prefix run-out .
PATH="" ./run-out/bin/run build -o run-out/bin/gen3 src/compiler
cmp run-out/bin/run run-out/bin/gen3
PATH="" ./run-out/bin/gen3 run examples/hello
```

`install` copies `src/library/` to `share/run/stdlib/` and `src/runtime/`
to `share/run/runtime/`. It also installs the target layouts and ABI feature
list. It compiles `src/compiler/` and the runtime into `bin/run`
(generation 2). Generation 3 recompiles both from source.
Keep `bin/run` and `share/run` together when relocating the installation.
Use `--runtime-prefix PATH` for an executable outside this tree.

The convenience wrapper below verifies `bootstrap/SHA256SUMS`, selects the
platform flags and invokes the seed with an empty `PATH`. Use `--cc zig` to
select Zig 0.16.0 for the initial C invocation. This is the default on
Windows. Linux with Zig uses `-lunwind` at this first step.

```sh
python3 bootstrap/native.py --prefix run-out
./run-out/bin/run run examples/hello
```

## Upgrading from alpha 1

The `v0.1.0-alpha.1` installer expects `stage1/` and `stdlib/`. Even
`install --sources-only` looks for the old library path. Use the Python
wrapper above or build the new compiler directly from `src/compiler/`.

To upgrade with the installed compiler alone, keep its `bin/run` and
`share/run/` together. Use its bundled standard library for the first
build. The new compiler then installs from `src/compiler/`, `src/library/`
and `src/runtime/`.

```sh
mkdir -p run-out
run build -o run-out/run-next src/compiler
./run-out/run-next install --prefix run-out .
./run-out/bin/run run examples/hello
```

## Rebuilding with a current compiler

From the repository root, use `run install --prefix next .` with a current
compiler or a compiler built from `ba011be`. The final `.` selects the
checkout with `src/` and `bootstrap/native-abi`.

```sh
PATH="" ./run-out/bin/run install --prefix next .
PATH="" ./next/bin/run install --runtime-only --target x86_64-linux-gnu --prefix linux-sdk .
```

On POSIX, Run creates executables with mode `0755` and installed source,
header and object files with mode `0644`, subject to the process umask.
The temporary-file and cache APIs keep files private.

Use `--sources-only` to install just the inputs, `--sdk` to include the
compiler and C interoperability libraries or `--runtime-only` for the
libraries and their inputs. Both SDK options copy the public C headers
from [`stage0/runtime/`](../stage0/runtime/).
The object files, archive indexes, shared libraries and import libraries are
written by Run. Normal Run programs need only the source installation.

## Verification

```sh
zig build -Doptimize=ReleaseFast bootstrap-native
zig build test-source-runtime test-source-corpus test-source-wasm test-source-windows
```

`bootstrap-native` runs [the source-only test](../tests/native_codegen/source_bootstrap.py).
It gives each generation its own working directory, home and temporary files,
with an empty `PATH`. Only the previous executable, `.run` sources, ABI
descriptions and package metadata enter those directories. It checks file
inventories and system library imports, compares the full executable bytes,
runs applications, changes a runtime function and verifies the change.
Breaking that function must fail a fresh build without damaging a previous
output. An explicit `runtime.o` must still work for a separate `run link`.

On glibc Linux, run `sh tests/native_codegen/source_linux.sh` as root in a
disposable test container with a C toolchain. This check builds the seed and
then runs the compiler as an unprivileged user inside a root containing only
source inputs and system libraries. It removes the previous compiler between
steps. A different user owns the installed sources. Test applications use
both a restrictive and a shared file creation mask. No shell or toolchain
is present inside the root.

After the direct build above, compare all installed SDKs. To select a
subset, pass `--target <triple>` once for each target. This test starts
generation 3 in an empty prefix with no C headers. Generation 1 receives
the public headers as well. All compiler, library and source bytes must
match. Only the header copies may differ between the two installations.
It also compiles an example to an object and links it against the new
runtime archive with runtime source lookup disabled on every target.

```sh
python3 tests/native_codegen/source_sdk.py --seed run-out/bin/run-seed --compiler run-out/bin/gen3
```

The test harness uses Python and platform inspection tools. Independent
C clients verify the public ABI of objects and libraries produced by Run.
Test runners and client compilers are outside the native build chain.

`zig build` is a convenience entry point for the same source installation
under `zig-out`. `zig build stage1` adds the SDK and `runc1` compatibility
name. `zig build runtime` builds the target libraries. `zig build comparison-sdk`
installs the separate C and Zig test driver under `zig-out/comparison`.
`zig build bootstrap`, `bootstrap-sdk`, `test-stage1-parity` and
`test-native-corpus` exercise that comparison installation.

On Linux, `zig build test -Dsanitize=true` instruments the translated
runtime for comparison. Sanitizer libraries stay out of native applications.
The `-Dno-gen-checks=true` build option affects the selected target profile
under the installation prefix. Use a separate prefix for that configuration.

## Updating the seed

Keep the reviewed snapshot and the runtime inputs under `stage0/runtime/` in sync. Run the
following maintenance commands in order after changing the compiler or
runtime. Review the source changes, generated translations and checksum
together.

```sh
zig build update-seed
zig build verify-seed test-runtime-policy
zig build -Doptimize=ReleaseFast bootstrap-native
```

`update-seed` runs `update-runtime` first. A native Run compiler exports the
compatibility headers and translations with an empty `PATH`.
`seed.py` compares the C exports of two native generations. The comparison
happens before `amalgamate.py` combines the export, runtime translations,
headers and assembly into one reproducible file. The exported C is never
used to build the next generation in this check. The normal compiler also
allows `--emit-c` and `--emit-c-only` for users of the C format.

See [the migration audit](MIGRATION.md) for the initial dependencies,
implementation history and target matrix.
