# Run

[![Runtime CI](https://github.com/marsolab/runlang/actions/workflows/runtime-ci.yml/badge.svg)](https://github.com/marsolab/runlang/actions/workflows/runtime-ci.yml)

A systems programming language combining Go's simplicity with low-level control.

Run targets developers who want memory safety, performance, and straightforward syntax — without a garbage collector or borrow checker. It uses **generational references** for memory safety with deterministic destruction, keeping the language simple while giving you full control.

## A Quick Look

```run
pub type Point struct {
    x f64
    y f64
}

fun (p @Point) length() f64 {
    return math.sqrt(p.x * p.x + p.y * p.y)
}

fun (p &Point) translate(dx f64, dy f64) {
    p.x = p.x + dx
    p.y = p.y + dy
}

pub fun main() {
    p := Point{ x: 3.0, y: 4.0 }
    p.translate(1.0, -1.0)

    content := try readFile("config.txt") :: "loading config"
    fmt.println(content)
}
```

## Key Features

- **Memory safety without GC or borrow checker** — generational references catch use-after-free at runtime with minimal overhead. Owning references auto-free on scope exit.
- **Go-style methods** — receivers declared outside the struct: `fun (p &Point) move(dx f64) { ... }`. Three receiver types: `&T` (read/write), `@T` (read-only), `T` (value copy).
- **Error unions with context** — functions return `!T` for fallible operations. Propagate with `try` and attach context: `try expr :: "loading config"`.
- **Sum types and pattern matching** — `type State = .loading | .ready(Data) | .error(string)` with exhaustive `switch`.
- **Green threads and channels** — `run my_function()` spawns lightweight threads. Communicate with `chan[T]` channels.
- **Nullable types** — `T?` with compile-time null safety. Must handle `null` explicitly.
- **No generics by design** — built-in collections (slices, maps, channels) have language-level support, keeping the type system simple.
- **Newlines are significant** — no semicolons, clean visual structure.

## Getting Started

### Prerequisites

Run's compiler and runtime are written in Run. Start with a host C compiler on macOS or Linux, or use **Zig 0.16.0** for the first build. Python 3 runs the optional bootstrap wrapper and test tools.

### Build from Source

Clone the repository, then run the build and test commands from its root.

```bash
git clone https://github.com/marsolab/runlang.git
cd runlang
python3 bootstrap/native.py --prefix run-out
export PATH="$PWD/run-out/bin:$PATH"
```

The wrapper verifies and compiles `bootstrap/run.c` once. Run builds the installed compiler from source with an empty `PATH`. See [the standalone instructions](bootstrap/README.md) for a build without Python or Zig.

If you have `v0.1.0-alpha.1`, use the wrapper above or [build the new compiler with the installed release](bootstrap/README.md#upgrading-from-alpha-1). A compiler built from `ba011be` can run `run install --prefix next .` directly.

### Usage

```bash
run run examples/hello
run build -o hello examples/hello
run check examples/hello
run tokens examples/hello/main.run
run ast examples/hello/main.run
run install --prefix next .
```

### Run Tests

```bash
zig build test
```

## Learn the Language

- **[Language Tour](https://runlang.dev/tour/00-introduction/)** — a 40-part progressive tutorial covering everything from hello world to concurrency and memory management
- **[Language Specification](SPEC.md)** — complete reference for Run's syntax, type system, memory model, and standard library design

## Current Status

The native backend and linker are the default. Each linked program includes a runtime built from Run sources for its target. An installation needs `bin/run` and `share/run`. For cross-compilation, ABI exports and mobile libraries see the [compiler reference](website/src/content/docs/reference/compiler-status.md).

```sh
zig build
zig-out/bin/run build -o hello tests/e2e/cases/fn_params.run
./hello    # prints 7
zig build -Doptimize=ReleaseFast bootstrap-native
zig build test-source-runtime test-source-corpus test-source-wasm test-source-windows
zig build bootstrap verify-seed test-stage1-parity
```

The native bootstrap checks byte-for-byte agreement between generations 2 and 3, each rebuilt in isolation. The C and Zig comparison tools live under [`stage0/reference/`](stage0/reference/). See [the migration audit](bootstrap/MIGRATION.md) for the initial dependencies and verification results.

| Component | Status |
|---|---|
| Lexer | Complete |
| Parser | Complete |
| Naming conventions | Complete |
| Name resolution | Complete |
| Type checking | In progress |
| IR lowering and C code generation | Reproduces the compiler snapshot |
| Direct code generation | Rebuilds the compiler and emits Mach-O, ELF, COFF and WebAssembly objects |
| Runtime library | Run sources with platform ABI bindings and context switching |
| Standard library | In progress |

This is a great time to get involved — the language design is taking shape, and there are significant pieces to build. See the [runtime design documentation](https://runlang.dev/runtime/overview/) on the website.

## Project Structure

| Directory | Contents | Commands from the repository root |
|---|---|---|
| [src/](src/) | Compiler, runtime and standard library sources | `run check src/compiler` |
| [bootstrap/](bootstrap/) | Compiler snapshot and source installation | `make build` |
| [stage0/](stage0/) | Historical Zig frontend, comparison tools, SDK headers and bootstrap runtime inputs | `zig build comparison-sdk` |
| [benchmarks/](benchmarks/) | Compiler and runtime measurements | `zig build -Doptimize=ReleaseFast bench-runtime` |
| [tests/](tests/) | Compiler tests, runtime C tests and cross-platform fixtures | `make test`, `make test-e2e` |
| [ecosystem/](ecosystem/) | [Editor integrations](ecosystem/editors/) and [tools](ecosystem/tools/) for the playground, SDK and standard library | `make wasm` |
| [examples/](examples/) | Sample programs | `run run examples/hello` |
| [packaging/](packaging/) | Linux package definitions for Arch, Debian, RPM and Snap | — |
| [scripts/](scripts/) | Release, signing and installation tools | — |
| [docs/](docs/) | [Language design notes](docs/design/closures.md) and the [standard library issue directory](docs/stdlib/backlog/README.md) | — |
| [website/](website/) | Documentation, Playground, blog deployment and design guide | `make website-install`, `make website-dev` |

The [compiler](src/compiler/) starts from a [C snapshot](bootstrap/) and builds the
[runtime](src/runtime/) from source. The [standard library](src/library/),
[examples](examples/) and [test suites](tests/) use the same toolchain.

## Contributing

Contributions are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup, code style, and how to submit changes.

Please read our [Code of Conduct](CODE_OF_CONDUCT.md) before participating.

## License

[MIT](LICENSE) — Marsolab
