---
title: "Compiler Status"
sidebar:
  order: 1
---

:::note[Development preview]
This page describes the self-hosted compiler in development. The build commands require a checkout with `stage1/` and `bootstrap/run.c`. For the public toolchain, see [Installation](/getting-started/installation/).
:::

Run is self-hosted. The installed compiler builds applications, libraries and its own compiler package. Its default backend emits C. Zig 0.16.0 compiles those objects. Select the Run linker with `--linker=run` during a build or use `run link` for existing objects and archives.

## Direct machine-code generation

`run build --backend=native` generates target instructions from checked Run source. The Run frontend lowers functions to an instruction stream with numbered local slots and branch destinations. The installed `run-tools` encodes those instructions and writes a relocatable object. Executable and shared-library builds then use the Run linker. This path works with a prebuilt runtime SDK and an empty `PATH`.

```sh
run build --backend=native -o app main.run
run build --backend=native -c --target x86_64-windows-gnu -o math.obj math/
run build --backend=native --target wasm32-freestanding -o math.wasm math/
run build --backend=native --shared --target aarch64-ios --runtime-prefix sdk/ios-arm64 -o libmath.dylib math/
```

The native backend generates objects for every target below. It supports integer and floating-point arithmetic, vector operations lowered to individual lanes, functions and callbacks, globals, records, tagged values, checked references, strings, slices, maps, channels and tasks. Method calls through [interfaces](/tour/18-interfaces/) select an implementation at runtime. Both value and reference receivers work with local, imported and SDK contracts.

Use `wasm32-freestanding` for scalar functions and immutable numeric globals that can run without a runtime. Use `wasm32-wasi` for a command with the Run runtime. For a C caller, export functions with 64-bit integer arguments and results. Managed values use an internal ABI. Use the default C backend for `-g` source debugging or C output. Unsupported requests fail with a diagnostic.

Run `zig build test-native-codegen` for direct execution, C comparisons and ABI checks. On macOS and Linux, `zig build test-native-corpus` requires every valid fixture to run and every invalid input to fail for the expected reason. The [direct bootstrap](/reference/self-hosting-plan/) builds two generations of the compiler without invoking a C compiler.

The matrix harness checks objects, links programs and tests independent consumers. Execution checks cover macOS arm64, both Linux architectures, both Windows architectures under Wine, all four Android ABIs in Bionic userspace, and both Wasm targets under Node. The Intel macOS executable and three iOS libraries have cross-link checks. Device behavior still needs separate verification.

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
| Frontend | The lexer and parser match 282 token and 430 AST expectations. |
| Semantic checker | The regression suite covers 180 semantic cases. It checks 91 standard library sources and rejects two deliberately introduced errors per file. |
| Default C backend | The installed compiler and its successor reproduce the expected output and termination of 135 programs. All 59 invalid inputs must fail with the expected diagnostic in `check`, `build` and `ir`. |
| Direct machine-code backend | All 135 valid programs reproduce the expected output and termination on macOS arm64. The compiler rejects 59 invalid programs with the expected diagnostics. |
| Self-compilation | Two generations emit byte-identical C on Linux arm64 and macOS arm64. Direct self-compilation also checks the executable bytes on the same host. |
| Tooling | The installed distribution supports formatting, language-server requests and source breakpoints. The browser playground uses the Run frontend. |

Type checking covers more constructs than native execution. Calls through [interfaces](/tour/18-interfaces/) support user packages and SDK contracts. Closures that capture local variables remain unsupported. Standard library packages also differ in implementation coverage. See the [self-hosting verification and migration history](/reference/self-hosting-plan/).

## Behavior at the limits

- `run run` and the `run file.run` shorthand use a temporary executable. Passing `-o` keeps the named executable after it exits. The compiler checks for aliases of input and SDK files before writing outputs.
- Deeply nested syntax and long operator chains produce a source diagnostic. The parser limits recursive nesting to 128 levels and expression tree depth to 256. `run fmt` reports parse failures and leaves the failing file untouched.
- The native backend loads `cmp`, `math/bits`, `mime`, `regex` and `url` from the installed standard library sources. Regex matching uses byte offsets. Group nesting is limited to 64 levels.
- A channel send or a spawned task cannot copy interface values, including interfaces nested in a record. The compiler checks both user-defined and SDK interfaces. If an `any` value hides a receiver, the runtime checks it before transfer.
- In the `context` package, call `result.cancel()` on the returned `CancelResult`. Cancellation is a method that uses storage owned by the result. Parent cancellation and automatic deadline notification remain incomplete.
- The browser playground shares the compiler frontend. Its evaluator implements a subset of Run and checks the input before executing it.

## Compiler source

| Path | Responsibility |
| --- | --- |
| `stage1/main.run`, `stage1/command_*.run` | Public commands and argument handling |
| `stage1/lexer.run`, `stage1/parser*.run` | Tokens, syntax trees and parse errors |
| `stage1/driver_sources.run`, `stage1/target_c_packages.run` | Package discovery, imports and symbol visibility |
| `stage1/check*.run` | Semantic checks and source diagnostics |
| `stage1/dispatch.run`, `stage1/target_c_dispatch.run`, `stage1/ir_interfaces.run` | Interface compatibility, method tables, checked receivers and indirect calls |
| `stage1/literals.run`, `stage1/switch_patterns.run` | Literal validation, pattern binding and switch coverage |
| `stage1/ir*.run` | Typed intermediate representation for `run ir` |
| `stage1/target_c*.run` | C generation, including ownership, calls and task spawning |
| `stage1/native_*.run`, `src/native_*.zig` | Direct instruction lowering, target encoding and object writers |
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
