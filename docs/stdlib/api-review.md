# Review of public API source warnings

The audit flags constant results, empty bodies, unused arguments and words
such as “pending”. Keep the original diagnostics in the machine report.
This table explains each flagged implementation and names a required test
in [the contract registry](../../tests/e2e/stdlib/contracts.json).

The audit tests compare these rows with the current source and registry.
A new warning needs review. A stale row fails the same check. Entries here
do not affect compilation, execution, trace results or release thresholds.

| Package | Functions and methods | Required scenario | Reason |
| --- | --- | --- | --- |
| `bufio` | `scanBytes` | `test_bufio` | The byte splitter advances one byte whenever data exists. EOF cannot split a byte and empty input consumes nothing. |
| `crypto/aes` | `Block.blockSize` | `test_native_symmetric_vectors` | Every supported key length uses a 16-byte block. |
| `crypto/blake2b` | `Digest.blockSize` | `test_native_crypto_vectors` | All configured digest lengths use 128-byte blocks. |
| `crypto/blake3` | `Digest.blockSize`, `Digest.size`, `Digest.write` | `test_native_crypto_vectors` | The digest and block sizes are 32 and 64 bytes. The incremental writer retains a pending chunk and subtree values for the final block. |
| `crypto/chacha20poly1305` | `AEAD.overhead` | `test_public_aead` | Sealing adds a fixed 16-byte authentication tag. |
| `crypto/md5` | `Digest.blockSize`, `Digest.size` | `test_native_symmetric_vectors` | The digest has 16 bytes and the block has 64. |
| `crypto/sha1` | `Digest.blockSize`, `Digest.size` | `test_native_symmetric_vectors` | The digest has 20 bytes and the block has 64. |
| `crypto/sha256` | `Digest.blockSize` | `test_native_crypto_vectors` | SHA-224 and SHA-256 both use 64-byte blocks. |
| `crypto/sha512` | `Digest.blockSize` | `test_native_crypto_vectors` | Every supported SHA-512 variant uses 128-byte blocks. |
| `debug` | `todo` | `test_debug` | The documented operation deliberately panics with the caller’s message. A subprocess checks the failure. |
| `embed` | `EmbedFile.close`, `EmbedFileInfo.modTime` | `test_embed` | An embedded file borrows immutable program data. Closing it releases no external resource and can be repeated. Archives store no filesystem timestamp, so the reported time is zero. |
| `encoding/csv` | `Writer.flush`, `Writer.write`, `newWriter` | `test_csv` | The pending buffer holds serialized records. Flush advances through partial writes and propagates errors. |
| `encoding/xml` | `Encoder.encode` | `test_xml` | The pending stack orders nested values and closing tags for iterative encoding. |
| `encoding/yaml` | `newDecoder` | `test_yaml` | The streaming decoder saves a pending line when it encounters the start of another document. |
| `hash` | `Fnv128.blockSize`, `Fnv128.size`, `Fnv32.blockSize`, `Fnv32.size`, `Fnv64.blockSize`, `Fnv64.size` | `test_fnv` | The three FNV widths produce 4, 8 and 16 bytes. Each accepts single-byte increments. |
| `hash` | `Xxhash64.blockSize`, `Xxhash64.size` | `test_xxhash64` | XXH64 has an 8-byte result and a 32-byte stripe. |
| `hash/crc32` | `Digest.blockSize`, `Digest.size` | `test_crc32` | All CRC tables use a 4-byte checksum and a one-byte block. |
| `net` | `Ip.network`, `TcpAddr.network`, `UdpAddr.network` | `test_ip` | Each address type supplies its protocol name independent of the address value (ip, tcp or udp). |
| `net` | `Resolver.lookupAddr`, `Resolver.lookupPort` | `test_net_dns` | Port resolution checks numeric bounds and the local service tables independently of DNS settings. Reverse resolution uses the hosts file and PTR queries and reports an explicit error on targets without DNS records. |
| `net` | `resolveUnixAddr` | `test_sockets` | The resolver accepts unix, unixgram and unixpacket. Other network names cause an error. |
| `net/grpc` | `ClientConn.close` | `test_grpc` | Closing a channel cancels a pending connection attempt, detaches the active session under the lock and closes it outside the lock. |
| `net/http` | `ResponseWriter.header`, `ResponseWriter.setCookie`, `ResponseWriter.setHeader`, `ResponseWriter.writeHeader`, `Server.shutdown`, `errorResponse` | `test_http_server` | The writer accumulates pending header fields and takes a snapshot for the response. Shutdown waits for registered callbacks and active peers. |
| `testing` | `T.all`, `T.any`, `T.approx`, `T.between`, `T.contains`, `T.containsAll`, `T.containsAny`, `T.eq`, `T.gt`, `T.gte`, `T.hasCap`, `T.hasLen`, `T.hasPrefix`, `T.hasSuffix`, `T.isEmpty`, `T.isErr`, `T.isFalse`, `T.isNil`, `T.isOk`, `T.isTrue`, `T.lt`, `T.lte`, `T.matches`, `T.ne`, `T.none`, `T.not`, `T.notEmpty`, `T.notNil`, `T.typeOf` | `test_testing_operators` | Operator factories capture the predicate, operands and nested operators. They do not use test state until the assertion evaluates them. |
