# Repository Guidelines

## Canonical Docs
Start with `CLAUDE.md` for architecture, Zig 0.16 conventions, and current workflow rules. Keep shared instructions in `AGENTS.md` and `CLAUDE.md` synchronized in the same PR whenever commands, branch targets, or contributor process changes.

## Project Structure & Module Organization
Work from `run/` for language commands and paths in the compiler sections below. Run `make` targets from the repository root. The website, blog chart and design guide live in `website/`, `website/blog/helm/` and `website/taste/` at the repository root.

`stage1/` contains the Run compiler and CLI. `bootstrap/run.c` supplies the host compiler for a source build. The editor and debugger frontends are in `stage1/`. The Zig encoder and linker oracles live under `tests/reference/`. The retired Zig frontend is preserved under `archive/stage0/`. `src/runtime/` contains the runtime written in Run, its platform bindings and generated C translations. Runtime tests live in `src/runtime/tests/`. `stdlib/` stores standard library `.run` packages, `examples/` has sample programs, and `tests/` contains Zig debug/e2e runners plus fuzz corpus inputs. `editors/` contains VS Code and tree-sitter tooling.

## Build, Test, and Development Commands
`zig build` builds the compiler. `zig build test` runs compiler, tool and runtime regression tests, `zig build test-e2e` runs end-to-end compiler cases, and `make test-runtime` runs the runtime suite. Use `zig build run -- <command> <file.run>` for compiler commands such as `check`, `run`, `fmt`, `tokens`, or `ast`. From the root, use `make build` or `make test`. For the website, change to `website/` and use `bun run dev` for local docs work and `bun run build` for a production build. From `run/`, use `cd editors/tree-sitter-run && bun run test` or `cd editors/vscode && bun run compile`.

Pass a package directory to `run check`, `run build`, or `run run` to compile its non-test `.run` files together. For example, `run build -o runc1 stage1` builds the package in `stage1/`. Passing an explicit file selects only that entry file plus its imports. Local import paths are relative to the entry directory. Run `python3 tests/e2e/test_local_packages.py` after building to exercise both modes.

The installed compiler builds, runs and links programs natively by default. Use `run build -o app input.run`, `run run app.run -- source.run` for program arguments, `run build -c -o library.o library/` for a relocatable object and `run link -o app entry.o lib.a` for existing object files. Inspect lowering with `run ir input.run`. Cross-build with `--target <triple>`. For a mobile library add `--shared`. For Linux or Windows object inputs, `run link --shared --target <triple> -o <library> <objects...>` writes an ELF shared library or DLL. See `../website/src/content/docs/reference/compiler-status.md` for the target matrix.

For a source installation, `python3 bootstrap/native.py --prefix run-out` invokes the host C compiler once on the self-contained `bootstrap/run.c` and starts `run-seed install` with an empty PATH. Direct shell instructions are in `bootstrap/README.md`. A working Run compiler can install a new one with `run install --prefix next .`. Keep `bin/run` and `share/run` together. Use `--runtime-prefix` when launching from another directory. Add `--sdk` for interoperability headers and libraries or `--runtime-only` for a target SDK without a compiler.

With Zig 0.16.0, `zig build` installs the native compiler and Run sources under `zig-out/`. `zig build stage1` adds the SDK and `runc1` name. `zig build runtime` builds libraries from the Run sources. `zig build comparison-sdk` selects the separate test driver, Zig tools and translated runtime under `zig-out/comparison`. Keep the comparison driver in `tests/reference/`. Neither production builds nor the seed can launch it.

Run `zig build -Doptimize=ReleaseFast bootstrap-native` to rebuild the compiler and runtime from sources in separate empty-PATH directories and compare generations 2 and 3. Use `zig build test-source-runtime test-source-corpus test-source-wasm test-source-windows` for native ABI and target checks. Run `zig build test-native-codegen test-native-corpus test-native-windows` and `zig build test-linker test-linker-parity` for differential coverage. `zig build bootstrap` compares two C exports in the comparison installation. `zig build test-stage1-parity` checks program behavior, diagnostics and ownership. `zig build test-stage1-lexer test-stage1-parser` checks frontend corpora.

Run `python3 tests/native_codegen/source_sdk.py --seed run-out/bin/run-seed --compiler run-out/bin/gen3` after the direct bootstrap in `bootstrap/README.md` to compare native SDKs from the initial and rebuilt compilers. Repeat `--target <triple>` to select a subset.

For the isolated Linux bootstrap, use `sh tests/native_codegen/source_linux.sh` as root in a disposable glibc container. `zig build test -Dsanitize=true` on Linux instruments the translated runtime for comparison. Use a separate prefix with `-Dno-gen-checks=true` to select an unchecked native ABI profile for the requested target.

Use `run build --freestanding -c -o core.o src/runtime/core` for a leaf object without runtime calls. Public symbols use `run_<package>__<function>`. The runtime uses `--unsafe-c-abi` and layout files in `src/runtime/abi/`. Write platform logic, including CPU discovery, in Run. Use `--emit-c-only FILE` to export C and `--emit-c FILE` to request an additional translation alongside a native build. After editing compiler or runtime sources, SIMD templates or memory primitives, run `zig build update-seed`, then `zig build verify-seed test-runtime-policy test-runtime`. The seed update runs `update-runtime` first with a freshly compiled native compiler. Keep the seed and SDK snapshots synchronized. After a build, `python3 tests/e2e/test_build_reproducibility.py` checks repeated and parallel builds.

For the runtime dependency map and SDK capabilities see `src/runtime/README.md`. Run `zig build -Doptimize=ReleaseFast bench-runtime` for the Run-built archive. Use `zig build -Doptimize=ReleaseFast comparison-sdk bench-comparison-runtime` for the translated runtime and historical comparisons. Use `benchmarks/runtime/baselines/restore.py` and `benchmarks/runtime/suite.py` as described in `benchmarks/runtime/README.md` for measurements against previous revisions. Keep generated headers, translations and the compiler seed in sync with their sources.

## Coding Style & Naming Conventions
Format Zig with `zig fmt`. Follow the Zig 0.16 patterns already used here: prefer `ArrayList.empty`, pass allocators per method call, and match existing module naming. Token tags use the `kw_` prefix; AST tags use `_stmt`, `_decl`, `_literal`, and `type_` for type-related nodes. Runtime C in `src/runtime/` should stay `clang-format` clean. Website code uses `oxfmt` and `oxlint`.

## Testing Guidelines
Keep tests close to the code they validate: Run fixtures and regression oracles under `tests/`, inline Zig adapter tests, runtime files named `src/runtime/tests/test_*.c`, e2e cases in `tests/e2e/cases/*.run`, and stdlib tests as `*_test.run`. Add or update the nearest matching test for every behavior change; there is no published coverage target. For Linux runtime work, `zig build test -Dsanitize=true` matches CI sanitizer coverage.

## Commit & Pull Request Guidelines
Use short imperative commit subjects like `Fix parser support...`, `Add ...`, or `Rename ...`. Keep each PR focused, target `main`, link the relevant issue when applicable, and summarize user-visible or compiler-visible behavior changes. Check open issues and milestones before larger work. Include screenshots only for website or editor UI changes.
