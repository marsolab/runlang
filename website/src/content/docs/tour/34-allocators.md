---
title: "Allocators"
sidebar:
  order: 34
---

Run uses the default global allocator. Use `alloc` to choose the type of
storage and, for a slice, map or channel, an optional integer capacity.

## Choosing a capacity

A slice starts empty. Reserving space for three names gives the first three
calls to `append` room to store their values.

```go
package main

use "fmt"

pub fun main() {
    names := alloc([]string, 3)
    names = append(names, "Alice")
    names = append(names, "Bob")
    names = append(names, "Charlie")
    fmt.println(names[0]) // Alice
}
```

| Expression | Result |
| --- | --- |
| `alloc([]int)` | Empty slice with zero initial capacity |
| `alloc(map[string]int, 32)` | Empty map with a capacity hint of 32 entries |
| `alloc(chan[string], 8)` | Channel with room for eight buffered messages |
| `alloc([16]byte)` | Reference to a zero-initialized 16-byte array |

Omitting the capacity gives a [map](/tour/15-maps/) its default bucket count
and creates an unbuffered [channel](/tour/25-channels/). Fixed arrays already
specify a length, so `alloc([16]byte, 16)` fails type checking.

## Proposed custom allocators

The parser reserves the named argument `allocator:` for a future allocator
API. Both `run check` and `run build` reject the argument today. If you see
`unsupported allocator`, remove the named argument and keep any capacity
you need. For example, change `alloc([]byte, 256, allocator: arena)` to
`alloc([]byte, 256)`. The resulting slice uses the global allocator.

The proposal would let an allocator provide its own allocation and release
operations. An arena could release a request's allocations together, a pool
could reuse storage for objects of the same size, and a tracking allocator
could record memory use.
