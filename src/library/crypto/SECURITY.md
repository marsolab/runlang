# Crypto implementation notes

The machine-code observations below describe earlier macOS arm64 builds.
They do not certify a release candidate or a different compiler. Passing
functional tests and interoperability vectors gives no timing guarantee.

## Signing messages and digests

The RSA and ECDSA implementations of `crypto.Signer.sign` hash their input
once. RSA uses PSS with SHA-256 and a 32-byte salt. ECDSA uses SHA-256 for
P-256, SHA-384 for P-384 and SHA-512 for P-521, with DER output. Callers with an existing
digest should use `signPSS`, `signPKCS1v15` or `signASN1`. The root
`crypto.sign` and `crypto.verify` convenience functions use Ed25519.

## Certificate verification

Use `Certificate.verify` after parsing. Parsing alone establishes no trust.
A nonempty DNS name or IP address requires a matching SAN. An empty name
checks a chain without establishing host identity. Explicit roots replace
the system pool. A missing configured store fails closed. Files are limited
to 32 MiB, individual certificates to 1 MiB, chains to ten certificates
and issuer searches to 100 candidates. The system pool is cached by the
values of SSL_CERT_FILE and SSL_CERT_DIR. Restart after rotating a file at
the same path. Only strict DER and positive nonzero serials are accepted.
Revocation and certificate policy processing are outside this validator.
OCSP, CRL, AIA and policy extensions are metadata. No URLs are fetched.

## TLS profile

TLS 1.2 uses ECDHE and extended master secret. TLS 1.3 verifies the
CertificateVerify transcript and both versions require Finished before
publishing a connection. The supported AEADs are AES-GCM and
ChaCha20-Poly1305. See `tests/e2e/stdlib/tls_interop.py` for independent
loopback peers, protocol errors and trust failures. Session tickets are
discarded. Client authentication, early data, resumption, renegotiation
and static RSA exchange are not implemented. A caller that enables
`insecureSkipVerify` loses identity and trust checks.

Only use authenticated peer names and trusted certificate stores in
production. Private key files must be unencrypted and protected by the
host. The implementation makes no guarantee of erasing every copy of key
material. Interoperability tests do not provide an independent security
review.

## Curve25519, ChaCha20-Poly1305, Argon2 and JWT

Native RFC vectors test interoperability. For the packages in this section
**constant-time machine code has not been verified.** Run performs checked slice access, allocation, lifetime
tracking and interface dispatch. There is no guarantee of secret erasure.
The timings from the test drivers measure throughput only.

- X25519 uses the 255-step Montgomery ladder with masked swaps. Ed25519
  computes both point candidates for every scalar bit and selects with
  masked swaps. Scalar reduction runs a fixed number of steps for a given
  input width. Point decoding and verification branch on public inputs.
  Verification requires canonical encodings, S below L, a nonidentity
  prime-order public key and the exact group equation.
- ChaCha20 uses fixed rounds. Poly1305 uses fixed carry passes and masked
  arithmetic for final reduction. Opening checks all 16 tag bytes before
  decrypting. Never reuse a nonce with a key. The root encryption wrapper
  prepends a random 24-byte XChaCha20 nonce.
- Argon2i uses data-independent indexing. Argon2d indexes memory using
  intermediate data. Argon2id switches to data-dependent indexing after the
  first two slices of pass zero. Lanes run sequentially. Bound memory and
  iteration counts before accepting parameters from an external source.
- Key generation and root nonces use `crypto/rand` through `os.fillRandom`.
  The runtime loops over `runHostEntropy` and propagates errors. Desktop
  macOS uses `getentropy`.
- JWT byte keys select HS256/384/512 and must be at least the digest length.
  Use distinct keys per algorithm and check the expected algorithm, issuer,
  audience and required claims before authorizing a request. The typed key
  API checks the concrete key type for Ed25519, ES256 (P-256), ES384
  (P-384) and RS256/384/512 (RSA modulus of at least 2048 bits).
  JWS ECDSA signatures carry two fixed-width unsigned integers.
  Verified parsing checks expiry and not-before. Unverified parsing makes
  no authenticity claim. The parser rejects duplicate object names,
  unsupported critical headers and padded or noncanonical base64url.
  Numeric dates accept up to 18 whole digits and nine fractional digits,
  without exponent notation. The zero Time denotes an omitted claim when
  signing. Explicit `exp: 0` in a received token is expired.

From the repository root, use `python3 tests/e2e/crypto_findings.py --required` for the native gate.
The P-256 and P-384 ECDH, ECDSA and RSA vectors run in
`tests/e2e/test_stdlib_checks.py`.

## ECDSA, ECDH and RSA: side channels

`crypto/ecdsa`, `crypto/ecdh` (P-256 and P-384) and `crypto/rsa` use the
internal packages `crypto/internal/bigmod` and `crypto/internal/nistec`. These
two packages are listed in `packages.txt` so that the standard library can
import them. The catalog has no visibility rule for internal packages, so they
can be imported, but they are not public API and may change.

These are the measures in the source. Each claim states how it was checked.

**Constant-time in secret values in the Run source.** These routines contain
no branches, loop bounds or slice indices that depend on limb or scalar
values. Only the public limb count and input lengths affect them.

- bigmod: `montMul` (CIOS unrolled for 4 and 6 limbs, product scanning
  otherwise), `add` and `sub` (unrolled for 4 and 6 limbs), the conditional final subtraction, `reduceBytes`,
  `reduceBytesBy`, `lookup` (scans the whole table), `expMont` and `exp`
  (fixed 4-bit windows), `inversePrime` (Fermat), and the masks
  (`eqMask`, `isZeroMask`, `equalMask`, `lessThanMask`).
