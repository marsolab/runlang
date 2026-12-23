"""Native conformance probes for incomplete algorithms, separate from the build gate.

Run python3 tests/e2e/crypto_findings.py. Any mismatch, crash or build
failure exits nonzero. Move passing cases into test_stdlib_checks.py.
"""
import subprocess

from test_stdlib_checks import crypto_case


ALICE = "8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a"
CASES = {
    "argon2": ["0d640df58d78766c08c037a34a8b53c9d01ef0452d75b65eb52520e96b01e659"],
    # crypto/ecdh delegates X25519 to crypto/x25519 (RFC 7748 section 6.1).
    "ecdh": ("ecdh_x25519", [ALICE, "4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742"]),
    "ed25519": [
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
    ],
    "x25519": [ALICE],
}


def main():
    failures = 0
    for package, expected in CASES.items():
        fixture = None
        if isinstance(expected, tuple):
            fixture, expected = expected
        try:
            actual = crypto_case(package, fixture)
        except (AssertionError, subprocess.TimeoutExpired) as exc:
            print(f"FAIL {package} expected {expected}, got {exc}")
        else:
            if actual == expected:
                print(f"PASS {package}")
                continue
            print(f"FAIL {package} expected {expected}, got {actual}")
        failures += 1
    print(f"{len(CASES) - failures} passed, {failures} failed")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
