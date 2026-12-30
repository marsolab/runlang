# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Build & Test Commands

Run language, test and bootstrap commands from the repository root. The compiler, runtime and standard library live in `src/`. Use `run check src/compiler` to check the compiler or `run run examples/hello` to try a sample.

At the repository root, `examples/` contains sample programs, `packaging/` contains Linux package definitions and `scripts/` contains release and installation tools. Keep design notes and the standard library issue directory in `docs/`. The website, blog chart and design guide live in `website/`, `website/blog/helm/` and `website/taste/`.

The repository's `ecosystem/tools/` directory contains the browser playground sources, SDK generators and standard library audit. Use `python3 ecosystem/tools/stdlib_audit.py --package encoding/base64` after building the compiler. Add `--require-callable` to fail on missing or uncompilable entry points. Run `python3 ecosystem/tools/stdlib_audit.py --check-regressions` on the full installed SDK to check the original inventory and the current compilation floor. Check each public call separately with `python3 tests/bootstrap/sdk_call_parity.py --require-callable --out .zig-cache/stdlib_audit/stdlib_calls.json`. See `docs/stdlib/GOAL.md` for the historical replay and behavioral checks. The audit reports native import compilation separately for current public symbols, the fixed original list and internal packages. Run `python3 ecosystem/tools/stdlib_contracts.py` for package builds, native behavior tests and the per-API report. Add `--require-complete` for release validation. Keep `zstd` and `openssl` on the test runner PATH for compression and signature checks. Loopback TLS tests require Python with TLS 1.3 enabled, selectable via `RUN_TLS_PYTHON`. Install `tests/e2e/stdlib/protocol-requirements.txt` for the independent HTTP/2 and gRPC peers. Set `RUN_PROTOCOL_PYTHON` to their Python executable if it differs from the test runner. Build the pinned h2spec tester and set `RUN_H2SPEC` as described in `docs/stdlib/GOAL.md`. Use `python3 ecosystem/tools/stdlib_trace.py` to confirm actual calls by registered clients. For the extended release checks install `gmpy2==2.3.2` in the protocol environment or set `RUN_MATH_PYTHON` to its interpreter. For a release run `python3 ecosystem/tools/stdlib_release.py` with `freeze`, `verify` and `compare` as described in the same guide. Editor integrations live in `ecosystem/editors/`. From the repository root, use `cd ecosystem/editors/tree-sitter-run && bun run test` or `cd ecosystem/editors/vscode && bun run compile` after installing the package dependencies.

```bash
zig build              # Compile the `run` binary
zig build test         # Run compiler, tool and runtime regression tests
zig build test-e2e     # Run end-to-end tests
zig build run -- <command> <file.run>  # Run compiler commands
```

Use `run --help` for commands including `install`, `build`, `build-runtime`, `link`, `run`, `fmt`, `check`, `tokens`, `ast`, `ir`, `lsp` and `debug`.

Run `run test src/library` to execute standard library tests with the installed native compiler. Use `run test -v --filter substring path` to select cases. Named tests and legacy `test_*` functions run in a package executable. An explicit `*_test.run` includes ordinary source files of the same package. Use `--bench regex` or `--fuzz regex` for benchmarks or mutation runs. See `website/src/content/docs/tour/35-testing.md`.

Set `RUN_CACHE_DIR` to a trusted private directory to reuse runtime objects during native builds, implicit links and tests, and successful check results across `run check` processes. Leave it unset for a clean comparison. The cache has no eviction policy. Remove the directory to clear it. Entries are published atomically and checksummed for accidental corruption. Set `RUN_PROFILE=1` to write phase times, work counts and hit or miss reasons to stderr. See [performance measurements and commands](docs/performance/RESULTS.md).

Pass a package directory to `run check`, `run build`, or `run run` to compile its non-test `.run` files together. For example, `run build -o runc1 src/compiler` builds the package in `src/compiler/`. Passing an explicit file selects only that entry file plus its imports. Local import paths are relative to the entry directory. Run `python3 tests/e2e/test_local_packages.py` after building to exercise both modes.

