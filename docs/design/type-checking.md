# Type checking before native compilation

The goal is for `run check` to report invalid collection types, unsupported
allocations and unavailable direct SDK calls at their source locations.
An application that uses a supported operation must still compile.

| Input | Expected result | Regression tests |
| --- | --- | --- |
| Map types, including nested declarations and named references | Accept `int`, `string` and `any` keys. Reject direct reference values. | [Collection diagnostics](../../tests/unit/test_native.py) |
| Allocation arguments | Reject explicit allocators and extra capacity on fixed arrays. Preserve errors inside the argument. | [Allocation arguments](../../tests/unit/test_native.py) |
| Named test blocks | Report the unsupported syntax and suggest `fun test_name()`. Keep `test` usable as an identifier. | [CLI diagnostics](../../tests/bootstrap/cli.py) |
| Direct SDK calls in a program or its local imports | Check argument types and native availability. Preserve standalone library contract checks. | [SDK contracts](../../tests/e2e/test_native_contract_checks.py) |

## Checking the SDK catalog

From the repository root, build the compiler and run the same comparison as CI.

```sh
zig build
python3 tests/bootstrap/sdk_call_parity.py
```

The [comparison](../../tests/bootstrap/sdk_call_parity.py) generates one
application per public function or method outside internal packages. It
runs `check` and `build -c` with an empty `PATH` and requires the same
acceptance decision for every input. Pass `--reference /path/to/older/run`
to compare the checker against a previous compiler using the same SDK.

A rejected probe can indicate a private receiver, invalid arguments or a
missing implementation. A successful build only establishes that the call
compiles. The comparison does not exercise function bodies, indirect calls
or every possible argument combination.
