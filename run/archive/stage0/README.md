# Historical Zig frontend

These files preserve the former language implementation, including the fixes and inline tests from the migration. The active compiler package is `stage1/`. Its test oracles live in `tests/`. The build, distribution and bootstrap use the active package and the C snapshot in `bootstrap/`.

The former formatter, editor and debugger adapters, and playground reactor are preserved here as historical sources. They no longer form a standalone build. Current implementations live in `stage1/`, `tools/playground/` and `src/runtime/`. The separate reference tests in `tests/reference/` retain the old encoders and linkers. The current installation supplies `share/run/stdlib/packages.txt` and the corresponding Run sources.
