---
title: "Standard Library Packages"
sidebar:
  order: 1
---

Import a package by its path. Use the final component as the qualifier.
For example, `use "encoding/hex"` makes `hex.encode` available.
The [function and method reference](/stdlib/api/) gives the exact SDK
declarations. This guide describes how the packages work together.

`run check` on a `package main` client checks the native call path.
`run build` produces a program and `run run` executes one. A successful
build alone says nothing about the values a program will return.

## Input, output and errors

### `fmt` — Formatting and printing

`print` writes to standard output. `println` adds spaces between arguments
and a final newline. `eprintln` uses the same layout on standard error.
Use `sprint`, `sprintln` or `sprintf` for a string result.
`fprintf` takes an `io.Writer` and reports a byte count or an error.

### `io` — Readers and writers

`readFull` fills a buffer or reports a short input. `copy` transfers until
the end of the input, while `copyN` takes a count. `limitReader` caps a
stream and `sectionReader` restricts reads to an interval.
`multiReader` concatenates inputs. `multiWriter` duplicates writes.
`teeReader` copies data to a writer as it is read.

Flush a buffered writer to send pending bytes to the underlying writer.
With `pipe`, the producer and consumer can run in separate tasks. Closing
the writer signals the end of the input. Closing the reader interrupts
pending writes.

### `bufio` — Token scanning

Construct a scanner with `newScanner`. Choose `scanLines`, `scanWords`,
`scanRunes` or `scanBytes` with `split`. Use `buffer` to configure the
working storage and maximum token size. Read `text()` or `bytes()` after a
successful `scan()`. After the loop, check `err()` for I/O errors, invalid
split offsets or a token that exceeded the configured maximum.

### `errors` — Error identity and wrapping

`new` creates an error from a string. `wrap` and `wrapF` add context.
`unwrap` returns an optional cause. `join` groups errors and can return
null when there are no errors to report. `is` searches for a match and
`as` writes a matching value into a typed target stored in `any`.
`JoinedError.errors()` returns a copy of the list.

### `os` — Files and process information

`open`, `create` and `openFile` return files. Close a file after the last
read, write or seek. Use `readFile` and `writeFile` for entire files. `stat` follows a symbolic link and
`lstat` inspects the link. `readDir` enumerates directory entries.

`args` includes the program name. `getenv` returns an optional string.
A missing variable is distinct from an empty one. Changes through `setenv`
and `unsetenv` affect the process environment. File descriptors used with
`readFd`, `writeFd` and `closeFd` are separate from file objects.

### `os/exec` — Child processes

Construct a command with `command`. Use `addArgsCmd` for individual
arguments, `setDirCmd` for the working directory and `setEnvCmd` for an
explicit environment. `runCmd` starts and waits. With `startCmd`, call
`waitCmd` before inspecting the completed `processStateCmd` and releasing
resources with `freeCmd`. A failed launch or nonzero exit returns an error.

On POSIX, obtain pipe descriptors before starting the child. Close the
input after writing and drain the output before waiting. The caller owns
these descriptors. `outputCmd` captures stdout and `combinedOutputCmd`
captures both streams. Process launch is available on POSIX and Windows.
The compiler rejects process calls on WASI and iOS.

### `path` — Slash-separated names

`clean` and `join` operate on lexical path components. `base`, `dir`,
`ext` and `split` extract parts of a name. `rel` checks that the roots are
compatible. `match` handles wildcards, ranges and escapes and reports
malformed patterns. Lexical normalization does not inspect symlinks.

### `io/fs` — Filesystem interfaces

`FS.open` accepts a relative, slash-separated name. `validPath` permits
`.` for the root and rejects empty names, invalid UTF-8, leading or
trailing slashes, empty elements and embedded `.` or `..` elements.
`sub` limits a view to one subtree. `readFile` reads a file through an
`FS`. For a `ReadDirFS`, `walkDir` visits entries and `glob` applies the
path matcher to successive components.

### `os/signal` — Signal delivery

Use a buffered `chan signal.Signal` with `notify(c, signals...)`. Calls for the
same channel add subscriptions. Omit the list to subscribe to all eleven
signals. Delivery is nonblocking. Signals can coalesce or be dropped when
the buffer is full. `stop(c)` detaches the channel and leaves it open.
`ignore(signals...)` removes the selected subscriptions and ignores those
signals. `reset(signals...)` restores default handling. Both select every
supported signal when called without arguments.

The variants are `.interrupt`, `.terminate`, `.hangup`, `.usr1`, `.usr2`,
`.pipe`, `.alarm`, `.child`, `.cont`, `.stop` and `.quit`.
The terminal stop variant corresponds to SIGTSTP. SIGSTOP cannot be caught.

`notifyContext(signals...)` returns a `signal.Notification` with a public
`done` channel and a `cancel()` method. Copies share the same subscription.
The first matching signal or call to `cancel()` unsubscribes it and closes
`done` once. Cancel abandoned subscriptions. For a deferred cancellation,
write `defer n.cancel()` where `n` is the returned notification.
On targets without POSIX signal support, including WASI and Windows, only
explicit cancellation closes the channel.

### `embed` — Compile-time files

```run
package main

use "embed"
use "fmt"
use "io/fs"

#embed "assets/logo.png"
var logo embed.File

#embed "assets" "templates/*.html"
var content embed.Dir

pub fun main() {
    fmt.println(logo.name(), logo.size(), logo.isEmpty())
    for file in content.readDir() {
        fmt.println(file.name(), file.size())
    }
    switch fs.readFile(content.fsys(), "assets/logo.png") {
        .ok(data) :: { fmt.println(len(data)) },
        .err(e) :: { panic(e) },
    }
}
```

Each pattern is relative to its source file. Select exactly one regular file
for a `string`, `[]byte` or `embed.File`. An `embed.Dir` stores all matched
files in bytewise path order. Directory recursion skips dot and underscore
names unless the pattern begins with `all:`. A direct wildcard match such
as `assets/*` includes them at that level. Every pattern must contribute
files. Duplicate paths, symlinks and special files cause a build error.
The compiler limits file data to 256 MiB in total.

`File.bytes()` and `File.string()` preserve every byte, including NULs.
The views are read-only. Copy the data to change it. `Dir.open`,
`readFile` and `readFileString` report `EmbedError.notFound` for missing
paths. `lookup` returns null. `glob` follows `path.match` and reports
`EmbedError.invalidPattern` even on an empty directory.

`Dir.readDir()` lists files recursively. Use `Dir.fsys()` for the
`io/fs.ReadDirFS` interface, including immediate directory listings,
independent read cursors, zero modification times and `fs.walkDir`.
File names in the archive are complete relative paths. Filesystem
entries and metadata return the base name.

## Numbers and collections

### `math` — Floating-point operations

Use `signbit` and `copysign` to inspect and preserve the sign of zero.
`isNan` and `isInf` classify exceptional values. The package also provides
rounding, powers, logarithms, trigonometry and remainders. `absInt`,
`minInt`, `maxInt` and `clampInt` operate on integers.

### `math/bits` — Integer bits

The unsuffixed operations use a 64-bit word. Use `leadingZeros32`,
`trailingZeros32` and `onesCount32` for 32-bit counts. `add` and `sub`
expose carry and borrow. `mul` returns both halves of the unsigned
product. `mulHigh` returns just the high half.

### `math/rand` — Reproducible sequences

`new(seed)` constructs a generator. `seed` restarts its sequence.
`float64` and `f64` produce values in `[0, 1)`. `intN` takes an exclusive
upper bound. `shuffle` changes the input order and `choice` returns null
on an empty input. See `crypto/rand` for operating system randomness.

### `cmp` — Ordering

`compare` returns an `Ordering` of `less`, `equal` or `greater`.
An `Ordered` value can supply its own comparison. Use the typed integer
and floating-point helpers for scalar bounds. A clamp with reversed
bounds panics.

### `iter` — Iterators

`fromSlice` and `range` create inputs for `map`, `filter`, `flatMap`,
`take` and `skip`. Combine inputs with `zip` or `chain`. `collect`,
`count`, `reduce` and `forEach` consume the sequence. `anyMatch` and
`allMatch` can stop as soon as the result is known.

### `slices` — Slice operations

