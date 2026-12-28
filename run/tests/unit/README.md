# Installed compiler regression tests

Run the standalone gate from the `run/` directory with Zig 0.16 on PATH.

```sh
python3 tests/regression.py --compiler /path/to/install/bin/run --runtime-prefix /path/to/install --full
```

The installation supplies the active Run compiler, its tooling executable, runtime headers, archives and shipped sources. The self-compilation and parser-layout checks read the current compiler package from `src/compiler/`. Use `--source-dir` for a checkout with a different package location. The unit-only gate omits `--full`. Use `--suite lexer`, `--suite parser`, `--suite semantics` `--suite formatter` or `--suite diagnostics` to isolate a group.

## Oracle coverage

| Test | Observation |
| --- | --- |
| `lexer.json` | Original lexer cases, including arbitrary input bytes, captured token text, positions and stderr |
| `parser.json` and `parser_layout.run` | Public AST and errors plus main token indices, every extra-data slot, package token and all diagnostic fields for the original parser cases |
| `semantics.json` | Source-level resolver and typechecker acceptance, rejection and expected diagnostic reasons |
| `diagnostics.json` | Exact plain-text diagnostics, source spans, caret labels, conversion notes and typo help for independent and multiple errors |
| `formatter.json` | Formatted text and idempotence |
| `test_native.py` | Optimized and unoptimized IR, dead functions, folded constants, diagnostics without output artifacts, wrapping arithmetic, typed SIMD computation and aligned storage, project scaffolding, and test discovery |
| `../bootstrap/backend.py --corpus` | Rebuilds through Stage 3, compares generated C, enforces time and RSS limits, runs every native fixture, checks ownership and package imports |
| `../bootstrap/{lexer,parser}.py` | Captures status and hashes both output streams across compiler, e2e and grammar inputs. The AST cases also include stdlib and package inputs |
| `../fuzz.py` | Replays original seeds, repository corpus, reproducible mutations and arbitrary byte inputs through the public CLI |

The full gate also runs the CLI, language-service, driver, stdlib, reproducibility and linked-object tests. Native fixture comments specify output lines, compiler errors, exit statuses and signals. The runtime abort fixtures expect both SIGABRT and its diagnostic.

The original Zig unit tests also exercised internal IR instruction constructors, Zig-specific allocation, and enum and storage layouts. The portable gate tests their observable consequences through generated programs, IR and lifetime probes. Parser storage has an explicit layout oracle. The Zig runtime and supported-platform debugger integration have separate test targets.

## Intentional frontend output changes

The checked-in digest manifests include file names as well as outputs. Adding a source file changes the expected inventory. To review a frontend change against an independently trusted compiler, run both commands with `--reference /path/to/reference/run`. To deliberately update the manifests, add `--record` and review the resulting diff. An ordinary test run only reads the manifests. Supply the original compiler explicitly to `backend.py --stage0` for an additional live native differential.
