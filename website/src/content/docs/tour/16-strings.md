---
title: "Strings"
sidebar:
  order: 16
---

Strings in Run are UTF-8 encoded byte sequences. The string type is `string`.

```go
package main

use "fmt"

pub fun main() {
    greeting := "Hello, Run!"
    fmt.println(greeting)
}
```

## Iteration

A plain string loop yields one Unicode code point per iteration as an `int`. Add a second binding to get each code point together with its starting byte offset.

```go
text := "é水"
for ch in text {
    fmt.println(ch)
}
// 233
// 27700

for offset, ch in text {
    fmt.println(offset, ch)
}
// 0 233
// 2 27700
```

Use `.bytes` to iterate over raw bytes. String indexing and range bounds also count bytes.

```go
for b in text.bytes {
    fmt.println(b)
}
// 195
// 169
// 230
// 176
// 180

fmt.println(text[1])    // 169
fmt.println(text[2..])  // 水
```

A byte range can split a multibyte character. When a string loop encounters invalid UTF-8, it yields U+FFFD (65533) and advances one byte.
