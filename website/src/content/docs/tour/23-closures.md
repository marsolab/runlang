---
title: "Closures"
sidebar:
  order: 23
---

Functions in Run are first-class values. They can be assigned to variables, passed as arguments, and returned from other functions.

```go
package main

use "fmt"

fun apply(x int, f fun(int) int) int {
    return f(x)
}

pub fun main() {
    double := fun(x int) int { return x * 2 }
    fmt.println(apply(5, double)) // 10
}
```

## Capturing variables

Closures capture variables from their enclosing scope **by reference**. The closure and the enclosing function share the same variable.

```go
package main

use "fmt"

pub fun main() {
    var x = 0
    inc := fun() { x = x + 1 }
    inc()
    inc()
    fmt.println(x) // 2
    x = 10
    inc()
    fmt.println(x) // 11
}
```

A closure can outlive the function that created it:

```go
package main

use "fmt"

fun makeCounter() fun() int {
    var count = 0
    return fun() int {
        count = count + 1
        return count
    }
}

pub fun main() {
    counter := makeCounter()
    fmt.println(counter()) // 1
    fmt.println(counter()) // 2
    other := makeCounter()
    fmt.println(other())   // 1
}
```

Each call to `makeCounter` creates a new, independent `count`. Each loop iteration also gets its own copy of a variable declared in the loop. Closures created in different iterations therefore do not share it.

Captured variables keep their declared mutability. A closure cannot assign to a variable declared with `:=`. Closures can be stored in records, slices and maps, passed to functions and nested inside other closures.

## Ownership of captured variables

Run has no garbage collector, so every captured variable has exactly one owner:

- At first, the function that declares the variable owns it.
- When a closure escapes, it takes ownership. A closure escapes when that function returns it, stores it in a global, or stores it in a record, slice or map that outlives the function.
- Every other holder only borrows the variable. This includes the declaring function and other closures.

If the owner is destroyed while a borrower still uses the variable, the program stops with:

```
run: captured variable used after the closure or frame that owned it was destroyed
```

For example:

```go
var handler fun() int

pub fun main() {
    var n = 5
    handler = fun() int { return n } // the global now owns n
    handler = fun() int { return 0 } // the old closure and n are destroyed
    fmt.println(n)                   // stops: n no longer exists
}
```

A store moves a captured variable only when the declaring function performs it. If you pass a closure to another function that stores it in a global, the variable still dies when the declaring function returns. To keep such a closure, return it or store it from the function that declares the variable.

## Closures and `run`

A closure started with `run` executes on another green thread, so it receives a **copy** of each captured variable. The compiler enforces two rules that make the copy indistinguishable from sharing:

- Captured types must be safe to copy between tasks. Slices, maps, references and function values are rejected.
- The variable must not be assigned after the closure captures it. This applies both inside the closure and in the enclosing function.

```go
pub fun main() {
    total := 42
    run fun() { fmt.println(total) }() // ok: total is never assigned again

    var count = 0
    run fun() { fmt.println(count) }()
    count = 1 // error: count is assigned after the capture
}
```

Use [channels](/tour/25-channels/) to send results back from a green thread.
