---
title: "Maps"
sidebar:
  order: 15
---

Maps are unordered collections of key-value pairs. Create a map with
`alloc(map[K]V)`, then assign a value to each key.

```go
package main

use "fmt"

pub fun main() {
    ages := alloc(map[string]int)
    ages["Alice"] = 30
    ages["Bob"] = 25

    fmt.println(ages["Alice"]) // 30

    ages["Charlie"] = 35
    fmt.println(ages["Charlie"]) // 35
}
```

The key type must be `int`, `string` or `any`. A map cannot store a direct
`&T` or `@T` reference as its value, even through a named type. For example,
`run check` rejects both `map[bool]int` and `map[int]&int`.

For an initial capacity hint, pass an integer as the second argument to
`alloc`, as in `alloc(map[string]int, 32)`. Maps use the
[default allocator](/tour/34-allocators/).