The installed compiler builds, runs and links programs natively by default. Use `run build -o app input.run`, `run run app.run -- source.run` for program arguments, `run build -c -o library.o library/` for a relocatable object and `run link -o app entry.o lib.a` for existing object files. Inspect lowering with `run ir input.run`. Cross-build with `--target <triple>`. For a mobile library add `--shared`. For Linux or Windows object inputs, `run link --shared --target <triple> -o <library> <objects...>` writes an ELF shared library or DLL. See `website/src/content/docs/reference/compiler-status.md` for the target matrix.

For a source installation, `python3 bootstrap/native.py --prefix run-out` invokes the host C compiler once on the self-contained `bootstrap/run.c` and starts `run-seed install` with an empty PATH. Direct shell instructions are in `bootstrap/README.md`. A current compiler can install from the repository root with `run install --prefix next .`. The installer copies `src/library/` to `share/run/stdlib/`. For `v0.1.0-alpha.1` use the Python wrapper or build `src/compiler` first as described in `bootstrap/README.md`. Keep `bin/run` and `share/run` together. Use `--runtime-prefix` when launching from another directory. Add `--sdk` for interoperability headers and libraries or `--runtime-only` for a target SDK without a compiler. Both options use the headers in `stage0/runtime/`.

With Zig 0.16.0, `zig build` installs the native compiler and Run sources under `zig-out/`. `zig build stage1` adds the SDK and `runc1` name. `zig build runtime` builds libraries from the Run sources. `zig build comparison-sdk` selects the separate test driver, Zig tools and translated runtime under `zig-out/comparison`. Keep the comparison driver in `stage0/reference/`. Neither production builds nor the seed can launch it.

Run `zig build -Doptimize=ReleaseFast bootstrap-native` to rebuild the compiler and runtime from sources in separate empty-PATH directories and compare generations 2 and 3. Use `zig build test-source-runtime test-source-corpus test-source-wasm test-source-windows` for native ABI and target checks. Run `zig build test-native-codegen test-native-corpus test-native-windows` and `zig build test-linker test-linker-parity` for differential coverage. `zig build bootstrap` compares two C exports in the comparison installation. `zig build test-stage1-parity` checks program behavior, diagnostics and ownership. `zig build test-stage1-lexer test-stage1-parser` checks frontend corpora.

Run `python3 tests/native_codegen/source_sdk.py --seed run-out/bin/run-seed --compiler run-out/bin/gen3` after the direct bootstrap in `bootstrap/README.md` to compare native SDKs from the initial and rebuilt compilers. Repeat `--target <triple>` to select a subset.

For the isolated Linux bootstrap, use `sh tests/native_codegen/source_linux.sh` as root in a disposable glibc container. `zig build test -Dsanitize=true` on Linux instruments the translated runtime for comparison. Use a separate prefix with `-Dno-gen-checks=true` to select an unchecked native ABI profile for the requested target.

Use `run build --freestanding -c -o core.o src/runtime/core` for a leaf object without runtime calls. Public symbols use `run_<package>__<function>`. The runtime uses `--unsafe-c-abi` and layout files in `src/runtime/abi/`. Write platform logic, including CPU discovery, in Run. Use `--emit-c-only FILE` to export C and `--emit-c FILE` to request an additional translation alongside a native build. After editing compiler or runtime sources, SIMD templates or memory primitives, run `zig build update-seed`, then `zig build verify-seed test-runtime-policy test-runtime`. The seed update runs `update-runtime` first with a freshly compiled native compiler. Keep the seed and SDK snapshots synchronized. After a build, `python3 tests/e2e/test_build_reproducibility.py` checks repeated and parallel builds.

For the runtime dependency map and SDK capabilities see `src/runtime/README.md`. The Clang configuration files are `.clang-format` and `.clang-tidy`. Run `zig build -Doptimize=ReleaseFast bench-runtime` for the Run-built archive. Use `zig build -Doptimize=ReleaseFast comparison-sdk bench-comparison-runtime` for the translated runtime and historical comparisons. Use `benchmarks/runtime/baselines/restore.py` and `benchmarks/runtime/suite.py` as described in `benchmarks/runtime/README.md` for measurements against previous revisions. Keep generated headers, translations and the compiler seed in sync with their sources.

