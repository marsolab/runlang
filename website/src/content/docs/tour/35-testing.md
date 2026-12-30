---
title: "Testing"
sidebar:
  order: 35
---

`run test` builds a native executable for each package and runs the selected
tests. A failed assertion, unhandled error, process failure or timeout makes
the command exit with a nonzero status.

## Writing tests

Save this example as `addition_test.run`.

```go
package sample

fun add(a int, b int) int { return a + b }

test "addition works" (t) {
    t.expect(add(2, 3), t.eq(5))
    t.assert_eq(add(-1, 1), 0)
}

for test "addition" in [
    "positive" :: { x: 2, y: 3, want: 5 },
    "negative" :: { x: -1, y: 1, want: 0 },
] (t) {
    t.expect(add(row.x, row.y), t.eq(row.want))
}
```

```sh
run test -v addition_test.run
run test --filter negative .
```

Change `a + b` to `a - b` to see the failure report. `t.expect` and
`t.error` record a failure and continue the test. A failing `t.assert`,
`t.fatal`, `t.failNow` or `t.skip` ends the body. Use `defer` for cleanup.
The runner shows failed tests and their logs by default. `-v` or
`--verbose` also shows passes, skips and logs from successful tests.

## Discovering tests

A directory argument searches packages recursively. `--filter` selects
names containing the given text. An explicit `*_test.run` file includes
ordinary source files from its package. External tests in a different
package use imports. A function named `test_example` with no parameters
or one `&testing.T` parameter is also a test. Directory builds exclude
`*_test.run` files. Ordinary builds strip named test and benchmark blocks.

Use `test beforeAll { ... }` and `test afterAll { ... }` for a file's
setup and teardown. `beforeEach` and `afterEach` run around each case.
Call `t.tempDir()` for a directory owned by the test. The runner cleans
it up after the test and its subtests return.

## Subtests and parallel execution

```go
package sample

use "testing"

test "parallel example" (t) {
    t.parallel()
    t.run("a child", fun(child &testing.T) {
        child.log(child.name())
    })
}
```

Call `t.parallel()` first. Parallel top-level tests resume on green threads
after the sequential tests. `--parallel N` limits concurrency and defaults
to the CPU count. Parallel subtest callbacks wait for their parent body to
return and run on its thread, where their captured values live.
`--timeout 30s` sets a package deadline. The default is ten minutes and
`--timeout 0` disables it. A process exit can interrupt cleanup.

## Benchmarks and fuzz inputs

```go
package sample

use "strconv"

test "integer roundtrip" fuzz(n int) seed [0, -1, 123] (t) {
    t.assert_eq(try strconv.atoi(strconv.itoa(n)), n)
}

bench "integer format" (b) {
    for i in 0..b.n { strconv.itoa(i) }
}
```

A normal run replays the seeds and saved inputs from
`testdata/fuzz/<name>/`. Fuzz inputs may be `int`, `bool`, `f64`, `string`
or `[]byte`. For several arguments use tuples such as
`seed [(1, "a"), (2, "b")]`. `--fuzz` selects tests by regular expression
and mutates the corpus. A failing assertion saves the input for replay.

```sh
run test --fuzz roundtrip --fuzztime 5s .
run test --bench format --benchtime 1s .
```

Both durations default to one second. Use an iteration count such as
`--benchtime 100x` or `--fuzztime 20x` for a fixed budget. Benchmarks
report nanoseconds per operation and can use `b.bytesPerOp` and
`b.reportMetric` for additional measurements.
