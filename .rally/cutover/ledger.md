# Run self-hosting cutover

The goal covers clean bootstrap, production CLI, tool adapters, regression gates and release installation. All work used detached worker checkouts. The shared checkout keeps the integrated sources and user changes. The file `workspace` points to the independent worktrees and verification logs.

| Worktree | Assignment |
| --- | --- |
| semantic | Run semantic checker, library objects and stdlib repairs |
| cli | Commands, OS and subprocess ABIs, reproducibility and debug locations |
| tools | Formatter, language server, debugger and rasm adapter |
| ir | Typed IR, optimizer reporting and inline assembly |
| wasm | Browser reactor, relocatable packaging and release verification |
| tests | Independent oracles, SIMD lowering, fuzz seeds and benchmarks |
| package-boundaries | Source package visibility, globals and record defaults |
| diagnostics | Human-readable semantic errors and source excerpts |
| sanitize-ci | Linux C runtime ASan and UBSan build and test coverage |
| cross-release | Release architecture matrix and WASI runtime |
| coordinator | Seed build, integration, arithmetic, runtime interface contracts, clean build and documentation |

The frozen compiler package contains 53 Run sources. Both clean native arm64 hosts reproduced `bootstrap/SHA256SUMS`. The default CLI accepts `--emit-c-only` without a native compiler on PATH. The language implementation previously written in Zig is preserved under `archive/stage0/` outside the build inputs.

The independent full-corpus expectation is 125 successful native behaviors and 55 rejected inputs. The lexer and AST manifests cover 238 and 386 inputs respectively. Other gates include 180 semantic cases, standard-library checks for 91 sources, 182 negative library mutations, 22 package integration tests and browser, LSP and DAP checks. See the task-specific logs for host, snapshot and exact results.

The final integrated revision is `21d7230` on the local branch `codex/retire-stage0`. The primary checkout remains on its original branch. The snapshot digest is `79ce89894ff5b3f42374e3c7248c8eb791e79452a7b075c66ec163db5cc4fd78`. The four ReleaseSafe prefixes are relocatable and each installer reproduces all 120 packaged files. The executable checks passed on Linux amd64, Linux arm64 and macOS arm64. The Intel macOS archive and sample cross-link passed. The host could not execute its Mach-O binary (EBADARCH). The WASI runtime passed the Wasmtime smoke.

Independent gate receipts are in `evidence/`. Release archive checksums, architecture receipts and the macOS Intel execution limit are in `evidence/release/`. The workspace recorded above contains the release archives in `release-packages/` and the worker source diffs in `patches/`. All ten specialist workers have finished. Their detached worktrees and the coordinator's freeze worktree have been removed.

A fresh source archive of the local cutover commit was built from its clean-room inputs. `verify-seed` passed 26/26 steps, and the installed compiler ran the hello example. The compiler benchmark exercised all nine input/command combinations. Its redirected output and both Zig test runners preserved earlier output in the same file.
