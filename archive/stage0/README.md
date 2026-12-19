# Historical Zig frontend

These files preserve the former language implementation, including the fixes and inline tests from the migration. The active compiler package is `stage1/`. Its test oracles live in `tests/`. The build, distribution and bootstrap use the active package and the C snapshot in `bootstrap/`.

The shared syntax data types, editor adapters and runtime still in use live in `src/`. The historical source-package list here used compile-time includes. The current installation supplies `share/run/stdlib/packages.txt` and the corresponding Run sources.
