# Crypto implementation notes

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

**Checked in the generated machine code (macOS arm64, this compiler).** The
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
