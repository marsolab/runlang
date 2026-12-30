"""Generate public, disposable certificate vectors. Requires cryptography >= 45.
The CI verifier consumes the JSON only and never needs private key files.
"""
import base64
import ipaddress
import json
from datetime import datetime, timezone
from pathlib import Path

from cryptography import x509 as x
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from cryptography.x509.oid import AuthorityInformationAccessOID as Access
from cryptography.x509.oid import ExtendedKeyUsageOID as Usage
from cryptography.x509.oid import NameOID as Name


certificates = {}
keys = {}


def create(label, issuer=None, *, common=None, ca=False, depth=None, kind="ec", names=None,
           usage=None, critical=False, constraints=None, sign=True, start=2020, end=2060,
           digest=None, pss=False, aux=False):
    if kind == "ec":
        key = ec.generate_private_key(ec.SECP256R1())
    elif kind == "p384":
        key = ec.generate_private_key(ec.SECP384R1())
    elif kind == "p521":
        key = ec.generate_private_key(ec.SECP521R1())
    elif kind == "ed":
        key = ed25519.Ed25519PrivateKey.generate()
    else:
        key = rsa.generate_private_key(65537, int(kind))
    keys[label] = key
    name = x.Name([x.NameAttribute(Name.COUNTRY_NAME, "GB"),
                   x.NameAttribute(Name.ORGANIZATION_NAME, "Run tests"),
                   x.NameAttribute(Name.ORGANIZATIONAL_UNIT_NAME, "Interoperability"),
                   x.NameAttribute(Name.COMMON_NAME, common or label)])
    parent = certificates[issuer].subject if issuer else name
    signer = keys[issuer] if issuer else key
    builder = (x.CertificateBuilder().subject_name(name).issuer_name(parent)
               .public_key(key.public_key()).serial_number(len(keys))
               .not_valid_before(datetime(start, 1, 1, tzinfo=timezone.utc))
               .not_valid_after(datetime(end, 1, 1, tzinfo=timezone.utc))
               .add_extension(x.BasicConstraints(ca, depth), critical=True)
               .add_extension(x.KeyUsage(True, False, not ca, False, False, ca and sign, ca, False, False), True)
               .add_extension(x.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
               .add_extension(x.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()), False))
    if usage is not None:
        builder = builder.add_extension(x.ExtendedKeyUsage(usage), False)
    if names:
        builder = builder.add_extension(x.SubjectAlternativeName(names), False)
    if critical:
        builder = builder.add_extension(x.UnrecognizedExtension(x.ObjectIdentifier("1.2.3.4.5"), b"\x05\x00"), True)
    if constraints:
        builder = builder.add_extension(constraints, True)
    if aux:
        builder = (builder.add_extension(x.CertificatePolicies([
                       x.PolicyInformation(x.ObjectIdentifier("1.2.3.4"), None)]), False)
                   .add_extension(x.AuthorityInformationAccess([
                       x.AccessDescription(Access.OCSP, x.UniformResourceIdentifier("http://ocsp.test")),
                       x.AccessDescription(Access.CA_ISSUERS, x.UniformResourceIdentifier("http://ca.test"))]), False)
                   .add_extension(x.CRLDistributionPoints([x.DistributionPoint(
                       [x.UniformResourceIdentifier("http://crl.test")], None, None, None)]), False))
    algorithm = digest or hashes.SHA256()
    if isinstance(signer, ed25519.Ed25519PrivateKey):
        algorithm = None
    params = {}
    if pss:
        params["rsa_padding"] = padding.PSS(padding.MGF1(algorithm), algorithm.digest_size)
    certificates[label] = builder.sign(signer, algorithm, **params)


def generate():
    dns = x.DNSName("api.example.test")
    names = [dns, x.DNSName("*.dev.example.test"), x.IPAddress(ipaddress.ip_address("127.0.0.1")),
             x.IPAddress(ipaddress.ip_address("2001:db8::1")), x.RFC822Name("me@example.test"),
             x.UniformResourceIdentifier("https://api.example.test/")]
    create("root", ca=True, depth=2, kind="2048")
    create("intermediate", "root", ca=True, depth=0, kind="p384")
    create("leaf", "intermediate", common="snow 雪", names=names, usage=[Usage.SERVER_AUTH],
           digest=hashes.SHA384(), aux=True)
    create("other", common="intermediate", ca=True, kind="p384")
    for name, opts in [
            ("unknown", {"critical": True}), ("expired", {"end": 2022}), ("future", {"start": 2040}),
            ("client", {"usage": [Usage.CLIENT_AUTH]}), ("short", {"kind": "1024"})]:
        create(name, "root", names=[dns], **opts)
    create("nosan", "root", common="api.example.test")
    create("wild", "root", names=[x.DNSName("*.test")])
    create("notca", "root", ca=False)
    create("noissue", "root", ca=True, sign=False)
    create("extra", "intermediate", ca=True)
    for issuer in ["notca", "noissue", "extra"]:
        create(issuer + "_leaf", issuer, names=[dns])
    create("limited", "root", ca=True, constraints=x.NameConstraints([
        x.DNSName("example.test"), x.RFC822Name("example.test"),
        x.IPAddress(ipaddress.ip_network("127.0.0.0/8")), x.IPAddress(ipaddress.ip_network("2001:db8::/32")),
        x.UniformResourceIdentifier(".example.test")], [x.DNSName("deny.example.test")]))
    create("within", "limited", names=names)
    for name, extra in [("dns", x.DNSName("else.test")), ("deny", x.DNSName("deny.example.test")),
                        ("ip", x.IPAddress(ipaddress.ip_address("10.0.0.1"))),
                        ("mail", x.RFC822Name("me@invalid.test")),
                        ("uri", x.UniformResourceIdentifier("https://invalid.test/"))]:
        create(name + "_excluded", "limited", names=[dns, extra])
    create("edroot", ca=True, kind="ed")
    create("edleaf", "edroot", kind="ed", names=[dns])
    create("ecroot", ca=True)
    create("ecleaf", "ecroot", names=[dns])
    create("ec512", "ecroot", names=[dns], digest=hashes.SHA512())
    create("p521root", ca=True, kind="p521", digest=hashes.SHA512())
    create("p521leaf", "p521root", kind="p521", names=[dns], digest=hashes.SHA512())
    create("largeroot", ca=True, kind="4096")
    create("largeleaf", "largeroot", names=[dns])
    for digest in [hashes.SHA256(), hashes.SHA384(), hashes.SHA512()]:
        for pss in [True, False]:
            label = ("pss" if pss else "rsa") + str(digest.digest_size * 8)
            create(label, "root", names=[dns], digest=digest, pss=pss)
    return {name: base64.b64encode(c.public_bytes(serialization.Encoding.DER)).decode()
            for name, c in certificates.items()}


if __name__ == "__main__":
    Path(__file__).with_name("certificates.json").write_text(json.dumps(generate(), indent=2) + "\n")
