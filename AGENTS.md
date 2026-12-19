# Repository Guidelines

## Canonical Docs
Start with `CLAUDE.md` for architecture, Zig 0.16 conventions, and current workflow rules. Keep shared instructions in `AGENTS.md` and `CLAUDE.md` synchronized in the same PR whenever commands, branch targets, or contributor process changes.

## Project Structure & Module Organization
`stage1/` contains the Run compiler and CLI. `bootstrap/run.c` supplies the host compiler for a source build. Native editor and debugger adapters live in `src/`. The retired Zig frontend is preserved under `archive/stage0/`. `src/runtime/` contains the C runtime, with runtime tests in `src/runtime/tests/`. `stdlib/` stores standard library `.run` packages, `examples/` has sample programs, and `tests/` contains Zig debug/e2e runners plus fuzz corpus inputs. `website/` is the Astro/Starlight docs site, `editors/` contains VS Code and tree-sitter tooling, and `blog/helm/` deploys Strapi.

## Build, Test, and Development Commands
`zig build` builds the compiler. `zig build test` runs compiler, tool and runtime regression tests, `zig build test-e2e` runs end-to-end compiler cases, and `make test-runtime` runs the runtime C suite. Use `zig build run -- <command> <file.run>` for compiler commands such as `check`, `run`, `fmt`, `tokens`, or `ast`. Website work stays in `website/`: `bun run dev` for local docs work and `bun run build` for a production build. Editor examples: `cd editors/tree-sitter-run && bun run test` and `cd editors/vscode && bun run compile`.

Pass a package directory to `run check`, `run build`, or `run run` to compile its non-test `.run` files together. For example, `run build -o runc1 stage1` builds the package in `stage1/`. Passing an explicit file selects only that entry file plus its imports. Local import paths are relative to the entry directory. Run `python3 tests/e2e/test_local_packages.py` after building to exercise both modes.

Use `run run app.run -- source.run` to pass program arguments through to `os.args()`. Use `run build --emit-c generated.c -o app input.run` to retain generated C alongside the binary. After `zig build`, run `python3 tests/e2e/test_build_reproducibility.py` to check repeated and parallel builds.

With Zig 0.16.0 on PATH, `zig build` installs the self-hosted compiler at `zig-out/bin/run`. The host compiles `bootstrap/run.c`, then uses it to translate `stage1/` for the requested target. Keep `bin/run-tools`, `lib/`, `include/run/` and `share/run/` together under the installation prefix. Use `--runtime-prefix` for a compiler outside the installation.

Use `run build --linker=run -o app main.run` for native executable linking and `run link -o app entry.o lib.a` for existing objects. Cross-build with `--target <triple> --runtime-prefix <target-sdk>`. Use `--shared` and the platform sysroot to build an iOS or Android library. The target matrix, WASI setup and mobile SDK commands are in `website/src/content/docs/reference/compiler-status.md`. Run `zig build test-linker` for the installed native linker and `zig build test-linker-parity` for the macOS or Linux corpus.

Use `run build --backend=native` for direct machine-code generation and `run build --backend=native -c --target <triple> -o library.o library/` for a relocatable object. Run `zig build test-native-codegen` to compare native and C output and call exported functions from C. On macOS and Linux, `zig build test-native-corpus` requires all fixtures to match, including expected diagnostics. Use `zig build -Doptimize=ReleaseFast bootstrap-native` to build two direct compiler generations with an empty PATH and compare the executables. Use `zig build test-native-windows` to check both PE targets against newly built runtime SDKs. Supported language features and runtime SDK requirements are in `website/src/content/docs/reference/compiler-status.md`.

Run `zig build bootstrap` to compare two generations of generated C, `zig build verify-seed` to verify the checked-in snapshot, and `zig build test-stage1-parity` to exercise native programs, diagnostics, package loading and ownership. Regenerate the snapshot with `zig build update-seed` after changing compiler source. `zig build test-stage1-lexer test-stage1-parser` checks the reviewed frontend corpus.

Use `run ir input.run` to inspect the lowered intermediate representation or `run build -c -o library.o library.run` to compile a library object.

For the first runtime migration module, run `zig build test-runtime-policy test-runtime`. If `src/runtime/policy.run` changes, regenerate its checked-in translation with `zig-out/bin/run build -c --emit-c-only src/runtime/run_policy_snapshot.inc src/runtime/policy.run`, then run the snapshot check. Keep the platform query in C.

## Coding Style & Naming Conventions
Format Zig with `zig fmt`. Follow the Zig 0.16 patterns already used here: prefer `ArrayList.empty`, pass allocators per method call, and match existing module naming. Token tags use the `kw_` prefix; AST tags use `_stmt`, `_decl`, `_literal`, and `type_` for type-related nodes. Runtime C in `src/runtime/` should stay `clang-format` clean. Website code uses `oxfmt` and `oxlint`.

## Testing Guidelines
Keep tests close to the code they validate: Run fixtures and regression oracles under `tests/`, inline Zig adapter tests, runtime files named `src/runtime/tests/test_*.c`, e2e cases in `tests/e2e/cases/*.run`, and stdlib tests as `*_test.run`. Add or update the nearest matching test for every behavior change; there is no published coverage target. For Linux runtime work, `zig build test -Dsanitize=true` matches CI sanitizer coverage.

## Commit & Pull Request Guidelines
Use short imperative commit subjects like `Fix parser support...`, `Add ...`, or `Rename ...`. Keep each PR focused, target `main`, link the relevant issue when applicable, and summarize user-visible or compiler-visible behavior changes. Check open issues and milestones before larger work. Include screenshots only for website or editor UI changes.
