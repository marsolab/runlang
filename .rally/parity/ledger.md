# Stage 2 compatibility pass

Work ran in isolated detached worktrees. The shared terminal host did not identify a unique Rex pane. Six native workers handled independent compiler and runtime changes. The coordinator merged source changes into the original working tree. The workspace file in this directory points to local logs and patch archives.

| Worker | Scope |
|---|---|
| Gibbs | Package graph, source stdlib, interface declarations, Linux validation |
| Bohr | Generated ownership cleanup, move/borrow semantics, escaped references |
| Erdos | Methods, projections, fixed arrays and integrated semantic checks |
| Kepler | Call signatures, variadics, defer, diagnostics and global lifetime |
| Galileo | Tagged values, layout ordering, contextual expressions and spawned closures |
| Pasteur | Standard library checks, typed spawn ABI and green stack limits |

The coordinator implemented globals and their initialization graph, typed Stage 1 channels, scalar and boxed operations, and integrated the bootstrap, package and ownership gates. The first combined native run matched 124 executables and rejected 52 invalid inputs. Package imports and heap probes passed. See first-parity.log in the workspace.

## Final verification

- The 46 formerly unsupported inputs are byte-identical to snapshot 6fa34bfe. The full corpus now contains 125 executable cases and 55 compile-error cases. Both macOS arm64 and Linux arm64 passed all 180, the ten package checks and the ownership probes. macOS results are in final-parity.log and Linux results are in evidence/frozen-parity.log.
- Stage 1 and Stage 2 emitted the same 2,567,886 C bytes for the 26-file compiler. The SHA-256 on both hosts is b6dd23d18947ba5ff5912616df6f0876ff6ec969165f1fbb8b2e93bf139e53ff. Stage 3 produced and ran native binaries. The Debug and ReleaseSafe bootstrap runs passed. The Linux full gate measured 654.0 and 659.7 MiB peak RSS. The reference C code with full debug metadata used 1190.2 MiB in the native C compiler. Line tables retain source locations and reduce that peak.
- All 91 non-test stdlib files passed Stage 0 checking. The JWK fixture covered lookups and unsupported-operation errors. macOS ran 43 end-to-end Python tests and six native driver tests. Zig unit tests, fuzz corpus, examples and WASM built or ran as appropriate. Native runtime tests passed 122/122 on macOS and 123/123 on Linux. Two scheduler configurations, two compilers and two typed-channel/spawn fixtures passed ten runs each.
- Three macOS stack-symbol tests encountered a stale dSYM while different builds were installing to the same prefix. After the binaries stopped changing, the binary and dSYM UUIDs matched and all runtime tests passed. See final-runtime.log. The Windows x86_64 cross-build and 62-page documentation build also passed.
- Worker deltas are archived in the temporary workspace. The native workers were closed, their detached worktrees removed and the Linux QA container removed. Product changes remain in the original working tree.
