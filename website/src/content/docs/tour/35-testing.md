---
title: "Testing"
sidebar:
  order: 35
---

`run test` discovers functions whose names start with `test_` and type-checks
the files that define them. A `PASS` means the file passed these checks.
The command does **not** execute test bodies.

## Writing tests

Save this example as `addition_test.run`. The explicit call in `main` lets
you run the check as a program.

```go
package main

use "fmt"
use "os"

fun add(a int, b int) int {
    return a + b
}

fun test_addition() {
    if add(2, 3) != 5 {
        fmt.eprintln("expected 2 + 3 to equal 5")
        os.exit(1)
    }
}

pub fun main() {
    test_addition()
}
```

## Checking and running the example

```sh
run test --verbose addition_test.run
run run addition_test.run
```

Change `return a + b` to `return a - b` and repeat both commands. The types
still match, so `run test` reports a pass. The second command executes
`main`, prints the error and exits with status 1.

## Discovering tests

Pass a file or directory to `run test`. It searches directories recursively.
Use `--filter` to select names containing a substring. The compiler still
checks the entire source file for each selected function.

```sh
run test .
run test --verbose --filter addition .
```

Directory builds skip files ending in `_test.run`. You can pass one of
those files explicitly to `run check` or `run run`. A single file includes
its imports, so keep this example self-contained.

## Proposed test and benchmark blocks

The [testing RFC](/stdlib/testing-rfc/) proposes named blocks with a test
context and composable assertions. The compiler reports the following
syntax as unsupported. Use a function such as `fun test_addition()` today.

```go
test "addition works" (t) {
    t.expect(add(2, 3), t.eq(5))
}
```

The RFC includes examples of [table-driven cases](/stdlib/testing-rfc/#table-driven-tests-first-class),
[subtests](/stdlib/testing-rfc/#subtests), [fuzzing with seed inputs](/stdlib/testing-rfc/#fuzzing-first-class),
[`bench` blocks](/stdlib/testing-rfc/#benchmarks) and [setup and teardown hooks](/stdlib/testing-rfc/#test-lifecycle-hooks).
It also describes [proposed command-line options](/stdlib/testing-rfc/#test-runner-cli)
for parallel execution and coverage.