## Architecture

The compiler is written in Run. Historical Zig compiler passes are preserved in `stage0/compiler/`. `src/compiler/main.run` dispatches the public CLI. The lexer and recursive-descent parser in `src/compiler/lexer.run` and `src/compiler/parser*.run` build a flat AST with node and extra-data indices. The package loader resolves file-scoped imports before semantic checking or native compilation.

- `src/compiler/check*.run` checks declarations, signatures, method access, expressions and ownership constraints.
- `src/compiler/native_*.run` lowers checked programs. `raw_*.run` handles runtime ABI declarations and unsafe operations. `machine_*.run` assembles, writes objects and libraries, resolves symbols and builds executable images.
- `src/compiler/target_c*.run` handles explicit C exports, ABI declarations and seed maintenance. The C compilation and reference linking driver lives in `stage0/reference/native_driver.run`.
- `src/compiler/ir*.run` lowers typed operations for the public IR inspection command.
- `src/compiler/formatter.run`, `lsp*.run`, `dap*.run` and `editor_*.run` implement formatting and editor protocols. `ecosystem/tools/playground/` uses the Run frontend in a WebAssembly reactor.
- `src/library/` contains the standard library packages and the package manifest `packages.txt`.
- `src/runtime/` contains the runtime written in Run and its platform bindings. The C tests live in `tests/runtime/`. The SDK headers, generated C translations and assembly live in `stage0/runtime/`.

## Zig 0.16 Conventions

These differ from older Zig versions and are critical to get right:

- **ArrayList**: Use `.empty` (not `.init(allocator)`). Pass allocator to each method: `.append(allocator, item)`, `.deinit(allocator)`
- **I/O**: `std.fs.File.stdout()` / `.stderr()` + `.deprecatedWriter()` (not `std.io.getStdErr()`)
- Allocator is threaded through as parameter, not stored in containers

## Naming Conventions

- `kw_` prefix for keyword tokens (`kw_fn`, `kw_pub`)
- `_stmt`, `_decl`, `_literal` suffixes for AST node tags by category
- `type_` prefix for type-related AST nodes

## Language Design (SPEC.md)

- Memory safety via generational references (no GC, no borrow checker)
- No generics by design
- `&T` (read/write pointer), `@T` (read-only pointer)
- `!T` error unions with `try` and `switch`; bare `!` for failable functions with no return value
- Structs use `type Name struct { }` syntax (name before keyword); interfaces with `implements` block inside struct
- Go-style methods: `fun (recv &Type) name(params) ret { body }` — receiver in parens between `fun` and method name
- Newlines are significant tokens

## Current Status

The Run compiler checks the package, lowers typed operations and emits native code for both the program and its runtime. The in-process linker writes Mach-O, ELF, PE or WebAssembly. Types include records, interfaces, variants, optionals, error unions, maps, slices, channels, function values and generational references. The runtime schedules green threads and checks ownership. Consult the compiler reference and executable fixtures for target-specific restrictions.

## Self-Improvement

When you make a mistake or encounter an error during work, document it so future sessions can avoid the same pitfall.

1. **Before starting work**, read all files in `.agents/memory/mistakes/` to learn from past mistakes
2. **When a mistake happens** (build error you caused, wrong API usage, misunderstanding of codebase conventions, etc.), create a file:

   ```
   .agents/memory/mistakes/YYYY-MM-DD_short-name.md
   ```

   The file must contain:
   - **What went wrong** — describe the mistake clearly
   - **Why it happened** — root cause (wrong assumption, outdated knowledge, etc.)
   - **How to avoid it** — the correct approach for next time

3. Keep filenames descriptive (e.g., `2026-03-21_arraylist-init-api.md`, `2026-03-21_wrong-stdout-writer.md`)

## Project Management

