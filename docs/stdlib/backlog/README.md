# Standard library work

[GitHub issue #473](https://github.com/marsolab/runlang/issues/473) tracks standard library work by priority.
Use the linked issues for current scope, dependencies, acceptance criteria
and progress. Each open issue includes the original assignment and the
native API inventory.

The [original audit](https://github.com/marsolab/runlang/blob/c97d0985a12ff6ef4b084a3fde8b9694a6934a32/docs/stdlib/backlog/README.md) records the measurements, the proposed
[implementation order](https://github.com/marsolab/runlang/blob/c97d0985a12ff6ef4b084a3fde8b9694a6934a32/docs/stdlib/backlog/README.md#recommended-sequence) and the
[decisions shared across packages](https://github.com/marsolab/runlang/blob/c97d0985a12ff6ef4b084a3fde8b9694a6934a32/docs/stdlib/backlog/README.md#findings-that-cut-across-packages).

To check a package on the current compiler, build it and run the import
probes from the `run/` directory.

```sh
zig build
python3 ../ecosystem/tools/stdlib_audit.py --package encoding/base64
```

The probes check whether calls compile. Run the behavior tests listed in
the issue before closing it.

## Issue directory

| Package | Assignments |
| --- | --- |
| `archive/tar` | [#516](https://github.com/marsolab/runlang/issues/516) |
| `archive/zip` | [#488](https://github.com/marsolab/runlang/issues/488) |
| `bufio` | [#489](https://github.com/marsolab/runlang/issues/489) |
| `cli` | [#490](https://github.com/marsolab/runlang/issues/490) |
| `compress/flate` | [#491](https://github.com/marsolab/runlang/issues/491) Decode streaming DEFLATE blocks and report corrupt input<br>[#492](https://github.com/marsolab/runlang/issues/492) Encode DEFLATE streams and implement writer flush |
| `compress/gzip` | [#493](https://github.com/marsolab/runlang/issues/493) |
| `compress/zlib` | [#494](https://github.com/marsolab/runlang/issues/494) |
| `compress/zstd` | [#517](https://github.com/marsolab/runlang/issues/517) Decode Zstandard frames and validate compressed blocks<br>[#518](https://github.com/marsolab/runlang/issues/518) Emit interoperable Zstandard frames and support streaming writes |
| `context` | [#474](https://github.com/marsolab/runlang/issues/474) |
| `crypto` | [#104](https://github.com/marsolab/runlang/issues/104) |
| `crypto/aes` | [#113](https://github.com/marsolab/runlang/issues/113) |
| `crypto/argon2` | [#124](https://github.com/marsolab/runlang/issues/124) |
| `crypto/blake2b` | [#110](https://github.com/marsolab/runlang/issues/110) |
| `crypto/blake3` | [#111](https://github.com/marsolab/runlang/issues/111) |
| `crypto/chacha20poly1305` | [#495](https://github.com/marsolab/runlang/issues/495) |
| `crypto/cipher` | [#496](https://github.com/marsolab/runlang/issues/496) |
| `crypto/ecdh` | [#120](https://github.com/marsolab/runlang/issues/120) |
| `crypto/ecdsa` | [#497](https://github.com/marsolab/runlang/issues/497) |
| `crypto/ed25519` | [#262](https://github.com/marsolab/runlang/issues/262) |
| `crypto/hkdf` | [#263](https://github.com/marsolab/runlang/issues/263) |
| `crypto/jwk` | [#519](https://github.com/marsolab/runlang/issues/519) |
| `crypto/jwt` | [#498](https://github.com/marsolab/runlang/issues/498) |
| `crypto/md5` | [#131](https://github.com/marsolab/runlang/issues/131) |
| `crypto/pbkdf2` | [#123](https://github.com/marsolab/runlang/issues/123) |
| `crypto/rsa` | [#499](https://github.com/marsolab/runlang/issues/499) |
| `crypto/scrypt` | [#500](https://github.com/marsolab/runlang/issues/500) |
| `crypto/sha1` | [#130](https://github.com/marsolab/runlang/issues/130) |
| `crypto/sha256` | [#107](https://github.com/marsolab/runlang/issues/107) |
| `crypto/sha3` | [#109](https://github.com/marsolab/runlang/issues/109) |
| `crypto/sha512` | [#108](https://github.com/marsolab/runlang/issues/108) |
| `crypto/tls` | [#501](https://github.com/marsolab/runlang/issues/501) |
| `crypto/x25519` | [#118](https://github.com/marsolab/runlang/issues/118) |
| `crypto/x509` | [#502](https://github.com/marsolab/runlang/issues/502) |
| `debug` | [#520](https://github.com/marsolab/runlang/issues/520) |
| `embed` | [#521](https://github.com/marsolab/runlang/issues/521) |
| `encoding/base64` | [#475](https://github.com/marsolab/runlang/issues/475) |
| `encoding/csv` | [#503](https://github.com/marsolab/runlang/issues/503) |
| `encoding/hex` | [#504](https://github.com/marsolab/runlang/issues/504) |
| `encoding/json` | [#476](https://github.com/marsolab/runlang/issues/476) Validate JSON syntax and implement dynamic value access<br>[#477](https://github.com/marsolab/runlang/issues/477) Implement deterministic encoding and streaming output<br>[#478](https://github.com/marsolab/runlang/issues/478) Decode into typed values and consume one stream value at a time |
| `encoding/proto` | [#522](https://github.com/marsolab/runlang/issues/522) |
| `encoding/toml` | [#523](https://github.com/marsolab/runlang/issues/523) Parse TOML manifests into a dynamic value tree<br>[#524](https://github.com/marsolab/runlang/issues/524) Encode TOML and decode typed values |
| `encoding/xml` | [#525](https://github.com/marsolab/runlang/issues/525) Handle XML namespaces, entities and token streams<br>[#526](https://github.com/marsolab/runlang/issues/526) Marshal and unmarshal structured XML values |
| `encoding/yaml` | [#527](https://github.com/marsolab/runlang/issues/527) Parse YAML documents and expose dynamic values<br>[#528](https://github.com/marsolab/runlang/issues/528) Implement YAML output and typed streaming APIs |
| `errors` | [#479](https://github.com/marsolab/runlang/issues/479) |
| `flag` | [#505](https://github.com/marsolab/runlang/issues/505) |
| `fmt` | [#232](https://github.com/marsolab/runlang/issues/232) |
| `hash` | [#174](https://github.com/marsolab/runlang/issues/174) |
| `hash/crc32` | [#506](https://github.com/marsolab/runlang/issues/506) |
| `hash/fnv` | [#529](https://github.com/marsolab/runlang/issues/529) |
| `html` | [#530](https://github.com/marsolab/runlang/issues/530) |
| `io` | [#480](https://github.com/marsolab/runlang/issues/480) |
| `io/fs` | [#531](https://github.com/marsolab/runlang/issues/531) |
| `iter` | [#532](https://github.com/marsolab/runlang/issues/532) |
| `log` | [#507](https://github.com/marsolab/runlang/issues/507) |
| `math` | [#481](https://github.com/marsolab/runlang/issues/481) |
| `math/rand` | [#533](https://github.com/marsolab/runlang/issues/533) |
| `metrics` | [#534](https://github.com/marsolab/runlang/issues/534) |
| `mime` | [#535](https://github.com/marsolab/runlang/issues/535) |
| `net` | [#482](https://github.com/marsolab/runlang/issues/482) Parse and format IPv4 and IPv6 addresses<br>[#483](https://github.com/marsolab/runlang/issues/483) Complete listeners, UDP, Unix sockets and deadlines<br>[#484](https://github.com/marsolab/runlang/issues/484) Implement resolver methods and address lookups |
| `net/grpc` | [#536](https://github.com/marsolab/runlang/issues/536) |
| `net/http` | [#508](https://github.com/marsolab/runlang/issues/508) Implement headers, cookies and form handling<br>[#509](https://github.com/marsolab/runlang/issues/509) Implement HTTP/1.1 message parsing and body framing<br>[#510](https://github.com/marsolab/runlang/issues/510) Implement transport, redirects and connection reuse<br>[#511](https://github.com/marsolab/runlang/issues/511) Implement the HTTP server, routing and middleware |
| `net/http2` | [#537](https://github.com/marsolab/runlang/issues/537) |
| `os/signal` | [#512](https://github.com/marsolab/runlang/issues/512) |
| `path` | [#538](https://github.com/marsolab/runlang/issues/538) |
| `regex` | [#539](https://github.com/marsolab/runlang/issues/539) |
| `strconv` | [#485](https://github.com/marsolab/runlang/issues/485) |
| `testing` | [#486](https://github.com/marsolab/runlang/issues/486) Execute test blocks, benchmarks and fuzz cases and report failures<br>[#487](https://github.com/marsolab/runlang/issues/487) Evaluate every assertion operator and report failed comparisons |
| `text/template` | [#540](https://github.com/marsolab/runlang/issues/540) |
| `time` | [#513](https://github.com/marsolab/runlang/issues/513) |
| `unicode` | [#514](https://github.com/marsolab/runlang/issues/514) |
| `unsafe` | [#542](https://github.com/marsolab/runlang/issues/542) |
| `unsafe/memory` | [#541](https://github.com/marsolab/runlang/issues/541) |
| `url` | [#515](https://github.com/marsolab/runlang/issues/515) |