`index` and `lastIndex` report optional positions. `reverse` and `sortFunc`
modify the input. Retain the returned slice from `grow`, `compact`,
`insert` and `delete`. `clone` copies the sequence. `binarySearchFunc`
requires the same ordering used to sort the slice.

### `maps` — Map operations

Use `has` to distinguish a missing key from a stored zero value. `keys`
and `values` enumerate a map. `clone` creates another map. `copy` writes
into the supplied destination and `deleteFunc` removes matching entries.
`equalFunc` accepts a value comparison callback.

### `sort` — Sorting and searching

Use `ints`, `floats` and `stringsSort` for the corresponding slice types.
`stable` preserves the order of equal elements. `search` expects a
predicate that changes from false to true at most once. The typed
search functions operate on sorted inputs.

### `strconv` — String conversions

`parseInt` and `parseUint` take a string and a base. Check the error for
malformed input and overflow. `atoi` and `itoa` use decimal notation.
`formatFloat` selects the notation and precision. The `append` helpers
return the updated byte slice. `quote` and `unquote` handle escaped text.

## Applications and concurrency

### `time` — Clocks and timers

`now` returns a wall-clock time. `monotonicNanos` is suitable for elapsed
time within a process. `unix` and `date` construct times. Use `unixSeconds`,
`unixMilli` or `unixNano` for the corresponding epoch unit.
`format` and `parse` use a reference layout, for example `2006-01-02`.
`newTimer` schedules a single event and `newTicker` produces recurring
events. Stop timers and tickers when their events are no longer needed.

### `context` — Cancellation and deadlines

Start with `empty()` or `TODO()`. `withCancel`, `withTimeout` and
`withDeadline` return a result containing `ctx` and a `cancel()` method.
Defer the cancellation when the child is no longer needed. A child
inherits an earlier deadline from its parent. Observe `done()` for a
notification and `err()` for its cause. `withValue` can shadow a parent
value without changing the parent.

### `sync` — Shared state

Use `Mutex` for exclusive access and `RwMutex` to separate readers and
writers. Pair each successful lock, including `tryLock`, with the
corresponding unlock. For a `WaitGroup`, add the work before starting
the tasks and call `done` once for each unit of work. `Once.do` handles
one-time initialization. The package also provides atomic operations
for integers and booleans.

### `flag` — Command-line flags

Declare flags on a set created with `new` or `newWithDescription`.
There are separate forms for required values. Use `isSet` to distinguish
an explicit value, including false, from a default. `parse` separates
the options, selected command and remaining arguments. `helpText` returns
text, while `usage` writes the usage message.

### `cli` — Command trees

Use `new` and `addCommand` to build a tree. Define command-specific
options with `flags` and options for descendants with `persistentFlags`.
A local flag shadows the inherited name. Configure aliases, argument
validation and pre-run, run and post-run hooks on the command.
`executeWith` takes an explicit argument list. `usageText` and `helpText`
return strings for applications that control their own output.

### `log` — Structured logging

Choose `newTextHandler` or `newJsonHandler` and pass the handler to `new`.
Use `with` for a logger carrying additional attributes. `setLevel`
selects the severity threshold. The package-level `debug`, `info`,
`warn` and `error` calls use the logger selected by `setDefault`.

### `metrics` — Counters, gauges and distributions

`newSet` creates a registry. Choose a counter or a floating-point counter
for accumulated values and a gauge for values that can move in either
direction. Histograms and summaries accept observations and report counts
and sums. A summary also reports quantiles. `writePrometheus` writes the
registry in text exposition format. Use a separate set to isolate the
metrics of a component.

### `testing` — Test Framework

[`run test`](/tour/35-testing/) executes named blocks and `test_*` functions
in a native binary per package. The [testing proposal](/stdlib/testing-rfc/)
also describes features under consideration.

**Syntax**
```
test "name" (t) { body }                              — unit test block
for test "name" in ["case" :: {}, ...] (t) { body }   — table-driven test
for test "name" in [...] as { fields } (t) { body }   — table-driven with destructuring
test "name" fuzz(params) (t) { body }                  — fuzz test
test "name" fuzz(params) seed [...] (t) { body }       — fuzz test with seed corpus
bench "name" (b) { body }                              — benchmark block
for bench "name" in ["case" :: {}, ...] (b) { body }  — table-driven benchmark
test beforeAll { }                                 — file-level setup
test afterAll { }                                  — file-level teardown
test beforeEach { }                                — per-test setup
test afterEach { }                                 — per-test teardown
```

**Types and functions**
```
Operator          struct       — comparison operator for t.expect

T                 struct       — test context (explicit `t` parameter)
  expect(got, operator)        — single assertion method
  log(msg)                     — log message (shown on failure or -v)
  logf(format, args)           — formatted log
  fail()                       — mark failed, continue
  failNow()                    — mark failed, stop
  error(msg)                   — log + fail
  errorf(format, args)         — formatted log + fail
  fatal(msg)                   — log + fail + stop
  fatalf(format, args)         — formatted log + fail + stop
  skip(reason)                 — skip this test
  run(name, fun(t &T) { })            — launch a subtest
  parallel()                   — mark safe for parallel execution
  name() string                — current test name
  deadline() int               — timeout deadline
  tempDir() string             — auto-cleaned temp directory

  // Operator methods (return Operator for use with t.expect)
  eq(want)                     — deep equality
  ne(want)                     — not equal
  gt(bound), gte(bound)        — greater than / greater or equal
  lt(bound), lte(bound)        — less than / less or equal
  between(lo, hi)              — range [lo, hi]
  isTrue(), isFalse()          — boolean checks
  isNil(), notNil()            — null checks
  isErr(), isOk()              — error union checks
  hasPrefix(s), hasSuffix(s)   — string prefix/suffix
  contains(v)                  — substring or element containment
  matches(pattern)             — regex match
  hasLen(n), hasCap(n)         — length/capacity
  isEmpty(), notEmpty()        — emptiness
  containsAll(items...)        — all items present
  containsAny(items...)        — at least one present
  all(ops...), any(ops...)     — AND / OR composition
  none(ops...), not(op)        — NOR / negation
  approx(want, tol)            — approximate equality
  typeOf(name)                 — type check

B                 struct       — benchmark context (explicit `b` parameter)
  n int                        — iteration count (set by framework)
  resetTimer()                 — exclude setup from timing
  startTimer()                 — resume timing
  stopTimer()                  — pause timing
  reportMetric(name, val, unit) — custom metric
  bytesPerOp(n)                — for throughput calculation
  run(name, fun(b &B) { })            — sub-benchmark

F                 struct       — fuzz context
  add(args)                    — add seed corpus entry

TestResult        struct       — test run summary
  passed int
  failed int
  skipped int
  fuzzed int
  benched int
  total() int
  ok() bool
```

See the [testing guide](/tour/35-testing/) for the lifecycle and timeout rules.

## Network protocols

### `net` — Addresses, sockets and DNS

Use `parseIp` and `parseCidr` for addresses and networks. `joinHostPort`
and `splitHostPort` handle brackets around IPv6 addresses. `resolveTcpAddr`
and `resolveUdpAddr` return typed endpoints. For streams, `listen` returns
a listener and `dial` returns a connection. For datagrams, use `listenUdp`
or `dialUdp`. The package also provides Unix socket entry points on
supported systems. Close listeners and their connections separately.

`Resolver` supports address, reverse, canonical name, port, mail, text,
nameserver and service lookups. The zero value uses system address lookup.
On POSIX, set `preferGo` to use the Run DNS client for host names. Its
optional `configPath` and `hostsPath` fields select resolv.conf and hosts
files per resolver. Supplying either path selects the Run client. An
unreadable explicit file or a custom configuration without a valid server
returns an error when needed. Empty paths keep the system defaults.
Package-level lookups use `net.defaultResolver`. Set it before starting
concurrent lookups. Use `dialTimeout` to bound a connection attempt and
the connection's read and write deadlines to bound subsequent I/O.

### `url` — URLs and queries

`parse` returns a URL with methods for its hostname, request URI and
absolute status. `resolveReference` resolves a reference against a base.
`pathEscape` and `queryEscape` follow different rules for spaces and plus
signs. `parseQuery` retains repeated values. Use `set` to replace values
or `add` to append before calling `encode`.