Before starting any work, always:

1. **Check [GitHub Issues](https://github.com/marsolab/runlang/issues)** for open tasks, priorities, and current assignments
2. **Check [GitHub Milestones](https://github.com/marsolab/runlang/milestones)** to understand the current development phase and roadmap progression
3. **Reference the relevant issue number** in commit messages and PR descriptions (e.g., `Fixes #24`)
4. **Each issue should be addressed in a single, focused PR** — avoid combining unrelated changes

### Development Roadmap (Milestones)

The milestones are ordered by dependency — each builds on the previous:

1. **M1: Type System** — Full type checking (primitives, functions, structs, interfaces, error unions, sum types, inference)
2. **M2: Memory & Safety** — Generational references, ownership, deterministic destruction, pointer semantics
3. **M3: Runtime & Concurrency** — Green thread scheduler, channels, map runtime, runtime test suite
4. **M4: Standard Library Core** — fmt, io, os, strings, testing, math packages
5. **M5: Tooling & Developer Experience** — Error messages, formatter, test runner, LSP, project scaffolding
6. **M6: Optimization & Hardening** — DCE, constant folding, E2E tests, fuzzing, benchmarks
7. **M7: Universal Assembly Language** — Portable assembly syntax, inline asm blocks, platform-specific asm files, assembler integration with C codegen
8. **M8: Native SIMD** — First-class vector types (`v4f32`, `v8i32`, etc.), SIMD operations, auto-vectorization hints, platform-specific intrinsic mapping
9. **M9: NUMA-Aware Runtime** — Topology discovery, NUMA-aware allocators, thread/green-thread affinity, memory placement policies
10. **M10: Stdlib Foundation** — Core stdlib packages (fmt, io, os, strings, bytes, unicode)
11. **M11: Stdlib Utilities** — Utility stdlib packages (math, sort, hash, encoding, compress, crypto)
12. **M12: Stdlib Application** — Application-level stdlib packages (net, http, json, testing, log, time)
13. **M13: Stdlib Specialized** — Specialized stdlib packages (reflect, debug, plugin, unsafe)
14. **M14: Package Manager Core** — TOML manifest, semver resolution, GitHub fetching, local cache, MVS dependency resolution, `run get`/`run mod` CLI commands
15. **M15: Package Manager Integration** — External import resolution, scope-aware dependency checking, multi-module compilation, vendor mode, offline builds, private repo auth

M7 is the foundation (assembly provides the low-level escape hatch). M8 and M9 can proceed in parallel after M7. M10-M13 expand the stdlib from M4's core (see RFC #219). M14 depends on M5 (Tooling). M15 depends on M14. See RFC #218 for the full package manager design.

### Long-term Goal: Self-Hosted Compiler (#188)

The self-hosted compiler is built from its C snapshot. The bootstrap workflow and snapshot regeneration procedure are documented in `bootstrap/README.md`.

### Labels

Component labels for categorizing issues: `type-system`, `runtime`, `stdlib`, `tooling`, `compiler`, `concurrency`, `memory`, `testing`, `assembly`, `simd`, `numa`, `package-manager`

## Website

The `website/` directory contains the landing page and documentation site built with Astro + Starlight + Tailwind CSS v4 + React.

### Package Manager

**Always use `bun`** (not npm/yarn/pnpm) for all JavaScript/TypeScript projects in this repository.

```bash
cd website             # From the repository root
bun install            # Install dependencies
bun run dev            # Dev server at localhost:4321
bun run build          # Production build to website/dist/
bun run preview        # Preview production build
```

### Deployment

The website deploys to **Cloudflare Pages** automatically on push to `main`. Configuration is in `website/wrangler.jsonc`.

## Blog (Strapi CMS)

The `website/blog/helm/` chart deploys Strapi as `runlang-strapi`. The `.github/workflows/deploy-blog.yml` workflow runs on changes to `website/blog/` on `main`. Strapi secrets are passed from GitHub repo secrets via `--set` flags. PostgreSQL runs as a subchart dependency (Bitnami).
