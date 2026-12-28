# Standard library backlog

This directory turns the standard library audit at revision 9281866 into
implementation assignments. Each `<package>.md` file (or a numbered part
such as `net-http-2-http11-wire.md`) is a self-contained prompt for one
coding agent and one focused change: scope, the measured state of every
public function, what to implement against which specification, constraints,
dependencies, a test plan with oracles, acceptance criteria and a size
estimate. Every public function or method of a package that is not complete
appears in exactly one table row of exactly one assignment.

Use the [recommended sequence](#recommended-sequence) below, dispatch one
assignment per branch, and re-run the audit for the package when it lands.

## How the state was measured

`python3 tools/stdlib_audit.py` (add `--package <path>` to narrow it) does
three things for every entry of `stdlib/packages.txt`:

1. It lists public functions, methods, types and globals with their
   `file:line`.
2. It flags suspicious bodies: empty bodies, constant results, ignored
   inputs, pass-through returns, explicit error-only bodies, reserve-only
   buffers and TODO/placeholder/"would happen here" comments.
3. It builds a native probe program per package that calls every public
   function with zero-valued arguments, using `run build` and an empty
   `PATH`. If the package probe fails, it builds one probe per function and
   records each first diagnostic.

The JSON report goes to `.zig-cache/stdlib_audit/stdlib_audit.json`. Probes
only compile, they do not run. Heuristic flags are leads. Each assignment's
table was reviewed by reading the code. Where it was cheap, findings were
confirmed with native programs compared against Python or the governing
specification; the "Problem / evidence" column records the commands and
values.

**The `build -c --no-dce` object gate does not prove that a package can be
used.** A plain line in `stdlib/packages.txt` is an SDK contract. When a
program imports such a package, native code lowers only the functions in
`stage1/native_calls.run:nativeContractBody`. Every other call fails with
`unsupported external function in native code`, even when the Run body is
correct. At 9281866, native programs cannot call 1,041 of the 1,491 public functions; 436 can. Most of
them are in packages that pass the object gate. `encoding/base64` is
the known example. The same applies to `hash/fnv`, `math`, `unicode`,
`io` and most others.

At `73847f1`, the same probe compiled 621 of 1,493 public calls outside
`crypto/internal/`. All 436 previously callable names still compiled.
Another 73 calls compiled in the internal packages. These counts describe
compilation only. The assignment tables retain the original audit so each
change can be measured against the same baseline.

Statuses used in the tables:

| Status | Meaning |
| --- | --- |
| implemented | The body is correct and a native program can call it. |
| contract-only | The body looks correct after review, but native programs cannot call it. Binding it is the main work. |
| partial | The body does real work but is wrong in documented cases. |
| stub | The body ignores its inputs, returns a constant or canned success, or does nothing. |
| unknown | The probe could not name the function. Assignments state how to verify it. |

Package status in the index: **complete** (every function implemented),
**facade** (bodies look right, but native programs cannot call them),
**partial**, **stub** (at least half the functions are stubs) and
**integrated** (the implementation branch has landed and the assignment
describes any residual work).

## Findings that cut across packages

These need one decision each, not one per package. The affected
assignments repeat them as QUESTION FOR OWNER blocks.

1. **Binding policy.** Each assignment ends by binding its package. It is
   promoted to `+pkg` when no compiler pass refers to the package, as
   with `archive/zip`, `hash/crc32` and `text/template`. Otherwise its
   bodies are enabled through `nativeContractBody`. Keep `hash` as a
   plain SDK contract to preserve the public names `hash.Hash32` and
   `hash.Hash64`. The packages with compiler special cases are
   `fmt`, `os`, `os/exec`, `errors`, `unsafe`, `simd`, `net`, `io`, `flag`,
   `hash` and `crypto/x509`. Confirm this policy once.
2. **Variant error types and `!T`.** `FlagError`, `CliError`, `CertError`,
   `JwkError`, `Http2Error`, `GrpcError` and `TlsError` are declared as
   variants, but `!T` carries `errors.Error`. Several assignments cannot
   return the errors their APIs promise until this is decided (group A
   recommendation: let variants implement `errors.Error`).
3. **Private fields.** The data fields of many public records are private,
   for example `net/http` `Request`, `Response`, `Cookie`, `Server`,
   `Transport` and `Client`, `debug.StackFrame`, `time.Location` and
   `x509.Certificate`. They cannot be read or built outside the package
   even after the bodies are written.
4. **`alloc([]T, n)` reserves capacity; it does not set the length.**
   Bodies that index the result directly are wrong: the `net.Ip`
   constructors, the `archive/tar` buffers and others. Search for this
   pattern in every assignment.
5. **Native defects found during the audit.** Each blocks one assignment and
   needs a compiler regression test:
   - `iter.filter` never terminates natively. `count`, `take` and `range`
     work.
   - Binding an inlined call's result to an unused `let` fails with
     `duplicate native symbol run_local_373`. Example:
     `let x0 = memory.indexByte(1, 2, 3)`. Using the result does not fail.
   - The probe for `context.TODO()` fails with `native expression is not
     supported: root pack...` in `unsafe.run`.
   - `fmt.println` of an optional (`int?`) is rejected natively.
6. **Tests do not run.** `test "name" (t) { }` blocks do not parse and
   `run test` only compiles `test_*` functions, so about 100 `*_test.run`
   files have never run. `testing` `expect` evaluates 6 of 29 operators and
   passes the rest silently (see `testing-1-*` and `testing-2-*`). Until
   this is fixed, the native fixtures under `tests/e2e/stdlib/` are the
   only executing tests for the standard library.
7. **Missing foundations.** No `encoding/asn1` or `encoding/pem` package
   exists, so `crypto/x509` builds private ones. `encoding/base64` is a stub
   that `x509`, `jwk`, `jwt` and HTTP basic authentication need.
8. **Seed regeneration.** Assignments that change `stage1/` or
   `src/runtime/` must put the regenerated seed in a separate commit:
   `iter`, `errors`, `unsafe`, `unsafe/memory`, `debug`, `math` (if it
   needs an intrinsic), `os/signal`, `testing-1`, `net-2`, `net-3` and
   `embed`. Run them one at a time or regenerate once after merging.

## Index

The audit at `9281866` identified 73 packages needing work. The status counts come
from the reviewed tables in each assignment: 1,198 function and method rows
across 86 assignment files. Tiers: **P0** blocks other packages or basic
programs, **P1** is widely used, **P2** is specialised. Sizes follow
S < M < L < XL. A split package lists one size per part.

| Package | Status | Assignment(s) | impl | contract-only | partial | stub | unknown | Tier | Depends on | Original branch | Size |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- | --- | --- | --- |
| `archive/tar` | partial | [archive-tar](archive-tar.md) | 0 | 2 | 4 | 2 | 0 | P2 | io, strconv | — | M |
| `archive/zip` | partial | [archive-zip](archive-zip.md) | 0 | 3 | 4 | 3 | 0 | P1 | compress/flate (deflate) | `hardening/stdlib-placeholders` (stored entries) | M |
| `bufio` | partial | [bufio](bufio.md) | 0 | 4 | 7 | 0 | 0 | P1 | io, unicode/utf8 | — | S |
| `cli` | stub | [cli](cli.md) | 0 | 17 | 0 | 29 | 0 | P1 | flag | — | L |
| `compress/flate` | partial | [compress-flate-1-inflate](compress-flate-1-inflate.md), [compress-flate-2-deflate](compress-flate-2-deflate.md) | 0 | 1 | 5 | 3 | 0 | P1 | io | — | L+XL |
| `compress/gzip` | partial | [compress-gzip](compress-gzip.md) | 0 | 6 | 1 | 5 | 0 | P1 | compress/flate, hash/crc32 | — | M |
| `compress/zlib` | partial | [compress-zlib](compress-zlib.md) | 0 | 2 | 5 | 4 | 0 | P1 | compress/flate, Adler-32 (new) | — | M |
| `compress/zstd` | stub | [compress-zstd-1-decoder](compress-zstd-1-decoder.md), [compress-zstd-2-encoder](compress-zstd-2-encoder.md) | 0 | 4 | 1 | 9 | 0 | P2 | hash (XXH64) | — | XL+XL |
| `context` | partial | [context](context.md) | 0 | 4 | 3 | 0 | 0 | P0 | sync, time | — | S |
| `crypto` | integrated | [crypto](crypto.md) | 0 | 7 | 0 | 0 | 0 | P1 | crypto/subtle, crypto/rand | `hardening/stdlib-no-dce` | S |
| `crypto/aes` | integrated | [crypto-aes](crypto-aes.md) | 0 | 3 | 0 | 1 | 0 | P1 | crypto/subtle, crypto/rand, internal bigmod/nistec | `hardening/crypto-nist-rsa` | S |
| `crypto/argon2` | integrated | [crypto-argon2](crypto-argon2.md) | 0 | 3 | 0 | 0 | 0 | P1 | crypto/subtle, crypto/rand | `hardening/stdlib-no-dce` | S |
| `crypto/blake2b` | integrated | [crypto-blake2b](crypto-blake2b.md) | 0 | 9 | 0 | 1 | 0 | P1 | crypto/subtle, crypto/rand | `hardening/stdlib-no-dce` | S |
| `crypto/blake3` | integrated | [crypto-blake3](crypto-blake3.md) | 0 | 7 | 0 | 2 | 0 | P1 | crypto/subtle, crypto/rand | `hardening/stdlib-no-dce` | S |
| `crypto/chacha20poly1305` | integrated | [crypto-chacha20poly1305](crypto-chacha20poly1305.md) | 0 | 5 | 0 | 1 | 0 | P1 | crypto/subtle, crypto/rand | `hardening/stdlib-no-dce` | S |
| `crypto/cipher` | integrated | [crypto-cipher](crypto-cipher.md) | 0 | 18 | 2 | 0 | 0 | P1 | crypto/subtle, crypto/rand, internal bigmod/nistec | `hardening/crypto-nist-rsa` | S |
| `crypto/ecdh` | integrated | [crypto-ecdh](crypto-ecdh.md) | 0 | 6 | 0 | 0 | 0 | P1 | crypto/subtle, crypto/rand, internal bigmod/nistec | `hardening/crypto-nist-rsa` | S |
| `crypto/ecdsa` | integrated | [crypto-ecdsa](crypto-ecdsa.md) | 0 | 6 | 2 | 1 | 0 | P1 | crypto/subtle, crypto/rand, internal bigmod/nistec | `hardening/crypto-nist-rsa` | S |
| `crypto/ed25519` | integrated | [crypto-ed25519](crypto-ed25519.md) | 0 | 11 | 1 | 0 | 0 | P1 | crypto/subtle, crypto/rand | `hardening/stdlib-no-dce` | S |
| `crypto/hkdf` | integrated | [crypto-hkdf](crypto-hkdf.md) | 0 | 4 | 0 | 0 | 0 | P1 | crypto/subtle, crypto/rand | `hardening/stdlib-no-dce` | S |
| `crypto/jwk` | stub | [crypto-jwk](crypto-jwk.md) | 0 | 1 | 0 | 8 | 0 | P2 | encoding/base64, encoding/json, crypto key types, net/http | — | M |
| `crypto/jwt` | integrated | [crypto-jwt](crypto-jwt.md) | 0 | 2 | 1 | 4 | 0 | P1 | crypto/rsa, crypto/ecdsa (for RS/ES) | `hardening/stdlib-no-dce` | M |
| `crypto/md5` | integrated | [crypto-md5](crypto-md5.md) | 0 | 5 | 0 | 2 | 0 | P1 | crypto/subtle, crypto/rand, internal bigmod/nistec | `hardening/crypto-nist-rsa` | S |
| `crypto/pbkdf2` | integrated | [crypto-pbkdf2](crypto-pbkdf2.md) | 0 | 1 | 0 | 0 | 0 | P1 | crypto/subtle, crypto/rand | `hardening/stdlib-no-dce` | S |
| `crypto/rsa` | integrated | [crypto-rsa](crypto-rsa.md) | 0 | 10 | 2 | 1 | 0 | P1 | crypto/subtle, crypto/rand, internal bigmod/nistec | `hardening/crypto-nist-rsa` | S |
| `crypto/scrypt` | integrated | [crypto-scrypt](crypto-scrypt.md) | 0 | 1 | 0 | 0 | 0 | P1 | crypto/subtle, crypto/rand | `hardening/stdlib-no-dce` | S |
| `crypto/sha1` | integrated | [crypto-sha1](crypto-sha1.md) | 0 | 5 | 0 | 2 | 0 | P1 | crypto/subtle, crypto/rand, internal bigmod/nistec | `hardening/crypto-nist-rsa` | S |
| `crypto/sha256` | integrated | [crypto-sha256](crypto-sha256.md) | 0 | 8 | 0 | 1 | 0 | P1 | crypto/subtle, crypto/rand | `hardening/stdlib-no-dce` | S |
| `crypto/sha3` | integrated | [crypto-sha3](crypto-sha3.md) | 0 | 14 | 0 | 0 | 0 | P1 | crypto/subtle, crypto/rand, internal bigmod/nistec | `hardening/crypto-nist-rsa` | S |
| `crypto/sha512` | integrated | [crypto-sha512](crypto-sha512.md) | 0 | 10 | 0 | 1 | 0 | P1 | crypto/subtle, crypto/rand | `hardening/stdlib-no-dce` | S |
| `crypto/tls` | partial | [crypto-tls](crypto-tls.md) | 0 | 4 | 7 | 1 | 0 | P1 | crypto/x509, net-2, primitives from `hardening/stdlib-no-dce` and `hardening/crypto-nist-rsa` | — | XL |
| `crypto/x25519` | integrated | [crypto-x25519](crypto-x25519.md) | 0 | 5 | 0 | 0 | 0 | P1 | crypto/subtle, crypto/rand | `hardening/stdlib-no-dce` | S |
| `crypto/x509` | partial | [crypto-x509](crypto-x509.md) | 2 | 6 | 6 | 0 | 0 | P1 | encoding/base64, primitives from both crypto branches, time | — | XL |
| `debug` | stub | [debug](debug.md) | 0 | 0 | 0 | 8 | 0 | P2 | runtime unwinder | — | M |
| `embed` | partial | [embed](embed.md) | 0 | 26 | 1 | 0 | 0 | P2 | compiler embedding (owner decision) | — | XL |
| `encoding/base64` | stub | [encoding-base64](encoding-base64.md) | 0 | 0 | 0 | 6 | 0 | P0 | — | — | S |
| `encoding/csv` | partial | [encoding-csv](encoding-csv.md) | 0 | 8 | 2 | 0 | 0 | P1 | io, bufio | — | S |
| `encoding/hex` | stub | [encoding-hex](encoding-hex.md) | 0 | 0 | 0 | 7 | 0 | P1 | — | — | S |
| `encoding/json` | partial | [encoding-json-1-parse](encoding-json-1-parse.md), [encoding-json-2-marshal](encoding-json-2-marshal.md), [encoding-json-3-unmarshal](encoding-json-3-unmarshal.md) | 0 | 19 | 5 | 3 | 0 | P0 | strconv, unicode/utf8; reflection decision for typed APIs | — | L+M+M |
| `encoding/proto` | partial | [encoding-proto](encoding-proto.md) | 0 | 28 | 7 | 0 | 0 | P2 | — | — | S |
| `encoding/toml` | stub | [encoding-toml-1-parser](encoding-toml-1-parser.md), [encoding-toml-2-marshal](encoding-toml-2-marshal.md) | 0 | 2 | 0 | 13 | 0 | P2 | owner decision on `Value`, strconv, time | — | L+M |
| `encoding/xml` | partial | [encoding-xml-1-tokenizer](encoding-xml-1-tokenizer.md), [encoding-xml-2-marshal](encoding-xml-2-marshal.md) | 0 | 4 | 3 | 5 | 0 | P2 | io, strconv | — | L+M |
| `encoding/yaml` | stub | [encoding-yaml-1-parser](encoding-yaml-1-parser.md), [encoding-yaml-2-marshal](encoding-yaml-2-marshal.md) | 0 | 2 | 0 | 24 | 0 | P2 | strconv; reflection decision | — | XL+M |
| `errors` | partial | [errors](errors.md) | 0 | 11 | 0 | 1 | 0 | P0 | compiler (dynamic type identity) | — | M |
| `flag` | stub | [flag](flag.md) | 2 | 1 | 0 | 39 | 0 | P1 | strconv, time, os | — | M |
| `fmt` | integrated | [fmt](fmt.md) | 7 | 1 | 0 | 0 | 0 | P0 | — | `hardening/stdlib-placeholders` | S |
| `hash` | integrated | [hash](hash.md) | 14 | 3 | 4 | 0 | 0 | P1 | — | `hardening/stdlib-placeholders` | S |
| `hash/crc32` | partial | [hash-crc32](hash-crc32.md) | 0 | 9 | 1 | 0 | 0 | P1 | hash | `hardening/stdlib-placeholders` (promotion only) | S |
| `hash/fnv` | partial | [hash-fnv](hash-fnv.md) | 0 | 4 | 0 | 2 | 0 | P2 | hash | — | S |
| `html` | partial | [html](html.md) | 0 | 1 | 1 | 0 | 0 | P2 | — | — | M |
| `io` | partial | [io](io.md) | 1 | 9 | 13 | 0 | 0 | P0 | — | — | M |
| `io/fs` | partial | [io-fs](io-fs.md) | 0 | 5 | 1 | 0 | 0 | P2 | path, io, os | — | S |
| `iter` | partial | [iter](iter.md) | 0 | 17 | 1 | 0 | 0 | P2 | compiler fix (filter hang) | — | M |
| `log` | facade | [log](log.md) | 0 | 18 | 0 | 0 | 0 | P1 | io, os, sync | — | S |
| `math` | partial | [math](math.md) | 0 | 11 | 25 | 0 | 0 | P0 | float bit-cast intrinsic | — | L |
| `math/rand` | partial | [math-rand](math-rand.md) | 0 | 0 | 15 | 0 | 0 | P2 | crypto/rand, sync | — | S |
| `metrics` | partial | [metrics](metrics.md) | 0 | 34 | 2 | 0 | 0 | P2 | strconv, fmt, sync | — | S |
| `mime` | partial | [mime](mime.md) | 5 | 0 | 0 | 1 | 0 | P2 | sync | — | S |
| `net` | stub | [net-1-ip-addressing](net-1-ip-addressing.md), [net-2-listen-accept-udp-unix](net-2-listen-accept-udp-unix.md), [net-3-dns](net-3-dns.md) | 11 | 13 | 12 | 78 | 0 | P0 | runtime socket intrinsics (net-2/3) | — | M+XL+L |
| `net/grpc` | stub | [net-grpc](net-grpc.md) | 0 | 5 | 0 | 9 | 0 | P2 | net/http2, encoding/proto, context, errors | — | XL |
| `net/http` | stub | [net-http-1-core-types-headers-cookies-forms](net-http-1-core-types-headers-cookies-forms.md), [net-http-2-http11-wire](net-http-2-http11-wire.md), [net-http-3-client](net-http-3-client.md), [net-http-4-server-mux-middleware](net-http-4-server-mux-middleware.md) | 0 | 6 | 3 | 95 | 0 | P1 | net, url, mime, bufio, io, strconv, encoding/base64; crypto/tls for https | — | L+XL+XL+XL |
| `net/http2` | stub | [net-http2](net-http2.md) | 0 | 1 | 0 | 3 | 0 | P2 | net, crypto/tls, net/http, context | — | XL |
| `os/signal` | stub | [os-signal](os-signal.md) | 0 | 0 | 0 | 5 | 0 | P1 | runtime relay (exists), compiler lowering | — | M |
| `path` | partial | [path](path.md) | 7 | 0 | 2 | 0 | 0 | P2 | — | — | S |
| `regex` | partial | [regex](regex.md) | 14 | 0 | 1 | 0 | 0 | P2 | — | — | S |
| `strconv` | partial | [strconv](strconv.md) | 8 | 0 | 7 | 0 | 0 | P0 | math/bits | — | L |
| `testing` | partial | [testing-1-context-bench-fuzz-runner](testing-1-context-bench-fuzz-runner.md), [testing-2-expect-and-operators](testing-2-expect-and-operators.md) | 0 | 39 | 18 | 4 | 0 | P0 | compiler frontend + runner, os, time, regex | — | XL+L |
| `text/template` | partial | [text-template](text-template.md) | 0 | 3 | 5 | 1 | 0 | P2 | html, fmt; data-model decision | `hardening/stdlib-placeholders` (parseFiles only) | XL |
| `time` | partial | [time](time.md) | 31 | 0 | 4 | 0 | 0 | P1 | os | — | M |
| `unicode` | partial | [unicode](unicode.md) | 0 | 0 | 15 | 0 | 0 | P1 | — | — | M |
| `unsafe` | stub | [unsafe](unsafe.md) | 0 | 7 | 0 | 10 | 0 | P2 | compiler intrinsics (owner decision) | — | M |
| `unsafe/memory` | facade | [unsafe-memory](unsafe-memory.md) | 4 | 1 | 0 | 0 | 0 | P2 | compiler fix (inline duplicate symbol) | — | S |
| `url` | partial | [url](url.md) | 13 | 0 | 3 | 0 | 0 | P1 | — | — | M |

## Recommended sequence

Work moves in waves. Within a wave, assignments are independent unless the
Depends on column says otherwise. Run the assignments that change `stage1/`
or `src/runtime/` one at a time (finding 8).

0. **Decisions and integration.** Answer the cross-cutting questions above:
   binding policy, variant errors, private fields, reflection for typed
   encoders (json/toml/yaml/xml/proto/template), `unsafe` type arguments,
   the toml `Value` payloads and the `embed` mechanism. The three implementation branches for
   the 23 integrated rows have landed. Check the residual work in each
   assignment against the current compiler before scheduling it.
1. **Foundations (P0).** [unsafe-memory](unsafe-memory.md) (compiler
   defect), [strconv](strconv.md), [math](math.md), [errors](errors.md),
   [io](io.md), [context](context.md), [encoding-base64](encoding-base64.md),
   [encoding-hex](encoding-hex.md), [net-1-ip-addressing](net-1-ip-addressing.md),
   [testing-1](testing-1-context-bench-fuzz-runner.md) then
   [testing-2](testing-2-expect-and-operators.md). Tests that run are the
   multiplier for every later wave.
2. **Text, data and I/O helpers.** [bufio](bufio.md), [unicode](unicode.md),
   [url](url.md), [time](time.md), [path](path.md), [io-fs](io-fs.md),
   [log](log.md), [hash-crc32](hash-crc32.md), [hash-fnv](hash-fnv.md),
   [encoding-csv](encoding-csv.md), [html](html.md),
   [encoding-proto](encoding-proto.md), [compress-flate-1](compress-flate-1-inflate.md)
   then [compress-flate-2](compress-flate-2-deflate.md),
   [encoding-json-1](encoding-json-1-parse.md) then
   [encoding-json-2](encoding-json-2-marshal.md),
   [net-2](net-2-listen-accept-udp-unix.md) (runtime intrinsics),
   [os-signal](os-signal.md), [flag](flag.md).
3. **Containers, CLI, certificates and HTTP basics.**
   [compress-gzip](compress-gzip.md), [compress-zlib](compress-zlib.md),
   [archive-zip](archive-zip.md), [archive-tar](archive-tar.md),
   [encoding-json-3](encoding-json-3-unmarshal.md), [cli](cli.md),
   [net-3-dns](net-3-dns.md), [crypto-x509](crypto-x509.md), then
   [crypto-tls](crypto-tls.md), the residuals in
   [crypto-jwt](crypto-jwt.md) and [crypto-scrypt](crypto-scrypt.md),
   [net-http-1](net-http-1-core-types-headers-cookies-forms.md) and
   [net-http-2](net-http-2-http11-wire.md).
4. **Applications.** [net-http-3](net-http-3-client.md),
   [net-http-4](net-http-4-server-mux-middleware.md),
   [text-template](text-template.md),
   [encoding-xml-1](encoding-xml-1-tokenizer.md) then
   [encoding-xml-2](encoding-xml-2-marshal.md), [metrics](metrics.md),
   [math-rand](math-rand.md), [mime](mime.md), [regex](regex.md),
   [debug](debug.md), [unsafe](unsafe.md), [iter](iter.md).
5. **Specialised protocols and formats.** [net-http2](net-http2.md), then
   [net-grpc](net-grpc.md), [crypto-jwk](crypto-jwk.md),
   [compress-zstd-1](compress-zstd-1-decoder.md) then
   [compress-zstd-2](compress-zstd-2-encoder.md),
   [encoding-yaml-1](encoding-yaml-1-parser.md) then
   [encoding-yaml-2](encoding-yaml-2-marshal.md),
   [encoding-toml-1](encoding-toml-1-parser.md) then
   [encoding-toml-2](encoding-toml-2-marshal.md), and [embed](embed.md).

## Packages verified as complete

These 19 packages have no assignment. Every public function builds in a
native probe, and review found no stub bodies. The evidence column states
how far each package was checked. A probe that builds does not prove the
function is correct, so packages checked only by probe should get oracle
tests when the test runner works (finding 6).

| Package | Functions | Evidence |
| --- | ---: | --- |
| `strings` | 30 | Native oracle checks of `fields`, `toTitle`, `equalFold`, `splitN`, `indexOf` (byte index) and `split` with an empty separator, compared with Go. Case mapping is ASCII-only by its documented contract. `replace(s, "", new)` returns `s` unchanged, where Go inserts `new` at every rune boundary. The doc comment does not cover this case. |
| `bytes` | 20 | Probe and a `trim` oracle check. |
| `sort` | 14 | Probe and checks of `ints` and `searchInts`. |
| `math/bits` | 21 | Probe and checks of `leadingZeros`, `onesCount`, `reverseBytes` and `len`. `add`, `sub` and `mul` return one word (no carry/high word) by declaration. |
| `unicode/utf8` | 11 | Checks that surrogate encodings, overlong forms and `validRune(0xD800)` are rejected, plus `runeCountString`. |
| `sync` | 19 | Probe, including the `inline pub fun` primitives. |
| `slices`, `maps`, `cmp` | 17, 8, 9 | Probe only (`any`-based helpers). |
| `asm`, `numa`, `runtime` | 13, 14, 10 | Probe only. The bodies are compiler builtins. |
| `crypto/rand` | 6 | Probe, `tests/e2e/test_crypto_rand.py` and a check of `bytes(8)`. |
| `crypto/chacha20` | 4 | Probe. The `bindings` fixture's keystream `76 b8 e0 ad` matches RFC 8439 Appendix A.1 test vector 1 for an all-zero key and nonce. |
| `crypto/subtle` | 7 | Probe and the `bindings` fixture (`hmac.equal`). |
| `crypto/hmac` | 7 | Probe and fixture. Native SHA-256 is available after integration. |
| `os` | 48 | Probe, `tests/e2e/test_os.py`, `test_os_windows.py` and the `os_files` fixture. |
| `os/exec` | 15 | The placeholder bodies are contracts. The calls lower to runtime services (`stage1/target_c_native.run:nativeCliSpec`) and are exercised by `tests/e2e/test_exec.py`. Child processes are unavailable on WASI and iOS by design. |
| `simd` | 20 | The functions are compiler intrinsics covered by the native SIMD corpus. Two probe failures come from probe argument shapes: `shuffle` needs literal indices, and `broadcast` is called as `simd.broadcast(v4f32, 1.0)` although `simd.run:147` declares `broadcast(v v4f32)`. That declaration does not match the intrinsic's usage. |

`exec`, `fs`, `signal` and `syscall` are catalog aliases with no Run
source. The compiler or runtime defines them, and they have no public Run
declarations to audit.

## Reproducing and updating

```sh
zig build -j4
python3 tools/stdlib_audit.py --markdown /tmp/summary.md      # about 8 minutes, 4 jobs
python3 tools/stdlib_audit.py --package encoding/base64        # one package
python3 tools/stdlib_audit.py --root ../other-worktree --run ../other-worktree/zig-out/bin/run --package crypto/sha256
```

Pass the compiler built from the checkout under audit. Probes resolve
`use` paths against the compiler's installed `share/run/stdlib`. The
original branch measurements in the crypto assignments come from the owner
worktrees' compilers as built on 2026-12-23.
