---
title: "Compiler Status"
sidebar:
  order: 1
---

:::note[Development preview]
This page describes the self-hosted compiler in development. The build commands require a checkout with `stage1/` and `bootstrap/run.c`. For the public toolchain, see [Installation](/getting-started/installation/).
:::

Run is self-hosted. The installed compiler builds applications, libraries and its own compiler package. Its native backend emits C. Zig 0.16.0 compiles the objects. Select the Run linker with `--linker=run` during a build or use `run link` for existing objects and archives.

## Link targets

| System | Target names | Output |
| --- | --- | --- |
| macOS | `aarch64-macos`, `x86_64-macos` | Mach-O executable |
| Linux with glibc | `aarch64-linux-gnu`, `x86_64-linux-gnu` | ELF executable |
| Windows | `aarch64-windows-gnu`, `x86_64-windows-gnu` | PE32+ console executable |
| WebAssembly | `wasm32-wasi`, `wasm32-freestanding` | WASI Preview 1 command or standalone module from objects |
| Android | `aarch64-linux-android`, `arm-linux-androideabi`, `x86-linux-android`, `x86_64-linux-android` | ELF shared library |
| iOS device | `aarch64-ios` | Mach-O dynamic library |
| iOS Simulator | `aarch64-ios-simulator`, `x86_64-ios-simulator` | Simulator Mach-O dynamic library |

```sh
run build --linker=run -o app main.run
run link -o app entry.o libexample.a
zig build runtime -Dtarget=aarch64-linux-gnu -p sdk/linux-arm64
run build --linker=run --target aarch64-linux-gnu --runtime-prefix sdk/linux-arm64 -o app-linux main.run
```

The host compiler and its adjacent `run-tools` perform cross-linking. Supply the target's headers and runtime through `--runtime-prefix`. Linux executables use the recorded runtime directory or the platform loader's search path. On Windows, distribute `runrt-link.dll` beside the executable or place its directory on `PATH`. On macOS, the executable records the selected dylib location. Use the default Zig link path for source-level debugging with `-g`.

```sh
zig build runtime -Dtarget=wasm32-wasi -p sdk/wasi
run build --linker=run --target wasm32-wasi --runtime-prefix sdk/wasi -o app.wasm main.run
run link --target wasm32-freestanding -o module.wasm funcs.o
```

The WASI runtime installation stages its startup object and libraries. A WASI Preview 1 host can run the resulting command.

### Libraries for mobile applications

Compile a Run library package with public functions. Its C entry points use the `run_main__` prefix. Build one runtime SDK per ABI. The following example builds an arm64 iOS device library.

```sh
python3 tools/build_mobile_runtime.py --target ios-arm64 --output sdk/ios-arm64
run build --linker=run --shared --target aarch64-ios --runtime-prefix sdk/ios-arm64 \
  --sysroot "$(xcrun --sdk iphoneos --show-sdk-path)" -o liblogic.dylib logic/
```

Use the matching simulator SDK and target for simulator builds. Embed the runtime and application library using the app's normal Xcode signing and distribution process.

```sh
python3 tools/build_mobile_runtime.py --target android-arm64-v8a --ndk "$ANDROID_NDK_HOME" --output sdk/android-arm64
run build --linker=run --shared --target aarch64-linux-android --runtime-prefix sdk/android-arm64 \
  --sysroot "$ANDROID_SYSROOT" -o liblogic.so logic/
```

The Android runtime requires API level 29 or later. The iOS SDK builder defaults to iOS 15.0. Set `ANDROID_SYSROOT` to the NDK's `toolchains/llvm/prebuilt/<host>/sysroot`. Package the resulting application and runtime libraries for each ABI. For existing mobile objects use `run link --shared --target <triple> -o <library> <objects...>`. Pass the target runtime prefix when the objects import Run symbols.

The linkers cover the relocation types emitted for these Run builds and common C objects. ELF and COFF object-level TLS require further implementation. Linux desktop output uses fixed-address ELF executables. Windows and Android libraries must match the target ABI. Mobile builds trap on undefined behavior in the generated C.

## Verified behavior

| Area | Verification |
| --- | --- |
| Frontend | The lexer and parser match 238 token and 386 AST expectations. |
| Semantic checker | The regression suite covers 180 semantic cases and checks all 91 shipped standard library sources. |
| Native backend | The installed compiler and its successor reproduce the expected output and termination of 125 programs and reject 55 invalid inputs. |
| Self-compilation | Two generations emit byte-identical C on Linux arm64 and macOS arm64. |
| Tooling | The installed distribution supports formatting, language-server requests and source breakpoints. The browser playground uses the Run frontend. |

Type checking covers more constructs than native execution. Dynamic interface dispatch and capturing closures are examples of limits in the native backend. Standard library packages also differ in implementation coverage. See the [self-hosting verification and migration history](/reference/self-hosting-plan/).

## Compiler source

| Path | Responsibility |
| --- | --- |
| `stage1/main.run`, `stage1/command_*.run` | Public commands and argument handling |
| `stage1/lexer.run`, `stage1/parser*.run` | Tokens, syntax trees and parse errors |
| `stage1/driver_sources.run`, `stage1/target_c_packages.run` | Package discovery, imports and symbol visibility |
| `stage1/check*.run` | Semantic checks and source diagnostics |
| `stage1/ir*.run` | Typed intermediate representation for `run ir` |
| `stage1/target_c*.run` | C generation, including ownership, calls and task spawning |
| `stage1/driver_native.run` | Native compiler and linker invocation |
| `src/runtime/` | Scheduler, channels, memory management and OS bindings |
| `bootstrap/run.c` | Initial compiler snapshot for a clean build |

## Diagnostics

`run check --no-color FILE` prints the source location, the offending line and a caret. Type errors can include conversion notes. Unknown symbols can include suggestions. For example, a reference to a moved slice produces this diagnostic.

```text
error: use of moved value 's'
 --> input.run:7:13
  |
7 |     var u = s
  |             ^ use of moved value 's'
  |
error: aborting due to 1 previous error
```

## Getting Involved

This is a great time to contribute — the language design is taking shape, and there are significant pieces to build. Check the [GitHub Issues](https://github.com/marsolab/runlang/issues) for open tasks.
