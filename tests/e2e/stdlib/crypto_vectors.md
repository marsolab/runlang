# Native crypto fixtures

Run `python3 tests/e2e/test_stdlib_checks.py StdlibChecks.test_native_crypto_vectors StdlibChecks.test_native_crypto_wrappers`
after building the compiler. The drivers use an empty search path and
`--no-dce`. The expected values are local so the tests work offline.

Each JSON row gives the case, the API coverage and the expected hex digest
in driver order. `once` exercises a single call, `stream` compares one write
with a reset followed by 61-byte writes, and `both` also exercises the
fixed-array one-shot API. The incremental path calls `sum` during the
stream and checks a prepended byte in the final result.

- The SHA-2 cases cover the empty [CAVP byte messages](https://csrc.nist.gov/projects/cryptographic-algorithm-validation-program/secure-hashing),
  [RFC 6234 §8.5](https://www.rfc-editor.org/rfc/rfc6234#section-8.5)
  and the same messages across all six variants. Additional combinations,
  including SHA-512/224 and SHA-512/256, use OpenSSL 3 digests.
- BLAKE2b includes [RFC 7693 Appendix A](https://www.rfc-editor.org/rfc/rfc7693#appendix-A),
  [keyed known answers](https://github.com/BLAKE2/BLAKE2/blob/master/testvectors/blake2-kat.json)
  and Python hashlib comparisons with the same repeating input as BLAKE3.
- The [official BLAKE3 cases](https://github.com/BLAKE3-team/BLAKE3/blob/master/test_vectors/test_vectors.json)
  use bytes modulo 251, the supplied key and context, and the first 32 bytes
  of all three outputs. Run exposes a fixed 32-byte digest.
- [RFC 5869 Appendix A.1](https://www.rfc-editor.org/rfc/rfc5869#appendix-A.1)
  checks HKDF extraction and both direct and streaming expansion.
- [RFC 7914 §§11–12](https://www.rfc-editor.org/rfc/rfc7914#section-11)
  supplies both PBKDF2-HMAC-SHA256 cases and the first three scrypt cases.
  Python hashlib supplies a PBKDF2-HMAC-SHA512 case with a long password
  and a partial final block. Run's SHA-1 compression is still incomplete.

Run `python3 tests/e2e/crypto_findings.py` separately for algorithms that
still fail conformance. It exits nonzero on mismatches and runtime errors.
Its package-local drivers can exercise internal operations such as Argon2id
with secret and associated data and the RSA public operation.