- nistec: complete point addition and doubling (Renes, Costello and Batina
  2016, Algorithms 4 and 6, with no special cases for the identity or equal
  inputs), `scalarMult` (fixed 4-bit windows, whole-table scan per window), and
  the on-curve check.
- ECDSA signing computes k·G, k⁻¹ and s with these routines. ECDH and RSA
  private operations do the same: RSA computes dP, dQ and q⁻¹ mod p, and both
  CRT exponentiations. OAEP decryption checks the padding with masks and has a
  single error for every failure.

**Historical macOS arm64 observations.** The
unrolled 4- and 6-limb `montMul` contains no conditional branch except the
stack probe in the prologue. The unrolled 4- and 6-limb `add` and `sub`,
`carry` and `borrow` contain none at all. `condSub` and `lookup` branch
only on loop counters compared with the public limb or table count. The
ECDSA/ECDH/RSA vectors were run with this code; see
`tests/e2e/stdlib/crypto_vectors.md`.

**Not constant-time, by design or by limitation.**

- Slice reads and writes go through runtime helpers that check bounds and
  generations. Loops call the scheduler poll. Allocation is on the general
  allocator. These depend on lengths and indices, not on secret values, but
  have not been measured for timing leakage.
- RSA key generation: trial division uses hardware division, which can take
  variable time. `natGcd` (binary GCD), the computation of d and
  Miller-Rabin's early exits all branch on values derived from the candidate
  primes. Rejected candidates are discarded, but the accepted primes go
  through the same code.
- Rejection sampling of ECDSA/ECDH scalars and RFC 6979 candidates reveals
  only how many candidates were rejected.
- Verification and public-key operations (ECDSA verify, RSA verify and
  encrypt) handle public data and may return early. The RSA public exponent
  uses square-and-multiply that depends on e.
- Nothing has been checked on other targets or with other code generators
  (x86-64, the C export). Constant-time hardware multiplication (`MUL`,
  `UMULH`) is assumed. No statistical timing tests (for example dudect) or
  power or electromagnetic analysis were done.

**Other properties.**

- ECDSA nonces are deterministic (RFC 6979), which removes the dependence on
  the random number generator for signing. There is no hedging with extra
  entropy, so fault attacks on deterministic signing are not mitigated.
- RSA private operations re-encrypt the result with e before returning it.
  This detects CRT faults and inconsistent keys. There is no message
  blinding; the exponentiation is constant-time instead.
- Keys, OAEP seeds and PSS salts come from `crypto/rand`. It calls
  `os.fillRandom`, which `src/runtime/posix.run` implements with `getrandom`
  on Linux, `getentropy` on macOS and `arc4random_buf` on iOS. Secret buffers
  are not zeroed after use.
- RSA key generation follows FIPS 186-5 Appendix A.1.3 and B.3.3: top two
  bits set, gcd(p - 1, e) = 1 for e = 65537, |p - q| > 2^(nlen/2 - 100),
  d = e⁻¹ mod lcm(p - 1, q - 1) with d > 2^(nlen/2). Miller-Rabin rounds
  follow Table B.1 (M-R only): 5 rounds for 1024-bit primes and 4 for 1536
  and 2048-bit primes. Smaller primes get 8 rounds. Sizes from 1024 to 16384
  bits are accepted. FIPS 186-5 requires at least 2048.

## AES, the cipher modes and the hash functions

**AES** (`crypto/aes`) has no secret-indexed tables. SubBytes uses the
Boyar-Peralta S-box circuit (AND, XOR and NOT only) on the 16 state bytes
transposed into eight bit planes. The inverse S-box applies the inverse
affine map before and after the same circuit. ShiftRows and MixColumns
work on packed column words with masks, shifts and a multiplication by the
constant 0x1b. The key schedule uses the same circuit for SubWord. The core
is generated by `aes/gen_aes.py`, which checks the circuit against the
S-box computed from GF(2^8) inversion.

**GCM** (`crypto/cipher`) computes GHASH bit by bit with masks instead of
branches or tables (SP 800-38D, Algorithm 1). `open` computes the tag and
compares all 16 bytes before it decides, and decrypts only after the tag
matches. GCM recomputes H = AES_K(0) on every call because the GCM record
has no field for it. CTR, CBC, CFB and OFB only XOR and call the block
cipher. Counter increments use carries, not data-dependent branches.

**Historical macOS arm64 observations.**
The AES block encryption and decryption bodies and `subWord` have no
conditional branch except the stack probe and the round loop counter. The
GHASH multiplication branches only on its public loop counter (`i < 64`
and the loop exit).

**Not constant-time, or not checked.**

- The same runtime caveats as above: slice reads and writes, loop polls and
  allocation go through runtime helpers that have not been measured.
- Round keys are read from a slice by round number, which is public.
- The tag comparison is constant-time, but `open` returns early on a
  wrong nonce length or a ciphertext shorter than the tag, which depend
  only on public lengths.
- SHA-1, MD5, SHA-2, SHA-3 and SHAKE process every block with the same
  operations; round selection branches on the round counter only. Their
  machine code was not audited.
- Nothing was checked on x86-64 or in the C export, and there are no
  statistical timing tests.

**Other properties.** SHA-1 and MD5 are implemented for compatibility only
(FIPS 180-4, RFC 1321); both are broken for collision resistance. `seal`
with a nonce of the wrong length returns `dst` unchanged, because its
signature cannot report an error. Writing to a SHAKE hash after the first
`read` returns an error.