### `mime` — Media types and extensions

Map an extension to its media type with `typeByExtension`. The reverse
lookup can return one extension or all known extensions. `addExtensionType`
registers a mapping for the process. Use `parseMediaType` and
`formatMediaType` for parameters that require quoting or escaping.

### `net/http` — HTTP client and server

Use `http.newClient()` for redirects, cookies and an overall timeout.
The package functions `get`, `head`, `post` and `postForm` share
`defaultClient`. Inspect the status even after a successful request.
Read the response through EOF for trailers and close every response.

```run
package example

use "io"
use "net/http"
use "time"

pub fun download(address string) ![]byte {
    var client = http.newClient()
    defer client.closeIdleConnections()
    client.timeout = time.Duration(10 * time.second)
    var response = try client.get(address)
    defer response.close()
    if response.status != http.Status.ok { return http.HttpError.protocolError }
    switch response.body {
        .some(body) :: { return try io.readAll(body) },
        .null :: { return []byte{} },
    }
}
```

A `Transport` performs a single round trip. Set its connection limits,
dial, handshake, idle and response header timeouts before the first call.
A client timeout includes redirects and reads of the final body.
`newRequestWithContext` accepts a shorter deadline or cancellation.
Copies of a request share the body cursor. `clone` copies header and
form values. A 307 or 308 redirect needs a replayable body. Cross-origin
redirects drop credentials. Use `checkRedirect` to restrict destinations.
The default redirect limit is ten. HTTPS negotiates HTTP/2 or HTTP/1.1
via ALPN. Cleartext defaults to HTTP/1.1. Set `forceAttemptHttp2` to
require HTTP/2 over TLS or to use HTTP/2 prior knowledge over cleartext.

#### Serving requests

```run
package example

use "net/http"
use "time"

fun greet(w &http.ResponseWriter, r @http.Request) {
    w.writeString("Hello, " + http.urlParam(r, "name"))
}

pub fun serve() !void {
    var router = http.newRouter()
    router.use(http.logMiddleware(), http.recoverMiddleware())
    router.handleFunc("/hello/{name}", greet)
    var server = http.newServer("127.0.0.1:8080", router)
    server.readTimeout = time.Duration(5 * time.second)
    server.writeTimeout = time.Duration(10 * time.second)
    try server.listenAndServe()
}
```

Configure the router before serving. The most specific matching path
wins, with literal segments ahead of `{name}` and a trailing
`{name...}`. `handleFunc` accepts all methods. Use `get`, `post` or
`method` to constrain a route. Duplicate and conflicting registrations
panic. `use` on the root applies to existing routes too. `group` and
`with` scope new layers to the registrations made through the derived
router. Keep captured state alive throughout serving.

`writeHeader` snapshots headers. The first write defaults to 200.
`flush` starts streaming. HEAD counts bytes without sending a body.
`redirect` resolves relative references and defaults to 302 for a
non-redirect status. Use `maxBytesReader(w, body, n)` to limit incoming
bodies. A negative limit means zero. Reading one byte beyond the limit
returns `HttpError.bodyTooLarge`. On HTTP/1 the server closes the connection
after its response. Other HTTP/2 streams remain independent. Closing the
reader closes the underlying body once.
The default request header limit is 1 MiB. `fileServer` serves a trusted,
stable directory tree and rejects parent path components and symlinks.
Use `serveFile` with a path selected by the application.

`serve` accepts an existing listener. `listenAndServeTls` loads a PEM
chain and its private key before listening. `shutdown(ctx)` closes idle
connections and waits for active requests and registered shutdown hooks.
`close` interrupts connections immediately. A stopped server cannot restart.

#### Middleware behavior

- `recoverMiddleware` catches explicit panics from the handler, runs
  deferred calls, and replaces uncommitted output with a 500 response.
  A committed response terminates the connection. Panics in unrelated
  tasks and fatal runtime checks remain outside the recovery scope.
- `timeoutMiddleware(d)` buffers up to 32 MiB, cancels the request
  context on expiry and sends a 503. It rejects late writes. The worker
  stays alive until the handler returns, so observe cancellation in long
  operations. Nonpositive durations disable the layer.
- `corsMiddleware` returns 204 for preflights, omitting permission
  headers on denial. With credentials enabled a wildcard echoes the
  allowed origin. Ordinary requests always reach the next handler.
- `metricsMiddleware` records the method, registered route pattern and
  status in the request counter, plus duration, active requests and size.
  Set `MetricsOptions.set` to a live registry. A null registry disables
  collection. `logMiddleware` logs the method, path, status, response
  size, elapsed milliseconds and peer address.

### `net/http2` — HTTP/2 over TLS and cleartext

Call `http2.configureServer(&server)` once before serving connections.
The same handlers receive HTTP/1.1 and HTTP/2 requests. Check `r.proto`
for `"HTTP/2.0"`. The TLS listener offers `h2` and `http/1.1` via ALPN.
A cleartext listener accepts the HTTP/2 preface directly. There is no
HTTP/1.1 upgrade or server push.

```run
package example

use "net/http"
use "net/http2"

pub fun serve(handler http.Handler) !void {
    var server = http.newServer("127.0.0.1:8443", handler)
    try http2.configureServer(&server)
    try server.listenAndServeTls("server.chain", "server.key")
}

pub fun status(address string) !int {
    var transport = http2.newTransport()
    defer transport.closeIdleConnections()
    let req = try http.newRequest(http.Method.get, address, null)
    var response = try transport.roundTrip(@req)
    defer response.close()
    return response.status.code()
}
```

`http2.Transport` requires TLS with ALPN `h2` unless you explicitly set
`allowHttp` for an `http://` URL. A transport shares a connection per
origin. Configure `tlsConfig`, `dialTimeout` in nanoseconds and
`maxHeaderListSize` before first use. Defaults are system trust, 30 seconds
and 10 MiB. `newClientConn("host:port")` opens a separate TLS connection
for health checks. An explicit `http://host:port` uses prior knowledge
when enabled. `ping()` waits up to 15 seconds for a matching acknowledgement.
`close()` is idempotent.

`configureServerWith` accepts an `http2.Server` value. Defaults are 250
concurrent streams and a 1 MiB inbound frame limit. Valid explicit frame
limits are 16,384 through 16,777,215 bytes. `idleTimeout` is in nanoseconds.
The server uses `http.Server.maxHeaderBytes` or 16 KiB for each decoded
header list. Each stream starts with 65,535 bytes of receive credit.
Reading the response releases stream credit. Read to EOF to obtain
trailers and close each response, including after an early return.
Cancellation resets the stream. A refused, repeatable, safe request may
be retried once. Graceful shutdown sends GOAWAY and drains active streams.

Set `http.Server.readTimeout` to bound the wait for a request body on each
stream. A timeout cancels only that stream. Before sending a buffered
success response, the server drains small pending bodies to check the
declared length. A short or overlong body triggers a stream protocol
error. Use `flush()` for a streaming response that must start before the
upload finishes. Error responses can also be sent early.

### `net/grpc` — gRPC client and server

The transport exchanges byte slices over HTTP/2. Encode and decode the
message payloads separately, for example with `encoding/proto`.

```run
package example

use "context"
use "net/grpc"

pub fun echo(ctx context.Context, request []byte) ![]byte {
    var conn = try grpc.dial("api.example.test:443")
    defer conn.close()
    return try conn.invoke(ctx, "/example.Echo/Send", request)
}
```

`dial` validates `host:port` or `dns:///host:port`. The first RPC opens the
connection. Concurrent calls share it. TLS with certificate verification
and ALPN `h2` is the default. Use `withTlsConfig(cfg)` to supply a configuration
or `withInsecure()` for cleartext HTTP/2 prior knowledge. Options apply in
order. The last transport choice wins and `withTimeout(d)` sets the connection
timeout independently. Set per-call deadlines with `context.withTimeout`.
After a failed connection attempt the next call waits for exponential
backoff with jitter. The library never replays a request automatically.

Use `newStream(ctx, method)` for streaming calls. Send each message with
`send`, finish the request with `closeSend` and read with `recv` until
`GrpcError.endOfStream` or another error. A zero-length message is valid.
Consume the final status before reading `trailer()`. Use `header()` to wait
for initial metadata. Close the connection when done.

