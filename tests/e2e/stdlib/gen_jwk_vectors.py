"""Generate disposable JWK and JWS test vectors with Python cryptography.

All private values in the output are public test data. Do not use them
outside of these tests. Only the JSON file is needed to run the suite.
"""
import base64
import json
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa, utils, x25519


def encode(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def integer(value, size=None):
    return encode(value.to_bytes(size or (value.bit_length() + 7) // 8, "big"))


def compact(obj):
    return json.dumps(obj, separators=(",", ":")).encode()


def generate():
    keys = []
    for family in ("RSA", "P-256", "P-384", "P-521", "Ed25519", "X25519"):
        alg = None
        if family == "RSA":
            private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            a = private.private_numbers()
            public = dict(kty="RSA", n=integer(a.public_numbers.n), e=integer(a.public_numbers.e))
            secret = dict(d=integer(a.d), p=integer(a.p), q=integer(a.q), dp=integer(a.dmp1),
                          dq=integer(a.dmq1), qi=integer(a.iqmp))
            alg = "RS256"
        elif family.startswith("P-"):
            curve = {"P-256": ec.SECP256R1(), "P-384": ec.SECP384R1(), "P-521": ec.SECP521R1()}[family]
            width = (curve.key_size + 7) // 8
            private = ec.derive_private_key(123456789, curve)
            point = private.public_key().public_numbers()
            public = dict(kty="EC", crv=family, x=integer(point.x, width), y=integer(point.y, width))
            secret = dict(d=integer(private.private_numbers().private_value, width))
            alg = {"P-256": "ES256", "P-384": "ES384"}.get(family)
        else:
            if family == "Ed25519":
                # RFC 8037, Appendix A.
                private = ed25519.Ed25519PrivateKey.from_private_bytes(bytes.fromhex(
                    "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"))
                alg = "EdDSA"
            else:
                private = x25519.X25519PrivateKey.from_private_bytes(bytes(range(32)))
            public = dict(kty="OKP", crv=family, x=encode(private.public_key().public_bytes_raw()))
            secret = dict(d=encode(private.private_bytes_raw()))
        kid = family + '/test"雪'
        entry = {"public": dict(public, kid=kid), "private": dict(public, **secret, kid=kid)}
        if alg:
            message = (encode(compact(dict(alg=alg, typ="JWT"))) + "." +
                       encode(compact(dict(sub="fixture", exp=4102444800)))).encode()
            if family == "RSA":
                sig = private.sign(message, padding.PKCS1v15(), hashes.SHA256())
            elif family == "Ed25519":
                sig = private.sign(message)
            else:
                digest = hashes.SHA256() if width == 32 else hashes.SHA384()
                pair = utils.decode_dss_signature(private.sign(message, ec.ECDSA(digest)))
                sig = b"".join(n.to_bytes(width, "big") for n in pair)
            entry["jws"] = message.decode() + "." + encode(sig)
        keys.append(entry)
    return keys


if __name__ == "__main__":
    Path(__file__).with_name("jwk_vectors.json").write_text(json.dumps(generate(), indent=2) + "\n")
