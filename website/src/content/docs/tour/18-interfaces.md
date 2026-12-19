---
title: "Interfaces"
sidebar:
  order: 18
---

An interface names the methods its caller can use. A concrete type declares which contracts it implements. Here `apply` calls the same method on two different values.

```go
package main

use "fmt"

type Operation interface {
    eval(n int) int
}

type Add struct {
    implements(Operation)
    delta int
}

type Scale struct {
    implements(Operation)
    factor int
}

fun (a Add) eval(n int) int { return n + a.delta }
fun (s @Scale) eval(n int) int { return n * s.factor }

fun apply(op Operation, n int) int {
    return op.eval(n)
}

pub fun main() {
    fmt.println(apply(Add{delta: 2}, 40))
    fmt.println(apply(Scale{factor: 2}, 21))
}
```

Both lines print `42`. At compile time, Run checks each implementation against `Operation`. At runtime, `op.eval(n)` selects the method for the value passed to `apply`. This is dynamic dispatch.

## Values and references

Passing a value gives the interface its own receiver. Pass `&value` to let a method update the original. A read-only `@value` can satisfy a contract whose methods only need a value or a read-only reference.

A type can list several interfaces in `implements(...)`. An interface can also be passed to a function that requires a subset of its methods.

## Checking a dynamic value

A nullable result lets the caller handle a failed assertion. Add this function to the example above.

```go
fun asOperation(value any) Operation? {
    return value
}
```

Calling `asOperation(Add{delta: 2})` returns an operation. Calling `asOperation(42)` returns null.