Create metadata with `newMetadata()`. Use `set` to replace values and
`add` to append. `get` returns the first value or an empty string.
`values` and `keys` return snapshots. Use lowercase keys. The transport
reserves `grpc-*` and protocol fields. Ordinary values must be printable
ASCII without surrounding spaces. Values for `-bin` keys are raw bytes
in a Run string. The transport handles base64. Attach a snapshot with
`withMetadata(ctx, md)` and read incoming request metadata with
`incomingMetadata(ctx)`.

On a `newServer()`, register a `ServiceDesc` with a service name and slices
of `MethodDesc` and `StreamDesc` before calling `serve(listener)`. The
server copies the descriptors. Missing handlers, invalid or duplicate names,
late registration and streams without a direction panic. Set `tlsConfig`
before serving to enable TLS. An unset server configuration accepts
cleartext HTTP/2. `stop()` aborts active calls. `gracefulStop()` stops
accepting new calls and waits for the handlers to return.

A handler can return `errorf(code, format, args...)` as an error.
`Status` implements `errors.Error`. Use `fromError(e)` on the error string
from a failed call, then read `code` and `text`. `code.number()` and
`codeFromNumber(n)` map the 17 wire codes. Unknown codes map to
`Code.unknown`. An explicit handler panic becomes an internal error.
Fatal runtime traps still terminate the process.

Both endpoints accept messages up to 4 MiB and support identity encoding.
The request header list limit is 16 KiB, including 32 bytes per field.
Deadline expiry interrupts waits for data and flow-control credit.
Handlers doing other work should also observe `ctx.done()`.

## Text and data formats

### `strings` — String manipulation

`contains`, `indexOf`, `lastIndexOf`, `hasPrefix` and `hasSuffix` use
byte offsets. Missing indices return null. `startsWith` and `endsWith`
are aliases. `count` counts non-overlapping matches. With an empty search
string, `count`, `replace` and `replaceN` use UTF-8 rune boundaries,
including the beginning and end. A negative replacement limit means all.

`split` and `splitN` split on a literal separator, or into individual
runes for an empty separator. `splitN` returns at most n fields, zero for
n = 0, and all fields for negative n. `join` inserts a separator between
fields. `fields`, `trim`, `trimLeft` and `trimRight` use Unicode whitespace.
`trimChars` takes a set of runes. `trimPrefix` and `trimSuffix` remove at
most one occurrence. `repeat` returns an empty string for nonpositive counts.

`toUpper` and `toLower` map ASCII letters. `toTitle` capitalizes
ASCII words separated by whitespace. `equalFold` uses simple Unicode
case equivalence without multi-character expansions. Protocol token
comparisons in HTTP and DNS remain ASCII-only.

Append to a `Builder` with `writeString` and `writeByte`. `len()` counts
bytes. `string()` returns the text and clears the builder. `reset()`
discards it.

### `bytes` — Byte slice utilities

`Buffer` implements `io.Reader` and `io.Writer`. The zero value is ready
to use. `write`, `writeString` and `writeByte` append to the buffer.
`read` consumes up to the requested number of bytes and returns zero at
EOF. `len()` counts unread bytes and `cap()` reports backing storage.
`bytes()` returns a view valid until the next modification. `string()`
returns the unread contents without draining the buffer. `reset()`
clears the storage.

Use `bytes.countByte(data, 10)` to count line feeds in a byte slice.
It also accepts read-only views. Adjacent matches each count once.

`contains`, `index`, `equal`, `hasPrefix`, `hasSuffix`, `split`, `join`,
`trim`, `repeat`, `toLower` and `toUpper` work on byte slices. An empty
separator splits into bytes. Case conversion maps only ASCII letters.

### `regex` — Regular expressions

`compile(pattern)` returns a `Regex` or a `RegexError`.
`mustCompile(pattern)` panics with the quoted pattern and error.
`matchString(pattern, input)` combines compilation and matching.

The engine matches bytes. It handles anchors, alternatives, greedy
`*`, `+` and `?`, byte classes, ranges, escaped metacharacters,
`\d`, `\w`, `\s` and their uppercase complements. A dot excludes the
newline byte. Groups can capture, omit a capture with `(?:...)`, or
have a name with `(?P<name>...)`. Nest up to 64 groups.

`isMatch`, `find`, `findAll` and `findN` use leftmost matching.
`Match.string()` returns the entire match. `group(0)` also selects it.
`group(i)` and `groupByName(@re, name)` return null for missing captures.
`replace` and `replaceAll` replace every match. `replaceN` limits the
number of replacements. Use `$0` through `$9` in replacements.
`split` and `splitN` discard separators and their captures. A negative
limit is unlimited.

### `text/template` — Text templates

`parse(text)` returns `!Template`. Use `try` or a switch for recoverable
errors. For a fixed template, `template.must(template.parse(text))` returns
the parsed template or panics with the parse error. `must` also accepts a
ready template. Its function type is `fun(!Template) Template`.
`new(name)` creates an empty named template. `parseFiles(filenames...)` uses the first
base name as the root and shares named definitions across the files.
`getName()` returns the selected root name.

```run
package main

use "fmt"
use "text/template"

pub fun main() {
    var t = template.must(template.parse("{{range .}}{{.}} {{else}}empty{{end}}"))
    switch t.executeString([]any{"one", "two"}) {
        .ok(text) :: { fmt.println(text) },
        .err(e) :: { panic(e) },
    }
}
```

`execute(writer, data)` writes the same text to an `io.Writer`, retries partial
writes and reports stalled or failed writes as `TemplateError.exec_error`.
Earlier output may have reached the writer. Data can contain `map[string]any`,
`[]any`, strings, integers, f64 values, booleans and null. Map iterations
sort string keys. An absent key prints `<no value>`. Field access on a null
value fails. Templates produce plain text without automatic HTML escaping.

Use `if`, `with`, `range`, `else`, `break`, `continue` and `end` for control
flow. `define`, `block` and `template` share a namespace with templates
associated using `addTemplate(name, sub)`. Each invocation receives a new
`$` root. A pipeline passes its result as the last argument. `addFuncs`
accepts a map of `fun(args ...any) any` callbacks. Both registration methods
update the receiver and return the modified template. In addition to
comparison, indexing, logical, formatting and escape functions, `upper`
and `lower` are available by default.

Parsing rejects nesting beyond 100 and undefined variables. Execution
limits nested template calls to 1,000 and reports unknown functions,
incorrect argument counts and invalid operands. Only execute trusted
templates, especially when exposing callbacks.

### `unicode` — Character properties

Query the category or case of a rune with helpers such as `isLetter`,
`isDigit`, `isNumber` and `isSpace`. `toUpper`, `toLower` and `toTitle`
each map one rune to one rune.

### `unicode/utf8` — UTF-8

Use `valid` or `validString` to check a complete input and `fullRune` to
test whether a buffer contains enough bytes to decode its first rune.
`decode` and `decodeString` report the rune and width. `runeLen` gives
the encoded length of one rune. `runeCount` counts runes in a byte slice.

### `html` — HTML entities

`escapeString` replaces HTML metacharacters with character references.
`unescapeString` decodes named and numeric references. Template rendering
and entity conversion are separate operations.

### `encoding/base64` — Base64

Choose `stdEncoding` or `urlEncoding` for padded data. The corresponding
unpadded variants are `rawStdEncoding` and `rawUrlEncoding`. The encoding
value exposes length calculations and operations on strings and byte
slices. The byte operations accept read-only inputs and return independent
storage. Decoding ignores carriage returns and line feeds. Check decoding
errors before using the output.

### `encoding/hex` — Hexadecimal

`encode` emits hexadecimal text and `decode` returns the corresponding
bytes. Byte-oriented variants and encoded and decoded length helpers are
also available. `dump` formats bytes for inspection.

### `encoding/csv` — Delimited records

Use `newReader` with `read` for one record at a time or `readAll` for the
remaining records. Configure comments and delimiters before reading.
`newWriter` quotes fields as needed, including fields containing newlines.
Check `flush` to detect failures while sending buffered output.

### `encoding/json` — JSON

