# Bootstrapping Run

`bootstrap/run.c` is the self-hosted compiler translated into C. Zig 0.16.0 compiles it for the build host and links it against the Run runtime. The resulting executable reads the package in `stage1/` and emits a translation unit for the requested target. The installed compiler and every subsequent generation read ordinary Run source.

```sh
zig build
zig-out/bin/run run examples/hello/main.run
zig build bootstrap
zig build verify-seed
```

The bootstrap test builds two successive native compilers, compares their generated C byte for byte and executes programs built with them. The snapshot check additionally compares that C to `run.c` and its SHA-256 in `SHA256SUMS`. After a compiler change, run `zig build update-seed`, review the Run sources and generated diff together, then run `zig build verify-seed test-stage1-parity`. The regeneration step builds a fresh native compiler before replacing the snapshot.

For a clean-room check with the editor adapters, runtime and compiler sources as the only language implementation, copy the build inputs to an empty directory. Python 3 is used by the verification scripts.

```sh
python3 bootstrap/clean.py /tmp/run-clean
cd /tmp/run-clean
zig build
zig build verify-seed test-stage1-parity
```

## Direct machine-code bootstrap

```sh
zig build -Doptimize=ReleaseFast bootstrap-native test-native-corpus
python3 tests/native_codegen/bootstrap.py --prefix zig-out --corpus
```

`bootstrap-native` takes the installed compiler, builds two successive generations using `--backend=native` with an empty `PATH`, and requires identical executable bytes. Both builds use the prebuilt Run SDK and Run linker. The last generation compiles and runs interface programs. The Python command also runs the full corpus through that generation. `test-native-corpus` checks the installed compiler directly.

The compatibility target `zig build stage1` installs the same executable under both `bin/run` and `bin/runc1`. The default C backend uses `zig cc`. Direct machine-code builds use `run build --backend=native` with an installed runtime SDK and `run-tools`. Emitting C with `run build --emit-c-only FILE INPUT` requires the installed package catalog and sources and works without a native compiler on PATH.
