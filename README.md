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

Run's compiler is written in Run. Install **Zig 0.16.0** to build the bootstrap C snapshot, native runtime and tool adapters.

### Build from Source

```bash
git clone https://github.com/marsolab/runlang.git
cd runlang
zig build
```

This produces the `run` compiler binary.

### Usage

```bash
# Compile and run a program
zig build run -- run hello.run

# Compile to a native binary
zig build run -- build hello.run

# Generate machine code and link with the installed Run tools
zig-out/bin/run build --backend=native -o hello hello.run

# Type-check without compiling
zig build run -- check hello.run

# Debug: dump lexer tokens
zig build run -- tokens hello.run

# Debug: dump parsed AST
zig build run -- ast hello.run
```

### Run Tests

```bash
zig build test
```

## Learn the Language

- **[Language Tour](https://runlang.dev/tour/00-introduction/)** — a 40-part progressive tutorial covering everything from hello world to concurrency and memory management
- **[Language Specification](SPEC.md)** — complete reference for Run's syntax, type system, memory model, and standard library design

## Current Status

The default build installs the self-hosted Run compiler. It starts from the C snapshot in `bootstrap/run.c` and compiles the package in `stage1/`. The default backend uses `zig cc`. With an installed SDK, `run build --backend=native -o app main.run` generates instructions, writes an object and links it with Run. Use `--linker=run` on its own to link C-generated objects with Run. Desktop, WASI and mobile target names and examples are in the [compiler reference](website/src/content/docs/reference/compiler-status.md).

```sh
zig build
zig-out/bin/run build -o hello tests/e2e/cases/fn_params.run
./hello    # prints 7
zig build bootstrap verify-seed
zig build test-stage1-parity
zig build -Doptimize=ReleaseFast bootstrap-native test-native-corpus
```

The bootstrap gate compares the generated C across two compiler generations. The parity gate checks native behavior and diagnostics against fixture expectations, including package loading and lifetime checks. [Bootstrap instructions](bootstrap/README.md)

| Component | Status |
|---|---|
| Lexer | Complete |
| Parser | Complete |
| Naming conventions | Complete |
| Name resolution | Complete |
| Type checking | In progress |
| IR lowering and C code generation | Reproduces the compiler snapshot |
| Direct code generation | Rebuilds the compiler and emits Mach-O, ELF, COFF and WebAssembly objects |
| Runtime library | MVP |
| Standard library | In progress |

This is a great time to get involved — the language design is taking shape, and there are significant pieces to build. See the [runtime design documentation](https://runlang.dev/runtime/overview/) on the website.

## Project Structure

```
bootstrap/        C snapshot, checksum and reproduction tools
stage1/           Run compiler, native driver and CLI commands
src/              Shared syntax data, editor tooling and browser adapters
src/runtime/      C runtime, scheduler, channels and runtime tests
stdlib/           Standard library packages shipped with the compiler
tests/            Frontend, semantic, native, package and bootstrap tests
tools/playground/ Browser reactor using the Run frontend
archive/stage0/   Historical Zig frontend sources
```

## Contributing

Contributions are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup, code style, and how to submit changes.

Please read our [Code of Conduct](CODE_OF_CONDUCT.md) before participating.

## License

[MIT](LICENSE) — Marsolab
