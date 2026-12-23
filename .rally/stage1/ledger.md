# Stage 1 bootstrap
Local target: build the compiler written in Run with stage 0. Compare the new frontend against Zig through the normal CLI on the same files.
Worktrees were detached from a snapshot of the working tree. Shared Rex host has no per-invocation pane identifier. Native workers use inherited model, no descendants.
- Tesla 01a2833b-5adb-7c60-be18-521860fd5ee6 — ranges
- Gauss 01a2833b-5a6f-7993-80e3-e08797dd0c2b — returned ownership
- Raman 01a2833b-5b4c-73d3-b962-76815f3c3d44 — source file I/O and process arguments
- Ohm 01a2833b-59f2-7993-85ce-4ec3682c98cb — character literals
- Ampere 01a2833b-5bcd-7b40-aa45-05232bf9d621 — source package loading
Coordinator implements the Run lexer, differential checks and integration.
The five first-wave changes are integrated. The Run lexer matched 143 inputs using the compiled package and file I/O. Range views retain their backing allocation when ownership is transferred on return. New compiler checks cover byte-string conversion and inferred allocation capacities. The installed C runtime test binary now has its matching macOS dSYM, and all 117 runtime cases pass.
Second wave uses the integrated frontend baseline:
- Aristotle 01a28346-7819-74c3-bfc1-10635d0982df — recursive-descent parser written in Run and AST differential checks
- Beauvoir 01a28346-7711-77f3-9d88-cb573872ca91 — source package types and method resolution
- Rawls 01a28346-77aa-7233-918f-bb35ffe955f6 — module globals
- Newton 01a28346-7919-7311-be1e-86e542a30146 — collection iteration and pattern binding types
- Boyle 01a28346-7899-7c61-8bf2-b13dae7a1176 — bootstrap subprocess support
- Boole 01a28347-9754-7090-bb36-e2ddb2f44625 — ownership of fields in compiler data structures

Integrated the second wave and closed the workers. Aggregate return/storage regression exercised with allocation counters.
- Lagrange 01a2834d-01f2-7790-b61f-7149e3a3dc61 — independent Run backend and self-compilation harness
- Laplace 01a2834e-3c21-7320-854f-74c94defa59d — default scheduler stability on ordinary compiler workloads
- Bacon 01a28351-8ed2-7520-9d0d-04e92193d9c7 — maps/slices stdlib dynamic collection support
- Maxwell 01a28351-94b0-7610-98fa-017b0232974b — variadics and stdlib/path
- Hubble 01a28351-9261-75b0-8d7b-f1b0bd125e0c — driver, directory and native linker (integrated and closed)
- Herschel 01a28358-6983-7ee1-87ec-bfbf6ef845da — cross-package type compatibility in the stdlib check suite
- Hegel 01a28358-6712-73a1-b156-e8e5fb0ebd04 — stdlib source compatibility
Two generations of the actual native driver compiled the unmodified 14-file compiler package to identical C. Full default-scheduler runs exposed intermittent process failures; runtime fix and integrated rerun are pending.
Integrated native backend, typed variadics/path and scheduler. All these workers are closed. Shared runtime entry point and stack checks are used by both C emitters. Native default-scheduler rollover passed, both stages emitted 388934 identical bytes, 60/60 large AST runs matched. 118 runtime tests, 34 Python compiler tests, 6 driver tests passed.
- Bernoulli 01a2835c-76de-7112-bd01-a6d30b38b1c9 — Linux poller fallback for systems that cannot initialize io_uring
- Cicero 01a2835f-a375-7291-856c-63c7cfe1878c — Unicode string iteration across both compilers
- Dalton 01a2835f-a0f7-75c1-8b71-123625f7fc5f — native OS entropy and correct byte buffer lengths
- Volta 01a28361-1430-7d21-bf9f-03a39ef8a6bf — grouped nullable types and nominal Duration conversions
Linux poller fallback verified in ordinary Linux arm64 Docker and integrated. Worker closed.
All assigned workers finished and were closed. Archived all worker patches with their snapshot bases and removed the task's detached worktrees. Only the original main checkout remains.
The integrated 14-file compiler emitted identical C (392143 bytes, SHA-256 7b4f56ec509bb3e15a5f90b390e31c641b94818514799f7eed4763a669c4ef40) in native macOS Debug and ReleaseSafe bootstrap and in ordinary Linux arm64 Docker. Both hosts ran the Stage 3 smoke program. On macOS the final large AST stress produced 1171856 matching stdout bytes per run across all 60 runs.
The final Stage 2 corpus result was 73 native matches, 43 invalid rejections, and 46 unsupported valid programs. Stage 0 checked 88/91 stdlib files and produced 8/14 bootstrap library objects. The 40 standalone CLI checks and 6 native driver checks passed.
Final macOS combined build, 50/50 steps successful. 453 compiler unit tests, 162/162 e2e cases, 120 runtime tests, lexer 181/181 and parser 326/326 comparisons passed. The three fuzz replay targets, example builds and WASM playground passed. Linux arm64 had 453/453 unit and 121/121 runtime tests, plus a native entropy test. Windows x86-64 cross-build passed. Final detailed logs are in the directory named by workspace.