Inspect the type of a parsed value before extracting its payload.
`get` and `getIndex` distinguish a missing member or index from a JSON
null. `parseStrict` rejects duplicate decoded names, invalid UTF-8 and
unpaired surrogate escapes. For streams, use `newEncoder` and `newDecoder`.
`setIndent` controls the layout of encoded output.

Use `json.parseFields(data, []string{"id", "name"})` for an object or an
array of objects. It keeps the selected values, including their entire
subtrees, and validates the rest without building a tree for it. Keys are
matched after decoding escapes. The last duplicate wins, absent fields stay
absent and an empty selection returns empty objects. Other input shapes
return `JsonError.typeMismatch` after syntax validation.

`try decoder.decodeFields([]string{"id"})` consumes one complete value.
It shares unread input and the first error with `decode`. Either method
can read the next value. A call to `more()` reads at most one chunk,
which may consist entirely of whitespace.

### `encoding/proto` — Protocol Buffers

Implement `Message` with `proto_marshal`, `proto_unmarshal` and `proto_size`
for use with `marshal`, `unmarshal` and `size`. A `Buffer` reads or writes
varints, fixed-width words, length-delimited bytes, strings and tags.
Use `remaining` or `isFinished` to check the cursor. `skipField` advances
past an unknown field or reports invalid or truncated wire data.

### `encoding/toml` — TOML Parsing and Serialization

Use `toml.parse(text)` or `toml.parseFile(path)` to read a UTF-8 document.
Both return `!toml.Value`. The root is a table. Each variant carries its data,
including the original date or time text in `.datetime(string)`.
Integers must fit in a signed 64-bit word. A numeric literal that overflows
`f64` is an error. Spell infinity explicitly as `inf` or `-inf`.
The nesting limit is 256.

| Method | Result |
| --- | --- |
| `get(key)`, `getTable(key)` | `Value?` |
| `getString(key)` | `string?` |
| `getBool(key)` | `bool?` |
| `getInt(key)` | `int?` |
| `getFloat(key)` | `f64?` |
| `getArray(key)` | `([]Value)?` |

Each lookup selects one key. A missing key or a mismatched type returns
`null`. Code written against the former placeholder declarations must
handle the optional result. A present `0`, `false` or empty string is
distinct from a missing value.

`toml.marshal(value)` returns a deterministic `!string` for a table.
`toml.unmarshal(data, &target)` writes a TOML tree when the target holds
a `Value`. An empty `any` or `map[string]any` receives a dynamic map,
with dates and times represented as strings. Unsupported destinations
return `TomlError.type_mismatch` and keep their original value.
`newDecoder(reader)` consumes one document. A second `decode` returns
`TomlError.unexpected_eof`. `newEncoder(writer)` retries short writes.

### `encoding/yaml` — YAML parsing and serialization

Use `parse(data []byte)` or `parseString(s string)` for one UTF-8
document. Empty input yields `Value.null`. The parser uses YAML 1.2 core
scalar resolution, so plain `yes` is a string and `1e4` is a float.
Quote a scalar to preserve its spelling as a string.

```run
package example

use "encoding/yaml"

pub fun load(data []byte) !int {
    let doc = try yaml.parse(data)
    switch doc.get("count") {
        .some(v) :: {
            switch v.asInt() {
                .some(n) :: { return n },
                .null :: {},
            }
        },
        .null :: {},
    }
    return yaml.YamlError.type_mismatch
}
```

`Value` holds null, bool, int, float, string, sequence or mapping data.
Use `isNull`, `isBool`, `isInt`, `isFloat`, `isString`, `isSequence`
and `isMapping` to inspect the kind. The corresponding `asBool`,
`asInt`, `asFloat`, `asString`, `asSequence` and `asMapping` return
an optional payload of the exact kind. A missing key or invalid sequence
index yields an absent value from `get` or `index`.

Scalar mapping keys become strings. A duplicate after conversion is an
error. Complex keys and custom tags are unsupported. Core tags and
`!!binary` are accepted. Aliases expand into independent values. The
limits are 1,000 levels and a budget of 1,000,000 parsed and expanded
nodes per document. Cycles return `.circular_reference`. An unknown
alias returns `.invalid_anchor`. The key `<<` has no special meaning.

`marshal` returns bytes and `marshalString` returns text. Mapping keys
are sorted. Both accept a `Value`, scalars and supported slices and
string-keyed maps. `unmarshal(data, &target)` writes a typed tree into
an `any` holding a `Value`, or a dynamic tree into an empty `any`.
Convert user-defined records explicitly. Errors leave the destination
unchanged.

For a stream use `newDecoder(reader)`, `more()` and `decode(&target)`.
Lookahead buffers one document. Call `decode` to distinguish a reader
error from clean exhaustion (`.unexpected_eof`). `newEncoder(writer)`
separates successive `encode` calls with `---`. Closing a nonempty stream
writes `...`. Subsequent writes fail with `.unexpected_eof`.

### `encoding/xml` — XML parsing and serialization

Use `newDecoder(data)` for UTF-8 XML. Its `token()` method returns a
`Token?` or an error. Empty tags yield both `startElement` and
`endElement`. Other variants are `charData`, `comment`, `procInst` and
`directive`. Call `skip()` after a start token to consume the subtree.
`Name.space` holds the namespace URI. Declarations remain in `attr`.
The decoder accepts predefined XML entities and character references,
normalizes line endings and treats directives as opaque text. It does
not retrieve external resources or expand custom DTD entities. Limits
are 10,000 nested elements and 10,000 attributes per element.

`unmarshal(data, &value)` expects one document. `decode(&value)` reads
one element at a time. Both leave the destination unchanged on failure.
The dynamic value is a single-key `map[string]any`. A leaf without
attributes is a string. Other elements use maps with `@name` attributes,
`#text` and child names. Repeated names hold `[]any` in document order.
Expanded names use `{uri}local`. Namespace bindings use `@xmlns` and
`@xmlns:prefix`. Whitespace-only runs between children are discarded.

`marshal(value)` and `marshalIndent(value, prefix, indent)` include the
UTF-8 declaration. Scalar contents may be strings, integers, floats or
booleans. Null produces an empty element. Struct reflection and tag
mapping are unsupported. Dynamic output writes attributes, text and then
children by sorted name. For mixed content in a specific order, use
`newEncoder(writer)`, `setIndent(prefix, indent)` and `encodeToken(token)`.
`encode(value)` emits a tree without a declaration. Output is synchronous.
`flush()` reports write errors. Callers must close all open elements.

## Archives, compression and checksums

### `archive/tar` — TAR streams

`Reader.next` advances to the next header. Read entry bytes before moving
on. `Writer.writeHeader` starts a new entry. Match the payload to the
declared size and check `close` for errors while finishing the archive.

### `archive/zip` — ZIP files

`openReader` reads an archive by name. `newReader` accepts an existing
input. List entries with `files` and open an entry before reading it.
On output, `create` or `createHeader` starts an entry. Finish writing that
entry before creating the next. Close the archive writer to complete its
directory.

### `compress/flate` — DEFLATE

Use `newReader` and `newWriter` for raw streams. Choose
`newWriterLevel` to specify the compression level. The dictionary
constructors take a preset dictionary on both sides. `flush` makes pending
output available and `close` finishes the stream.

### `compress/gzip` — Gzip streams

Set the writer header before the first write. Check `close` for errors
while writing the trailer. `reset` starts a new stream with another
destination. On input, `header` exposes record metadata and `multiReader`
controls the processing of concatenated streams.

### `compress/zlib` — Zlib streams

`newReaderDict` and `newWriterLevelDict` support preset dictionaries.
The reader validates the wrapper and checksum. `flush` sends pending
output while allowing more writes. `close` finishes the stream.

### `compress/zstd` — Zstandard compression

`compress(data)` uses level 3. `compressLevel(data, level)` accepts 1
through 19. One-shot frames include the content size and an XXH64
checksum. `decompress(data)` concatenates decoded frames and ignores
skippable frames. Empty input decodes to an empty slice.

For streaming input, call `newReader(source)` or
`newReaderDict(source, dictionary)`. The first frame header is validated
at construction. `read(buf)` returns zero at a frame boundary only when
the input ends, or when the supplied buffer is empty. Window sizes above
128 MiB are rejected. One-shot decompression retains the entire result.
Use streaming reads with an application-specific output limit for large
or untrusted inputs.

