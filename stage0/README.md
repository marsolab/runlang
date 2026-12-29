# Stage 0 and comparison code

The [current compiler](../src/compiler/), [runtime](../src/runtime/) and
[standard library](../src/library/) are written in Run. The default compiler
build starts from the [bootstrap snapshot](../bootstrap/run.c). It does not
compile the historical Zig frontend.

| Directory | Purpose |
| --- | --- |
| [compiler/](compiler/) | Archived Zig frontend, its tools and the old library sources. Kept for reference only. |
| [reference/](reference/) | Zig encoders, linkers and a comparison driver used by differential tests and `zig build comparison-sdk`. |
| [runtime/](runtime/) | C translations and assembly used to rebuild the snapshot and exercise the C backend. The generated headers also ship with the optional SDK. |

Edit the Run sources in `src/` and the generators in `ecosystem/tools/`.
From the repository root, run `zig build update-seed` to regenerate the checked-in
translations and the snapshot. Check the result with
`zig build verify-seed test-runtime-policy test-runtime`.
