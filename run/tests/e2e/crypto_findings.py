"""Native RFC conformance probes. Run without options for every package.

The stdlib gate requires the passing cases with --required. All mismatches,
crashes and build failures in the selected cases exit nonzero.
"""
import argparse
import base64
import hmac
import json
import subprocess

from test_stdlib_checks import FIXTURES, crypto_case


def jwt_answers():
    # RFC 7515 Appendix A.1 and RFC 8037 Appendix A.4. Independently
    # serialize and authenticate the additional three round-trip cases.
    key = base64.urlsafe_b64decode(
        "AyM1SysPpbyDfgZld3umj1qzKObwVMkoqQ-EstJQLr_T-1qS0gZH75aKtMN3Yj0iPS4hcgUuTwjAzZr1Z9CAow==")
    expected = ["dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk",
                "joe 1300819380 false true", "JwtError.expiredToken"]

    def segment(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=")

    payload = (br'{"iss":"issuer","sub":"a\"b","aud":["run","cli"],"exp":4102444800,'
               br'"nbf":1,"iat":42.123000000,"jti":"123"}')
    for bits in (256, 384, 512):
        header = ('{"alg":"HS%d","typ":"JWT"}' % bits).encode()
        message = segment(header) + b"." + segment(payload)
        mac = hmac.digest(key, message, f"sha{bits}")
        expected.extend([(message + b"." + segment(mac)).decode(), 'true a"b cli 42123000000'])
    expected.extend(["hgyY0il_MGCjP0JzlnLWG1PPOt7-09PGcvMg3AIbQR6dWbhijcNR4ki4iylGjg5BhVsPt9g7sVvpAr_MuM0KAg true",
                     "EdDSA true"])
    return expected


ALICE = "8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a"
SHARED = "4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742"
CASES = {
    # RFC 9106 sections 5.1-5.3.
    "argon2": [
        "512b391b6f1162975371d30919734294f868e3be3984f3c1a13a4db9fabe4acb",
        "c814d9d1dc7f37aa13f0d77f2494bda1c8de6b016dd388d29952a4c4672b6ce8",
        "0d640df58d78766c08c037a34a8b53c9d01ef0452d75b65eb52520e96b01e659"],
    # crypto/ecdh delegates X25519 to crypto/x25519 (RFC 7748 section 6.1).
    # The P-256/P-384 ECDH, ECDSA and RSA vectors run in test_stdlib_checks.py.
    "ecdh": ("ecdh_x25519", [ALICE, SHARED]),
    "ed25519": json.loads((FIXTURES / "ed25519.json").read_text()),
    "chacha20poly1305": json.loads((FIXTURES / "chacha20poly1305.json").read_text()),
    "jwt": jwt_answers(),
    # OpenSSL Argon2id, non-aligned memory, second address block, 33-byte tag.
    "crypto_client": ["wrappers ok", "20fa6b8b540463bbed86a99d8412b7866e6c9f0fbee8b638bd2d3f475b6eab1bde"],
    # RFC 7748 sections 5.2 and 6.1.
    "x25519": [
        "422c8e7a6227d7bca1350b3e2bb7279f7897b87bb6854b783c60e80311ae3079",
        "684cf59ba83309552800ef566f2f4d3c1c3887c49360e3875f2eb94d99532c51",
        ALICE, "de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f",
        SHARED, SHARED,
    ],
}

# Cases that are known to fail and stay out of the --required CI set.
PENDING = ()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--required", action="store_true", help="run only the CI conformance set")
    args = parser.parse_args()
    cases = CASES.copy()
    if args.required:
        for pending in PENDING:
            del cases[pending]
    failures = 0
    for package, expected in cases.items():
        fixture = None
        if isinstance(expected, tuple):
            fixture, expected = expected
        try:
            actual = []
            for line in crypto_case(package, fixture):
                if line.startswith("ns/op "):
                    print(package, line, flush=True)
                else:
                    actual.append(line)
        except (AssertionError, subprocess.TimeoutExpired) as exc:
            print(f"FAIL {package} expected {expected}, got {exc}")
        else:
            if actual == expected:
                print(f"PASS {package} ({len(actual)} comparisons)", flush=True)
                continue
            print(f"FAIL {package} expected {expected}, got {actual}")
        failures += 1
    print(f"{len(cases) - failures} passed, {failures} failed")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