Construct a writer with `newWriter(sink)`, `newWriterLevel(sink, level)`
or `newWriterDict(sink, level, dictionary)`. Readers and writers accept
raw content and formatted dictionaries. `write(data)` buffers up to
128 KiB per block. `flush()` emits pending bytes and leaves the frame
open. `close()` finishes the frame and checksum. `reset(sink)` starts a
fresh frame with the same level and dictionary. Closing either wrapper
leaves the underlying stream open.

`ZstdError` distinguishes `unexpectedEof`, `corruptInput`,
`windowTooLarge` and `dictionaryMismatch`. The wrappers propagate I/O
failures. A repeated close or a read or write after close reports
`corruptInput`.

### `hash` — Non-cryptographic hashes

The FNV-1 and FNV-1a constructors select a width of 32, 64 or 128 bits.
Use `sum32` and `sum64` for the smaller widths.
`Fnv128.sum(prefix)` appends a 16-byte big-endian value to its input.
`xxhash64` provides an incremental 64-bit digest.

### `hash/fnv` — FNV constructors

`new32`, `new64` and `new128` select FNV-1. The names ending in `a`
select FNV-1a. Both 128-bit constructors return `hash.Fnv128`.
A reset retains the selected variant.

### `hash/crc32` — CRC-32

Build a lookup table with `makeTable`. Pass it to `new` for incremental
writes or to `checksum` for a single buffer. `update` extends a previous
checksum. `checksumIeee` selects the IEEE polynomial.

## Cryptography and credentials

The descriptions below identify the algorithms and formats used by the
library. Consult the repository's [security policy](https://github.com/marsolab/runlang/blob/main/SECURITY.md)
for its assurance limits. Vector tests check outputs for particular inputs.
They do not measure timing leakage or constitute a security assessment.

### `crypto` — Common operations

`hash` returns 32 bytes of BLAKE3 output. `deriveKey` derives 32 bytes
using HKDF with BLAKE3. `encrypt` uses a 32-byte key and prefixes the
XChaCha20-Poly1305 ciphertext with a fresh 24-byte nonce. Pass the whole
result to `decrypt`. Both `sign` and `verify` use Ed25519 keys.
`randBytes` reads operating system randomness.

### `crypto/rand` — Operating system randomness

`read` fills a writable buffer. `bytes(n)` returns a new buffer.
`int(max)` and `intn(max)` choose a value in `[0, max)` for positive
bounds. `shuffle` calls the supplied swap function. Check all errors,
including failures to read the system entropy source.

The historical name `prime(bits)` denotes an **odd candidate** with its
top two bits set. It does not check primality. The result uses big-endian
byte order and the minimum accepted width is two bits.

### `crypto/sha256` — SHA-224 and SHA-256

`new224` and `new` return incremental digests. Use `write` for successive
chunks, `sum(prefix)` to append a digest to a prefix and `reset` before
starting a new message. `sum224` and `sum256` handle a single byte slice.

### `crypto/sha512` — SHA-512 variants

`new`, `new384`, `new512224` and `new512256` select SHA-512, SHA-384,
SHA-512/224 and SHA-512/256. Query `size` for the output width in bytes.
`sum512` and `sum384` return fixed-size arrays.

### `crypto/sha3` — Fixed and variable digest lengths

Use `new256` or `new512` for a fixed digest. With `newShake128` and
`newShake256`, write the input first. Each `read` continues the same
output stream. A write after a read fails until `reset` starts a new
message.

### `crypto/blake2b` — BLAKE2b

`new256`, `new384` and `new512` take a byte slice for the key. Pass an
empty slice for unkeyed hashing. A reset retains the selected output
size and key. The single-input helpers are `sum256` and `sum512`.

### `crypto/blake3` — BLAKE3

Choose `new`, `newKeyed` or `newDeriveKey` for the corresponding mode.
`write` accepts successive chunks. `sum` appends the digest to the
supplied prefix. `sum256` computes the unkeyed digest in one call.

### `crypto/md5` — MD5 interoperability

`new` creates a streaming digest. `sum` returns the 16-byte digest of a
single input. These entry points support existing data formats.

### `crypto/sha1` — SHA-1 interoperability

`new` creates a streaming digest. `sum` returns the 20-byte digest of a
single input. These entry points support existing data formats.

### `crypto/hmac` — Message authentication

Pass a hash constructor and a key to `new`. `write` accepts message
chunks, `sum` appends the tag to its argument and `reset` begins another
message with the same key. `equal` compares tags.

### `crypto/hkdf` — Extraction and expansion

`extract` takes the hash constructor, secret and salt. `expand` takes the
constructor, extracted key, application information and output size.
`new` exposes the combined operation as an `io.Reader`. Expansion is
limited to 255 digest blocks for a given extraction and information value.

### `crypto/pbkdf2` — PBKDF2

`key` takes the password and salt as bytes, the iteration count, the
requested output length in bytes and a hash constructor.

### `crypto/scrypt` — scrypt

`key` accepts the password and salt, the cost parameters `n`, `r` and `p`,
and the output size in bytes. Invalid parameters return an error, including
an `n` that is less than two or not a power of two.

### `crypto/argon2` — Argon2

`idKey`, `key` and `dKey` select Argon2id, Argon2i and Argon2d.
The parameter order after password and salt is the number of passes,
memory in KiB, the number of lanes and the requested byte length.
The implementation uses version 19.

### `crypto/aes` — Block operations

`newCipher` accepts keys of 16, 24 or 32 bytes. `Block.encrypt` and
`Block.decrypt` process a 16-byte block. Pass destination before source.
The block can also be supplied to `crypto/cipher`.

### `crypto/cipher` — Block modes and GCM

`newGCM` and `newGCMWithNonceSize` provide `seal` and `open` with
additional authenticated data. Query `nonceSize` and `overhead` for
buffer sizing. Use `cryptBlocks` for whole CBC blocks and
`xorKeyStream` for successive CTR, CFB or OFB chunks. Mode objects
advance their state across calls.

### `crypto/chacha20` — ChaCha20 streams

`newUnauthenticated` and `newXUnauthenticated` construct streams with
12-byte and 24-byte nonces respectively. `xorKeyStream` continues at the
previous offset. `setCounter` selects a block position. Automatic counter
wraparound is rejected. These operations produce no authentication tag.

### `crypto/chacha20poly1305` — Authenticated encryption

`new` selects ChaCha20-Poly1305 and `newX` selects XChaCha20-Poly1305.
Use the same nonce and additional data for `open` that you used for
`seal`. A failed authentication returns an error.

### `crypto/ed25519` — Ed25519 signatures

`generateKey` returns a key pair. `newKeyFromSeed` takes a 32-byte seed.
The private key exposes `seed` and the full 64-byte representation via
`bytes`. `newPublicKey` accepts the 32-byte public encoding.
`sign` and `verify` take the original message bytes.

### `crypto/x25519` — X25519 keys

`newPrivateKey` and `newPublicKey` copy 32-byte inputs. `bytes` returns a
copy. Use `generateKey` to obtain a pair, `publicKey` to derive the public
key and `ecdh` to compute the shared value with a peer. `scalarBaseMult`
and `scalarMult` expose the corresponding operations on byte slices.

### `crypto/ecdh` — Key agreement

Select `Curve.p256`, `Curve.p384` or `Curve.x25519`. `generateKey`
returns a private key. `newPublicKey` checks a peer's encoding for the
selected curve. `ecdh` takes a reference to the peer public key.

### `crypto/ecdsa` — ECDSA signatures

Use `generateKey` or `newPrivateKey` for P-256, P-384 or P-521.
`signASN1` and `verifyASN1` take a digest and use a DER signature.
`PrivateKey.sign` takes a message and applies SHA-256, SHA-384 or
SHA-512 respectively before signing.

### `crypto/rsa` — RSA keys and signatures

Use `generateKey` for a new private key. `newPrivateKey` imports key
components. Use matching hash and label parameters for `encryptOAEP`
and `decryptOAEP`. The package exposes PKCS #1 v1.5 and PSS signature
operations on digests. `PrivateKey.sign` takes a message and uses
RSA-PSS with SHA-256 and a 32-byte salt.

### `crypto/jwt` — Compact signed tokens

