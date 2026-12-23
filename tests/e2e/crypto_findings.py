"""Native conformance probes for incomplete algorithms, separate from the build gate.

Run python3 tests/e2e/crypto_findings.py. Any mismatch, crash or build
failure exits nonzero. Move passing cases into test_stdlib_checks.py.
"""
import hashlib
import subprocess

from test_stdlib_checks import crypto_case


def rs256_message():
    # Expected EMSA-PKCS1-v1_5 block, RFC 8017 section 9.2, for RFC 7515 A.2.
    message = (b"eyJhbGciOiJSUzI1NiJ9."
               b"eyJpc3MiOiJqb2UiLA0KICJleHAiOjEzMDA4MTkzODAsDQogImh0dHA6Ly9leGFt"
               b"cGxlLmNvbS9pc19yb290Ijp0cnVlfQ")
    info = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(message).digest()
    return (b"\x00\x01" + b"\xff" * (256 - len(info) - 3) + b"\x00" + info).hex()


ALICE = "8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a"
CASES = {
    "argon2": ["0d640df58d78766c08c037a34a8b53c9d01ef0452d75b65eb52520e96b01e659"],
    "ecdh": [ALICE],
    "ecdsa": [
        "60fed4ba255a9d31c961eb74c6356d68c049b8923b61fa6ce669622e60f29fb6",
        "7903fe1008b8bc99a41ae9e95628bc64f2f1b20c2d7e9f5177a3c294d4462299",
    ],
    "ed25519": [
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
    ],
    "rsa": [rs256_message()],
    "x25519": [ALICE],
}


def main():
    failures = 0
    for package, expected in CASES.items():
        try:
            actual = crypto_case(package)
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
