# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Build & Test Commands

```bash
zig build              # Compile the `run` binary
zig build test         # Run compiler, tool and runtime regression tests
zig build test-e2e     # Run end-to-end tests
zig build run -- <command> <file.run>  # Run compiler commands
```

Compiler commands: `run`, `build`, `check`, `tokens` (dump lexer output), `ast` (dump parsed AST).

Pass a package directory to `run check`, `run build`, or `run run` to compile its non-test `.run` files together. For example, `run build -o runc1 stage1` builds the package in `stage1/`. Passing an explicit file selects only that entry file plus its imports. Local import paths are relative to the entry directory. Run `python3 tests/e2e/test_local_packages.py` after building to exercise both modes.

Use `run run app.run -- source.run` to pass program arguments through to `os.args()`. Use `run build --emit-c generated.c -o app input.run` to retain generated C alongside the binary. After `zig build`, run `python3 tests/e2e/test_build_reproducibility.py` to check repeated and parallel builds.

With Zig 0.16.0 on PATH, `zig build` installs the self-hosted compiler at `zig-out/bin/run`. The host compiles `bootstrap/run.c`, then uses it to translate `stage1/` for the requested target. Keep `bin/run-tools`, `lib/`, `include/run/` and `share/run/` together under the installation prefix. Use `--runtime-prefix` for a compiler outside the installation.

Use `run build --linker=run -o app main.run` for native executable linking and `run link -o app entry.o lib.a` for existing objects. Cross-build with `--target <triple> --runtime-prefix <target-sdk>`. Use `--shared` and the platform sysroot to build an iOS or Android library. The target matrix, WASI setup and mobile SDK commands are in `website/src/content/docs/reference/compiler-status.md`. Run `zig build test-linker` for the installed native linker and `zig build test-linker-parity` for the macOS or Linux corpus.

Use `run build --backend=native` for direct machine-code generation and `run build --backend=native -c --target <triple> -o library.o library/` for a relocatable object. Run `zig build test-native-codegen` to compare native and C output and call exported functions from C. On macOS and Linux, `zig build test-native-corpus` requires all fixtures to match, including expected diagnostics. Use `zig build -Doptimize=ReleaseFast bootstrap-native` to build two direct compiler generations with an empty PATH and compare the executables. Use `zig build test-native-windows` to check both PE targets against newly built runtime SDKs. Supported language features and runtime SDK requirements are in `website/src/content/docs/reference/compiler-status.md`.

Run `zig build bootstrap` to compare two generations of generated C, `zig build verify-seed` to verify the checked-in snapshot, and `zig build test-stage1-parity` to exercise native programs, diagnostics, package loading and ownership. Regenerate the snapshot with `zig build update-seed` after changing compiler source. `zig build test-stage1-lexer test-stage1-parser` checks the reviewed frontend corpus.

Use `run ir input.run` to inspect the lowered intermediate representation or `run build -c -o library.o library.run` to compile a library object.

For the first runtime migration module, run `zig build test-runtime-policy test-runtime`. If `src/runtime/policy.run` changes, regenerate its checked-in translation with `zig-out/bin/run build -c --emit-c-only src/runtime/run_policy_snapshot.inc src/runtime/policy.run`, then run the snapshot check. Keep the platform query in C.

## Architecture

The compiler is written in Run. Historical Zig compiler passes are preserved in `archive/stage0/`. `stage1/main.run` dispatches the public CLI. The lexer and recursive-descent parser in `stage1/lexer.run` and `stage1/parser*.run` build a flat AST with node and extra-data indices. The package loader resolves file-scoped imports before semantic checking or native compilation.

- `stage1/check*.run` checks declarations, signatures, method access, expressions and ownership constraints.
- `stage1/target_c*.run` emits C for the native target. The ownership pass emits checked generational references and scope cleanup. `stage1/driver_native.run` calls the native toolchain.
- `stage1/ir*.run` lowers typed operations for the public IR inspection command.
- `stage1/tools_snapshot.run` exposes tokens and syntax trees to the formatter, language server and debug adapter in `src/`. The browser playground uses the same parser.
- `src/runtime/` provides allocation, strings, slices, green threads, I/O polling, channels and the native entry point.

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

Full pipeline working: Source → Lex → Parse → Naming → Resolve → TypeCheck → Lower → CodegenC → zig cc. Implemented end to end: functions (with parameters), let/var, assignments, if/else, all loop forms (`for cond`, `for i in a..b`, `for x in slice`, `for i, v in slice`, break/continue), switch (multi-pattern arms, wildcard, string subjects, `.ok`/`.err` on error unions), structs with Go-style methods (&T/@T/value receivers), anonymous-struct multiple returns, sum types (construction + switch destructuring), nullable types (`T?`, `.some/.null`, null comparisons), maps (string/int keys, iteration), non-capturing closures and function values, error unions (`!T`, bare `!`, `try` propagation with `:: "context"` chaining, `errors.new`), slices (alloc/append/len/index with runtime bounds checks), channels and `run` spawning (user main runs as a green thread). Memory safety: epoch-based generational references with quarantined free lists — stale references always fail their check deterministically; checked dereference costs ~3 ns. Constructs without a lowering (interfaces, capturing closures) produce compile errors instead of miscompiling. Diagnostics use Rust-style rich format with source context, caret annotations, notes/help/hints, "did you mean?" suggestions, and error count summaries.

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
cd website
bun install            # Install dependencies
bun run dev            # Dev server at localhost:4321
bun run build          # Production build to website/dist/
bun run preview        # Preview production build
```

### Deployment

The website deploys to **Cloudflare Pages** automatically on push to `main`. Configuration is in `website/wrangler.jsonc`.

## Blog (Strapi CMS)

The `blog/` directory contains a Helm chart for deploying the Strapi CMS (`blog/helm/`). Chart name: `runlang-strapi`. Deployed to Kubernetes via `.github/workflows/deploy-blog.yml` on pushes to `main` that change `blog/` files. Strapi secrets are passed from GitHub repo secrets via `--set` flags. PostgreSQL runs as a subchart dependency (Bitnami).