`sign` and `parse` use a shared secret with HS256, HS384 or HS512.
`signWithKey` and `parseWithKey` use typed keys for EdDSA (Ed25519),
ES256 (P-256), ES384 (P-384) and RS256, RS384 or RS512 (RSA with a
modulus of at least 2048 bits). The verified parsers check the signature
and time claims.
`validate` checks expiration and the earliest permitted use. Check the
issuer and audience against application requirements. `parseUnverified`
decodes a token without authenticating it and leaves `valid` false.

### `crypto/subtle` — Byte and integer operations

Use `constantTimeCompare` for byte slices and `constantTimeByteEq` or
`constantTimeEq` for scalar comparisons. `constantTimeSelect` and
`constantTimeCopy` take a selection flag. `xorBytes` writes the XOR of the
two inputs and returns the number of bytes written.

### `crypto/jwk` — JSON Web Keys

`parseKey` and `parseKeySet` accept at most 1 MiB of strict JSON with up
to 128 nested containers. A set skips unknown key families and rejects
malformed keys in known families. `findKey(kid)` returns the first match.
Check `keyType()`, `keyId()`, `algorithm()` and the optional `keyUse()`
against the application's policy before verification. An absent use
remains unspecified. Enforce the expected algorithm independently.

`toPublicKey()` imports two-prime RSA, P-256, P-384, P-521, Ed25519 and
X25519 public components. Symmetric keys have no public part. RSA import
accepts odd moduli of 512 to 16,384 bits. Use at least 2048 bits in new
deployments. Public `bytes()` returns the modulus for RSA, the uncompressed
point for EC and the raw 32-byte key for Ed25519 and X25519.

`fromPublicKey(key, kid)` produces a public JWK. **Private JWKs retain
their secrets.** Both parsed private keys and the result of
`fromPrivateKey` include private material in `toJSON()`. Publish only
an explicit public export. Serialization preserves extensions and member
order, removing whitespace outside strings.

`fetchKeySet(address)` applies a ten-second deadline to the complete
transfer, accepts at most three redirects to HTTPS, requires a 200
response with a JSON media type and applies the same 1 MiB limit.
Only the initial URL may use HTTP on localhost, 127.0.0.1 or ::1.
Use a trusted endpoint. The caller controls caching and refresh.

### `crypto/x509` — Certificates and trust

`parseCertificate` reads one DER certificate. `parseCertificates` reads a
concatenated list. `parseCertificatePEM` selects the first certificate in a
PEM file. A certificate must pass verification before its identity is trusted.

```run
package example

use "crypto/x509"

pub fun checkPeer(leafPem []byte, rootPem []byte) !bool {
    let leaf = try x509.parseCertificatePEM(leafPem)
    let root = try x509.parseCertificatePEM(rootPem)
    var trusted = x509.newCertPool()
    trusted.addCert(root)
    let opts = x509.verifyOptions(@trusted, "api.example.test")
    return try leaf.verify(opts)
}
```

Set `opts.intermediates` to a separate pool of untrusted issuers. By default
verification checks the current time and server authentication. A nonempty
name must match a DNS or IP SAN. DNS wildcards cover one leftmost label.
An empty name skips the identity check. Public fields are informational.
Verification reparses the original signed bytes.

A null roots argument loads the system PEM bundle. Set `SSL_CERT_FILE` or
`SSL_CERT_DIR` to select an explicit local bundle or directory. Neither
missing anchors nor a failed verification yields success. Restart to pick
up changed contents at a cached path. The verifier accepts RSA signatures
with SHA-2 and PKCS#1 v1.5 or PSS, ECDSA with SHA-2 on P-256, P-384 and
P-521, and Ed25519. It requires RSA keys of at least 2048 bits. It checks
the certificate chain, name constraints and allowed purposes. It does not
check revocation, fetch missing issuers or evaluate policy OIDs.

### `crypto/tls` — TLS connections

Use `tls.defaultConfig()` to enable TLS 1.2 and TLS 1.3 with peer and
hostname checks. The client derives the name from the address unless
`serverName` overrides it. A null `rootCAs` selects the system PEM store.
Keep verification enabled. Setting `insecureSkipVerify` disables chain and
name checks and is unsafe with untrusted peers.

```run
package example

use "crypto/tls"

pub fun connect() !tls.ConnectionState {
    var config = tls.defaultConfig()
    config.nextProtos = []string{"http/1.1"}
    var conn = try tls.dialWithDialer("tcp", "example.test:443", @config, 5000)
    defer conn.close()
    return conn.connectionState()
}
```

`dial` and `dialWithDialer` complete the handshake before returning. The
last argument to `dialWithDialer` is a timeout in milliseconds. To serve,
load a leaf-first PEM chain and its unencrypted key with
`tls.loadX509KeyPair`, set `config.certificates`, then call
`tls.newListener` on a TCP listener. Each `accept` performs a server
handshake. Keys may use PKCS #8, SEC 1 or two-prime PKCS #1.
TLS requires at least 2048 bits for RSA handshake signatures.
Use `tls.client(conn, @config)` or `tls.server(conn, @config)` to
perform the handshake on an existing connection.

`read` returns zero after a clean close notification. A truncated transport
returns an error. Copies share record counters, buffered reads and close
state. Use `setReadDeadline`, `setWriteDeadline` or `setDeadline` for
application I/O. A zero `time.Time` clears the deadline.

The implementation negotiates X25519 or P-256 and AES-GCM or
ChaCha20-Poly1305. TLS 1.2 requires extended master secret and ECDHE.
`cipherSuites` selects the allowed TLS 1.2 AEAD suites. TLS 1.3 has a fixed
preference order. Static RSA exchange, compression, client certificates,
early data, session resumption and renegotiation are outside this profile.
Certificate validation has the limitations described for `crypto/x509`.

## System services

### `asm` — Processor features and ordering

`arch` identifies the target. Check the corresponding `has` query, such
as `hasAvx2` or `hasNeon`, before selecting a specialized code path.
`cacheLineSize` reports the data cache line size in bytes and uses 64
when the system cannot report it. `prefetch` is a hint.

Use `fence` for a full barrier, `loadFence` for acquire ordering and
`storeFence` for release ordering. On Windows Arm64, `flushCacheLine`
issues a full memory fence. It cannot guarantee eviction or writeback
on that target.

### `numa` — Memory placement

`nodeCount` returns at least one node. `available` reports whether there
are multiple nodes. `cpuCount` and `memoryOnNode` return zero for an
invalid node. `distance` returns 10 for local access and -1 if either
node is invalid.

Check the optional pointer from `nodeAlloc`, `localAlloc` or
`interleaveAlloc` before use. Release a successful allocation with
`free` using its original size in bytes. `bindThread` and
`setMemoryPolicy` report failure with -1. `bindGreenThread` sets a
scheduler preference and `preferredNode` returns -1 for no preference.
Actual placement depends on the operating system and host topology.

### `simd` — SIMD Vector Operations

**Purpose:** Compiler-recognized operations on Run's first-class SIMD vector and
mask primitives. The `simd` namespace maps to runtime helpers and target
intrinsics, with scalar fallbacks when no fast path is available.

**Key scalar and vector types:**
```
// Scalar lane types used by SIMD indexing
i8, i16, i32, f32, f64

// Built-in vector primitives
v4f32, v2f64, v4i32, v8i16, v16i8
v8f32, v4f64, v8i32, v16i16, v32i8

// Built-in mask primitives
v2bool, v4bool, v8bool, v16bool, v32bool
```

**Key operations:**
```
// Element-wise operators on matching vector types
v + w
v - w
v * w
v / w

// Comparisons return the matching mask type
v < w
v <= w
v > w
v >= w
v == w
v != w

// Lane access
lane := v[i]
v[i] = lane_value        // mutable local/parameter only

// SIMD literal syntax
v4f32{ 1.0, 2.0, 3.0, 4.0 }
```

**Compiler-recognized `simd.*` builtins:**
```
hadd(v) scalar
dot(a, b) scalar
shuffle(v, idx0, ..., idxN) vector     — one literal index per lane, all indices in range
min(a, b) vector
max(a, b) vector
select(mask, a, b) vector              — mask lane count must match vector lane count
load(ptr) vector                       — aligned load from @Vector or &Vector
loadUnaligned(ptr) vector              — unaligned load from @Vector or &Vector
store(ptr, v)                          — aligned store through &Vector
map2(dst, a, b, kernel) int            — process matching slice elements and return the count written
preferredWidth() int                   — preferred map2 width in bits (0, 128 or 256)
loadPartial(T, src) vector             — load one vector from a slice, zero-fill missing lanes
storePartial(dst, v) int               — write lanes that fit and return their count
width() int                            — fast-path width in bits, or 0 when unavailable
sqrt(v) vector                         — element-wise square root (float vectors only)
abs(v) vector                          — element-wise absolute value (float vectors only)
floor(v) vector                        — element-wise floor (float vectors only)
ceil(v) vector                         — element-wise ceiling (float vectors only)
round(v) vector                        — element-wise round to nearest (float vectors only)
fma(a, b, c) vector                    — fused multiply-add a*b+c (float vectors only)
clamp(v, lo, hi) vector                — element-wise clamp to [lo, hi]
broadcast(T, scalar) vector            — fill all lanes of vector type T with scalar
i32ToF32(v) vector                     — convert v4i32/v8i32 to v4f32/v8f32
f32ToI32(v) vector                     — convert v4f32/v8f32 to v4i32/v8i32
```

**Notes:**
- `simd` is currently a compiler-recognized pseudo-package; it does not rely on
  ordinary package loading.
- `unsafe.alignof(T)` returns the natural SIMD alignment (`16` for 128-bit
  vectors, `32` for 256-bit vectors).
- `f32ToI32` uses the current rounding direction for four lanes on SSE2
  and up to eight on AVX. The default is nearest with ties to even.
  Out-of-range inputs and NaNs produce the minimum signed 32-bit value
  on those paths. Other paths truncate towards zero, saturate out-of-range
  values and convert NaN to zero. The same rules apply to callbacks.

**Dependencies:** None (compiler-recognized namespace lowered to runtime helpers/intrinsics)

### `debug` — Debugging utilities

`stackTrace(skip)` starts with the immediate caller for zero and skips
additional frames for positive values. A negative or excessive skip returns
an empty slice. Each `StackFrame` exposes `function`, `file` and `line`.
Without debug symbols or a symbolizer the file may be the module name and
the line may be zero. Compile with `-g` and make `addr2line` on Linux or
`atos` on macOS available to the program for source locations.
`formatStack(frames)` emits a function name followed by an indented
`file:line` on the next line. `printStack()` writes the trace to stderr.

`assert(condition, message)` and `assertEq(expected, actual)` remain active
in optimized programs. Equality includes the dynamic types. `todo(message)`
and `unreachable(message)` always panic. `breakpoint()` lets a debugger
stop execution on supported targets. On WASI it returns immediately.

### `runtime` — Runtime introspection

`numCpu()` reports logical CPUs. `numGoroutine()` includes the caller.
`gomaxprocs(n)` returns the previous scheduler limit. Query it with zero.
Choose the startup limit with the `RUN_MAXPROCS` environment variable.
`yield()` gives another runnable task a chance to execute. `version()`
returns the Run version.

`memStats()` reports `allocCount`, `freeCount`, `bytesAllocated`,
`bytesFreed`, `generationChecks` and `generationFailures`. These counters
can change concurrently. `gcDisable()` and `gcEnable()` control the
process-wide generation checker.

`caller(skip)` returns a `Caller` with `file`, `line` and `ok`.
Zero selects the caller. Unavailable or invalid frames have `ok == false`.
`stack()` returns a formatted stack trace.

### `unsafe` — Borrowed pointers and storage layout

A `Pointer` holds a byte address. Keep the owner alive and in place until
the last use of every alias. Never retain an address across a slice growth,
move or free, or write through a read-only borrow.

```run
package main

use "unsafe"

type Header struct { tag byte, length int }

pub fun main() {
    var data = []byte{1, 2, 3, 4}
    p := unsafe.ptr(data)
    unsafe.copy(unsafe.add(p, 1), p, 3)
    view := unsafe.slice(p, 4, 4)
    if view[1] != 1 or view[2] != 2 or view[3] != 3 { panic("copy failed") }
    var length = unsafe.sizeof(Header)
    field := unsafe.offsetof(Header, "length")
    alignment := unsafe.alignof(Header)
    r := unsafe.cast(&int, unsafe.ptr(&length))
    r.* = field + alignment
}
```

- `ptr` accepts a mutable scalar reference, a byte slice, a reference to
  that slice or a supported boxed value. An empty slice gives `nullPtr()`.
  Check an address with `isNull` or compare two addresses with `eq`.
- `add` and `sub` take byte displacements. Use `diff(a, b)` only within
  one allocation. `align` rounds up to a positive power-of-two boundary.
- `cast(&T, p)` and `cast(@T, p)` produce aligned mutable and read-only
  scalar references. `cast(T, p)` means `cast(&T, p)`. The one-argument
  `cast(p)` returns a boxed byte reference or null.
- `slice(p, length, capacity)`, `slice(p, length)` and `read(p, length)`
  borrow storage. The two-argument forms set capacity to length. These views
  cannot grow. `write(p, data)` and `copy(dst, src, n)` allow overlap.
  `zero(p, n)` clears bytes. A null address is valid only for zero bytes.
  Address arithmetic checks integer overflow, not allocation boundaries.
- `sizeof`, `alignof` and `offsetof` use target ABI layout. The first
  argument is a type. Field names must be string literals. Record layout
  describes the exported ABI. Managed Run records may use a different
  internal representation. Take the address of a scalar field directly.

`unsafe.loadByte(address)` and `unsafe.storeByte(address, value)` access one byte. `unsafe.loadWord(address)` and `unsafe.storeWord(address, value)` access eight bytes in native byte order, even at an unaligned address. Addresses and values are `int`. The general pointer conversion and layout functions above are still design work.

### `unsafe/memory` — Byte ranges

#### Raw memory operations

Import `unsafe/memory` to work with byte slices or buffers provided by a host. Keep both buffers alive for the entire call. The caller checks bounds and write permissions. Counts are measured in bytes. A nonpositive count performs no memory access and allows null addresses.

| Run call | Result |
| --- | --- |
| `memory.memcpy(dst, src, count)` | Copies disjoint ranges and returns `dst`. |
| `memory.memmove(dst, src, count)` | Copies possibly overlapping ranges and returns `dst`. |
| `memory.memset(dst, value, count)` | Repeats the low byte of `value` and returns `dst`. |
| `memory.memcmp(left, right, count)` | Returns zero for equal ranges. Otherwise the sign follows the first differing pair of unsigned bytes. |
| `memory.indexByte(address, value, count)` | Returns the first byte offset equal to the low byte of `value`, or `-1` when absent. |

All parameters and return values are `int`. In hosted programs, `unsafe.sliceData(data)` borrows the address of the first byte of a writable `[]byte`. It checks the generation and returns zero for an empty slice. A nonempty read-only slice is rejected. Keep the owner alive and obtain a fresh address after any append that can move the buffer. An integer address carries no lifetime or bounds checks.

For a known writable span, `unsafe.fillBlock16(dst, value)`, `unsafe.fillBlock32(dst, value)` and `unsafe.fillBlock(dst, value)` write exactly 16, 32 and 64 bytes, respectively. They take two `int` arguments, repeat the low byte at any alignment and return no value. Each call requires the full span to be writable. `unsafe.streamFillBlock(dst, value)` writes 64 bytes with the same semantics and allows the backend to use non-temporal stores for long fills. The hint has no effect on the memory order or the alignment contract.

```run
package main

use "fmt"
use "unsafe"
use "unsafe/memory"

pub fun main() {
    var data []byte = "abcd"
    p := unsafe.sliceData(data)
    memory.memmove(p + 1, p, len(data) - 1)
    memory.memset(p, 'X', 1)
    var text string = data
    fmt.println(text) // Xabc
}
```

In a [freestanding object](/reference/compiler-status/#direct-machine-code-generation), take the address and byte count from the caller.

```run
package buffer

use "unsafe/memory"

pub fun shift(address int, length int) {
    if length <= 0 { return }
    memory.memmove(address + 1, address, length - 1)
    memory.memset(address, 0, 1)
}
```
