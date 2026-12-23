"""Generate the native ECDSA, ECDH and RSA vector fixtures from official files.

python3 tests/e2e/stdlib/gen_nist_vectors.py VECTOR_DIR

VECTOR_DIR holds the unmodified downloads listed in crypto_vectors.md. The
script rewrites ecdsa.run, ecdh.run, rsa.run and nist_vectors.json beside it.
Every expected line comes from the official data; the hand-built negative
cases are derived from official keys and signatures, and are expected to fail.
"""
import hashlib
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent

P = {256: 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffff,
     384: int("fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffe"
              "ffffffff0000000000000000ffffffff", 16)}
N = {256: 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551,
     384: int("ffffffffffffffffffffffffffffffffffffffffffffffffc7634d81f4372ddf"
              "581a0db248b0a77aecec196accc52973", 16)}
HASHES = {"SHA-1": hashlib.sha1, "SHA-224": hashlib.sha224, "SHA-256": hashlib.sha256,
          "SHA-384": hashlib.sha384, "SHA-512": hashlib.sha512}

PRELUDE = """
use "fmt"

fun hexDigit(ch byte) int {
    if ch <= 57 { return ch - 48 }
    return ch - 87
}

fun hexBytes(s string) []byte {
    var data = alloc([]byte, len(s) / 2)
    for i in 0..len(s) / 2 { data = append(data, hexDigit(s[i * 2]) * 16 + hexDigit(s[i * 2 + 1])) }
    return data
}

fun hexOf(data []byte) string {
    digits := "0123456789abcdef"
    var out = alloc([]byte, 2 * len(data))
    for x in data {
        out = append(out, digits[x / 16])
        out = append(out, digits[x % 16])
    }
    return string(out)
}
"""


def fixed(value, size):
    return "%0*x" % (2 * size, value)


def der_int(value_bytes):
    while len(value_bytes) > 1 and value_bytes[0] == 0 and value_bytes[1] < 0x80:
        value_bytes = value_bytes[1:]
    if value_bytes[0] >= 0x80:
        value_bytes = b"\0" + value_bytes
    return bytes([2, len(value_bytes)]) + value_bytes


def der_sig(r, s):
    body = der_int(r.to_bytes((r.bit_length() + 7) // 8 or 1, "big"))
    body += der_int(s.to_bytes((s.bit_length() + 7) // 8 or 1, "big"))
    return (bytes([0x30, len(body)]) + body).hex()


def chunks(lines, size=12):
    """Split statements into small functions to keep native frames modest."""
    names, out = [], []
    for i in range(0, len(lines), size):
        name = f"part{len(names)}"
        names.append(name)
        out.append(f"fun {name}() {{\n" + "\n".join("    " + line for line in lines[i:i + size]) + "\n}\n")
    out.append("pub fun main() {\n" + "".join(f"    {name}()\n" for name in names) + "}\n")
    return "\n".join(out)


def pick(tests, key, limit):
    seen, chosen = {}, []
    for test in tests:
        category = key(test)
        if seen.get(category, 0) < limit:
            seen[category] = seen.get(category, 0) + 1
            chosen.append(test)
    return chosen


def rfc6979(path):
    text = re.sub(r"\n+Pornin[^\n]*\n\f\nRFC 6979[^\n]*\n", "\n", path.read_text())
    flat = lambda v: re.sub(r"\s", "", v).lower()
    result = {}
    for section, bits in [("A.2.5", 256), ("A.2.6", 384)]:
        start = text.index(section + ".  ECDSA, ", text.index(section + ".  ECDSA, ") + 10)
        block = text[start:text.index("A.2.", start + 10)]
        key = re.search(r"x = ([0-9A-F\s]+?)\n\s*\n.*?Ux = ([0-9A-F\s]+?)\n\s*Uy = ([0-9A-F\s]+?)\n\s*\n",
                        block, re.S)
        sigs = [[m[0], m[1], int(flat(m[3]), 16), int(flat(m[4]), 16)] for m in re.findall(
            r'With (SHA-\d+), message = "(\w+)":\s+k = ([0-9A-F\s]+?)\s+r = ([0-9A-F\s]+?)\s+s = ([0-9A-F\s]+?)\n\s*\n',
            block)]
        result[bits] = (flat(key.group(1)), flat(key.group(2)), flat(key.group(3)), sigs)
    return result


def ecdsa(vectors):
    lines, expected = [], []
    helpers = """
fun privateKey(curve Curve, d string) PrivateKey {
    switch newPrivateKey(curve, hexBytes(d)) {
        .ok(key) :: { return key },
        .err(e) :: { panic(e) },
    }
    return PrivateKey{ publicKey: PublicKey{ curve: curve, x: hexBytes(""), y: hexBytes("") }, d: hexBytes("") }
}

fun keyLine(label string, curve Curve, d string) {
    key := privateKey(curve, d)
    fmt.println(label + " " + hexOf(key.publicKey.bytes()))
}

fun signLine(label string, curve Curve, d string, digest string) {
    key := privateKey(curve, d)
    switch signASN1(@key, hexBytes(digest)) {
        .ok(sig) :: { fmt.println(label + " " + hexOf(sig)) },
        .err(e) :: { fmt.println(label + " error") },
    }
}

fun verifyLine(label string, curve Curve, x string, y string, digest string, sig string) {
    key := PublicKey{ curve: curve, x: hexBytes(x), y: hexBytes(y) }
    if verifyASN1(@key, hexBytes(digest), hexBytes(sig)) {
        fmt.println(label + " valid")
    } else {
        fmt.println(label + " invalid")
    }
}
"""
    rfc = rfc6979(vectors / "rfc6979.txt")
    for bits, (x, ux, uy, sigs) in rfc.items():
        curve = f"Curve.p{bits}"
        size = bits // 8
        label = f"rfc6979 p{bits} key"
        lines.append(f'keyLine("{label}", {curve}, "{x}")')
        expected.append(f"{label} 04{ux}{uy}")
        for name, msg, r, s in sigs:
            digest = HASHES[name](msg.encode()).hexdigest()
            sig = der_sig(r, s)
            if name != "SHA-1":
                label = f"rfc6979 p{bits} {name} {msg} sign"
                lines.append(f'signLine("{label}", {curve}, "{x}", "{digest}")')
                expected.append(f"{label} {sig}")
            label = f"rfc6979 p{bits} {name} {msg} verify"
            lines.append(f'verifyLine("{label}", {curve}, "{ux}", "{uy}", "{digest}", "{sig}")')
            expected.append(f"{label} valid")
    # Negative cases built from RFC 6979 A.2.5, SHA-256, "sample".
    x, ux, uy, sigs = rfc[256]
    _, _, r, s = next(v for v in sigs if v[0] == "SHA-256" and v[1] == "sample")
    digest = hashlib.sha256(b"sample").hexdigest()
    good = der_sig(r, s)
    n, p = N[256], P[256]
    rb, sb = r.to_bytes(32, "big"), s.to_bytes(32, "big")
    nb = n.to_bytes(32, "big")
    negatives = {
        "tampered s": der_sig(r, s ^ 1),
        "tampered r": der_sig(r ^ 1, s),
        "swapped r and s": der_sig(s, r),
        "r = 0": der_sig(0, s),
        "s = 0": der_sig(r, 0),
        "r = n": der_sig(n, s),
        "s = n": der_sig(r, n),
        "r = r + n": der_sig(r + n, s),
        "s = s + n": der_sig(r, s + n),
        "trailing byte": good + "00",
        "long-form length": "3081" + good[2:],
        "negative r": (lambda body: (bytes([0x30, len(body)]) + body).hex())(
            bytes([2, 32]) + rb + der_int(sb)),
        "non-minimal s": (lambda body: (bytes([0x30, len(body)]) + body).hex())(
            der_int(rb) + bytes([2, 34, 0, 0]) + sb),
        "wrong outer tag": "31" + good[2:],
        "truncated": good[:-2],
        "empty": "",
    }
    for name, sig in negatives.items():
        label = f"negative p256 {name}"
        lines.append(f'verifyLine("{label}", Curve.p256, "{ux}", "{uy}", "{digest}", "{sig}")')
        expected.append(f"{label} invalid")
    bad_digest = hashlib.sha256(b"samplf").hexdigest()
    keys = {
        "wrong digest": (ux, uy, bad_digest),
        "public key off curve": (ux, fixed((int(uy, 16) + 1) % p, 32), digest),
        "public x = p": (fixed(p, 32), uy, digest),
        "public key truncated": (ux[2:], uy, digest),
    }
    for name, (kx, ky, dg) in keys.items():
        label = f"negative p256 {name}"
        lines.append(f'verifyLine("{label}", Curve.p256, "{kx}", "{ky}", "{dg}", "{good}")')
        expected.append(f"{label} invalid")
    lines.append(f'verifyLine("negative p384 key with p256 signature", Curve.p384, '
                 f'"{rfc[384][1]}", "{rfc[384][2]}", "{digest}", "{good}")')
    expected.append("negative p384 key with p256 signature invalid")
    # Private keys outside [1, n-1] are rejected.
    for name, d in {"zero": 0, "n": n, "n + 1": n + 1}.items():
        label = f"negative p256 private key {name}"
        lines.append(f'switch newPrivateKey(Curve.p256, hexBytes("{fixed(d % (1 << 256), 32)}")) '
                     f'{{ .ok(k) :: {{ fmt.println("{label} accepted") }}, .err(e) :: {{ fmt.println("{label} rejected") }}, }}')
        expected.append(f"{label} rejected")
    # Wycheproof: up to two cases per result and flag set.
    for bits, name, limit in [(256, "w_ecdsa256.json", 2), (384, "w_ecdsa384.json", 1)]:
        data = json.loads((vectors / name).read_text())
        size = bits // 8
        tests = []
        for group in data["testGroups"]:
            key = group["publicKey"]
            wx, wy = int(key["wx"], 16), int(key["wy"], 16)
            if wx >= 1 << bits or wy >= 1 << bits:
                continue
            for test in group["tests"]:
                if test["result"] != "acceptable":
                    tests.append((fixed(wx, size), fixed(wy, size), group["sha"], test))
        for kx, ky, sha, test in pick(tests, lambda t: (t[3]["result"], tuple(t[3]["flags"])), limit):
            digest = HASHES[sha](bytes.fromhex(test["msg"])).hexdigest()
            label = f"wycheproof p{bits} tc{test['tcId']}"
            lines.append(f'verifyLine("{label}", Curve.p{bits}, "{kx}", "{ky}", "{digest}", "{test["sig"]}")')
            expected.append(f"{label} {test['result']}")
    source = "package ecdsa\n" + PRELUDE + helpers + "\n" + chunks(lines)
    return source, expected


def cavs(path):
    groups, current, entry = {}, None, {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line.startswith("[P-"):
            current = line[1:-1]
            groups[current] = []
        elif " = " in line and current:
            key, value = line.split(" = ")
            if key == "COUNT":
                entry = {"COUNT": value}
                groups[current].append(entry)
            else:
                entry[key] = value.lower()
    return groups


def ecdh(vectors):
    lines, expected = [], []
    helpers = """
fun exchange(label string, curve Curve, d string, peer string) {
    switch newPrivateKey(curve, hexBytes(d)) {
        .ok(key) :: {
            fmt.println(label + " public " + hexOf(key.publicKey.bytes()))
            other := PublicKey{ curve: curve, data: hexBytes(peer) }
            switch key.ecdh(@other) {
                .ok(z) :: { fmt.println(label + " shared " + hexOf(z)) },
                .err(e) :: { fmt.println(label + " shared error") },
            }
        },
        .err(e) :: { fmt.println(label + " private error") },
    }
}

fun reject(label string, curve Curve, d string, peerCurve Curve, peer string) {
    switch newPrivateKey(curve, hexBytes(d)) {
        .ok(key) :: {
            other := PublicKey{ curve: peerCurve, data: hexBytes(peer) }
            switch key.ecdh(@other) {
                .ok(z) :: { fmt.println(label + " " + hexOf(z)) },
                .err(e) :: { fmt.println(label + " error") },
            }
        },
        .err(e) :: { fmt.println(label + " error") },
    }
}
"""
    groups = cavs(vectors / "cdh" / "KAS_ECC_CDH_PrimitiveTest.txt")
    for curve_name, count in [("P-256", 5), ("P-384", 3)]:
        bits = int(curve_name[2:])
        for entry in groups[curve_name][:count]:
            label = f"cavs {curve_name} {entry['COUNT']}"
            peer = "04" + entry["QCAVSx"] + entry["QCAVSy"]
            lines.append(f'exchange("{label}", Curve.p{bits}, "{entry["dIUT"]}", "{peer}")')
            expected.append(f"{label} public 04{entry['QIUTx']}{entry['QIUTy']}")
            expected.append(f"{label} shared {entry['ZIUT']}")
    first = groups["P-256"][0]
    d, qx, qy = first["dIUT"], first["QCAVSx"], first["QCAVSy"]
    p = P[256]
    bad = {
        "peer off curve": "04" + qx + fixed((int(qy, 16) + 1) % p, 32),
        "peer x = p": "04" + fixed(p, 32) + qy,
        "peer y + p": "04" + qx + fixed(int(qy, 16) + p, 32) if int(qy, 16) + p < 1 << 256 else "04" + qx + "ff" * 32,
        "peer compressed": "02" + qx,
        "peer infinity": "00",
        "peer truncated": "04" + qx + qy[:-2],
        "peer empty": "",
        "peer hybrid prefix": "06" + qx + qy,
    }
    for name, peer in bad.items():
        label = f"negative P-256 {name}"
        lines.append(f'reject("{label}", Curve.p256, "{d}", Curve.p256, "{peer}")')
        expected.append(f"{label} error")
    p384 = groups["P-384"][0]
    lines.append(f'reject("negative curve mismatch", Curve.p256, "{d}", Curve.p384, '
                 f'"04{p384["QCAVSx"]}{p384["QCAVSy"]}")')
    expected.append("negative curve mismatch error")
    for name, scalar in {"zero": 0, "n": N[256]}.items():
        label = f"negative P-256 private {name}"
        lines.append(f'reject("{label}", Curve.p256, "{fixed(scalar, 32)}", Curve.p256, "04{qx}{qy}")')
        expected.append(f"{label} error")
    data = json.loads((vectors / "w_ecdh256.json").read_text())
    tests = [t for g in data["testGroups"] for t in g["tests"] if t["result"] != "acceptable"]
    for test in pick(tests, lambda t: (t["result"], tuple(t["flags"])), 2):
        priv = int(test["private"], 16)
        label = f"wycheproof P-256 tc{test['tcId']}"
        lines.append(f'reject("{label}", Curve.p256, "{fixed(priv, 32)}", Curve.p256, "{test["public"]}")')
        expected.append(f"{label} " + (test["shared"] if test["result"] == "valid" else "error"))
    source = "package ecdh\n" + PRELUDE + helpers + "\n" + chunks(lines)
    return source, expected


SHA1_RUN = """
// TestSha1 is a fixture-local SHA-1 (FIPS 180-4) used only to reproduce the
// RFC 8017 examples. It buffers the whole message.
TestSha1 struct {
    implements {
        crypto.Hash
    }

    data []byte
}

fun newTestSha1() crypto.Hash {
    var d TestSha1
    d.data = alloc([]byte, 64)
    return d
}

fun (d &TestSha1) write(data []byte) !int {
    var buf = d.data
    for b in data { buf = append(buf, b) }
    d.data = buf
    return len(data)
}

fun (d &TestSha1) reset() { d.data = alloc([]byte, 64) }
fun (d @TestSha1) size() int { return 20 }
fun (d @TestSha1) blockSize() int { return 64 }

fun rotl32(x int, n int) int {
    return unsafe.bitAnd(unsafe.bitOr(unsafe.shiftLeft(x, n), unsafe.shiftRight(unsafe.bitAnd(x, 0xffffffff), 32 - n)), 0xffffffff)
}

fun (d &TestSha1) sum(buf []byte) []byte {
    var msg = alloc([]byte, len(d.data) + 72)
    for b in d.data { msg = append(msg, b) }
    msg = append(msg, 128)
    for len(msg) % 64 != 56 { msg = append(msg, 0) }
    for i in 0..8 { msg = append(msg, byte(unsafe.shiftRight(len(d.data) * 8, 56 - i * 8))) }
    var h = []int{0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476, 0xc3d2e1f0}
    var block = 0
    for block < len(msg) {
        var w = alloc([]int, 80)
        for i in 0..16 {
            var word = 0
            for j in 0..4 { word = unsafe.shiftLeft(word, 8) + msg[block + i * 4 + j] }
            w = append(w, word)
        }
        for i in 16..80 {
            w = append(w, rotl32(unsafe.bitXor(unsafe.bitXor(w[i - 3], w[i - 8]), unsafe.bitXor(w[i - 14], w[i - 16])), 1))
        }
        var a = h[0]
        var b = h[1]
        var c = h[2]
        var e4 = h[4]
        var d3 = h[3]
        for i in 0..80 {
            var f = 0
            var k = 0
            if i < 20 {
                f = unsafe.bitOr(unsafe.bitAnd(b, c), unsafe.bitAnd(unsafe.bitXor(b, 0xffffffff), d3))
                k = 0x5a827999
            } else if i < 40 {
                f = unsafe.bitXor(unsafe.bitXor(b, c), d3)
                k = 0x6ed9eba1
            } else if i < 60 {
                f = unsafe.bitOr(unsafe.bitOr(unsafe.bitAnd(b, c), unsafe.bitAnd(b, d3)), unsafe.bitAnd(c, d3))
                k = 0x8f1bbcdc
            } else {
                f = unsafe.bitXor(unsafe.bitXor(b, c), d3)
                k = 0xca62c1d6
            }
            t := unsafe.bitAnd(rotl32(a, 5) + f + e4 + k + w[i], 0xffffffff)
            e4 = d3
            d3 = c
            c = rotl32(b, 30)
            b = a
            a = t
        }
        h[0] = unsafe.bitAnd(h[0] + a, 0xffffffff)
        h[1] = unsafe.bitAnd(h[1] + b, 0xffffffff)
        h[2] = unsafe.bitAnd(h[2] + c, 0xffffffff)
        h[3] = unsafe.bitAnd(h[3] + d3, 0xffffffff)
        h[4] = unsafe.bitAnd(h[4] + e4, 0xffffffff)
        block = block + 64
    }
    var out = buf
    for i in 0..20 { out = append(out, byte(unsafe.shiftRight(h[i / 4], (3 - i % 4) * 8))) }
    return out
}
"""

RSA_HELPERS = """
fun hashFor(name string) crypto.Hash {
    if name == "SHA-1" { return newTestSha1() }
    if name == "SHA-224" { return sha256.new224() }
    if name == "SHA-384" { return sha512.new384() }
    if name == "SHA-512" { return sha512.new() }
    return sha256.new()
}

fun privateKey(n string, e int, d string, p string, q string) PrivateKey {
    var primes = alloc([][]byte, 2)
    if p != "" {
        primes = append(primes, hexBytes(p))
        primes = append(primes, hexBytes(q))
    }
    return PrivateKey{ publicKey: PublicKey{ n: hexBytes(n), e: e }, d: hexBytes(d), primes: primes }
}

fun result(label string, value ![]byte) {
    switch value {
        .ok(data) :: { fmt.println(label + " " + hexOf(data)) },
        .err(err) :: { fmt.println(label + " error") },
    }
}

fun outcome(label string, value !void) {
    switch value {
        .ok :: { fmt.println(label + " valid") },
        .err(err) :: { fmt.println(label + " invalid") },
    }
}

fun verifyLine(label string, n string, e int, hashName string, digest string, sig string, saltLen int) {
    key := PublicKey{ n: hexBytes(n), e: e }
    if saltLen < 0 {
        outcome(label, verifyPKCS1v15(@key, hashFor(hashName), hexBytes(digest), hexBytes(sig)))
    } else {
        opts := PSSOptions{ saltLength: saltLen }
        outcome(label, verifyPSS(@key, hashFor(hashName), hexBytes(digest), hexBytes(sig), @opts))
    }
}

fun signLine(label string, n string, e int, d string, p string, q string, hashName string, digest string, salt string, pss bool) {
    key := privateKey(n, e, d, p, q)
    if pss {
        result(label, signPSSWithSalt(@key, hashFor(hashName), hexBytes(digest), hexBytes(salt)))
    } else {
        result(label, signPKCS1v15(@key, hashFor(hashName), hexBytes(digest)))
    }
}

fun encryptLine(label string, n string, e int, hashName string, msg string, oaepLabel string, seed string) {
    key := PublicKey{ n: hexBytes(n), e: e }
    result(label, encryptOAEPWithSeed(hashFor(hashName), @key, hexBytes(msg), hexBytes(oaepLabel), hexBytes(seed)))
}

fun decryptLine(label string, n string, e int, d string, p string, q string, hashName string, ct string, oaepLabel string) {
    key := privateKey(n, e, d, p, q)
    result(label, decryptOAEP(hashFor(hashName), @key, hexBytes(ct), hexBytes(oaepLabel)))
}

fun keygenLine(bits int) {
    switch generateKey(bits) {
        .ok(key) :: {
            var status = "ok"
            n := key.publicKey.n
            if len(n) != bits / 8 or n[0] < 128 or key.publicKey.e != 65537 or len(key.primes) != 2 { status = "bad shape" }
            digest := hexBytes("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
            switch signPKCS1v15(@key, sha256.new(), digest) {
                .ok(sig) :: {
                    switch verifyPKCS1v15(@key.publicKey, sha256.new(), digest, sig) {
                        .ok :: {},
                        .err(err) :: { status = "pkcs1 verify failed" },
                    }
                },
                .err(err) :: { status = "pkcs1 sign failed" },
            }
            opts := PSSOptions{ saltLength: 0 }
            switch signPSS(@key, sha256.new(), digest, @opts) {
                .ok(sig) :: {
                    switch verifyPSS(@key.publicKey, sha256.new(), digest, sig, @opts) {
                        .ok :: {},
                        .err(err) :: { status = "pss verify failed" },
                    }
                },
                .err(err) :: { status = "pss sign failed" },
            }
            switch encryptOAEP(sha256.new(), @key.publicKey, hexBytes("6b657967656e"), hexBytes("")) {
                .ok(ct) :: {
                    switch decryptOAEP(sha256.new(), @key, ct, hexBytes("")) {
                        .ok(msg) :: { if hexOf(msg) != "6b657967656e" { status = "oaep mismatch" } },
                        .err(err) :: { status = "oaep decrypt failed" },
                    }
                },
                .err(err) :: { status = "oaep encrypt failed" },
            }
            fmt.println("keygen " + hexOf(hexBytes("")) + status)
        },
        .err(err) :: { fmt.println("keygen error") },
    }
}
"""


def rfc8017_examples(path, kind):
    """Parse pss-vect.txt or oaep-vect.txt into keys and examples."""
    keys, current, field, values = {}, None, None, {}
    lines = path.read_text().splitlines()
    def flush():
        if field and current is not None:
            values[field] = "".join(values.get(field + "_parts", []))
    for line in lines:
        m = re.match(r"# Example (\d+): ", line)
        e = re.match(r"# (?:PSS|RSAES-OAEP Encryption|OAEP) Example (\d+\.\d+)", line)
        if m:
            current = keys.setdefault(int(m.group(1)), {"fields": {}, "examples": []})
            target = current["fields"]
            field = None
            continue
        if e and current is not None:
            target = {"id": e.group(1)}
            current["examples"].append(target)
            field = None
            continue
        f = re.match(r"# ([A-Za-z ]+[a-z0-9]):\s*$", line)
        if f and current is not None:
            name = f.group(1).strip()
            # The private key repeats "Modulus"; keep the first occurrence.
            field = name if name not in target else name + " again"
            target[field] = ""
            continue
        if line.startswith("#") or not line.strip():
            if line.startswith("# ---") or line.startswith("# ====="):
                field = None
            continue
        if field and current is not None:
            target[field] += line.replace(" ", "").strip()
    return keys


def rsp(path):
    entries, state = [], {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line.startswith("[mod"):
            state = {"mod": int(line.split("=")[1].strip(" ]"))}
        elif " = " in line or line.startswith("Result"):
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip()
            state[key] = value
            if key == "Result":
                entries.append(dict(state))
    return entries


def b64(value):
    import base64
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).hex()


def rsa(vectors):
    lines, expected = [], []
    # RFC 7515 Appendix A.2: RS256 key, signing input and signature.
    text = (vectors / "rfc7515.txt").read_text()
    section = text[text.index("A.2.  Example JWS Using RSASSA-PKCS1-v1_5 SHA-256", text.index("A.2.  Example JWS Using RSASSA-PKCS1-v1_5 SHA-256") + 10):]
    section = re.sub(r"\n\n\nJones[^\n]*\n\f\nRFC 7515[^\n]*\n\n", "\n", section)
    jwk = json.loads(re.search(r'(\{"kty":"RSA",.*?\})', re.sub(r"\s+", "", section[:section.index("A.3.")])).group(1))
    n, d, p, q = b64(jwk["n"]), b64(jwk["d"]), b64(jwk["p"]), b64(jwk["q"])
    signing_input = (b"eyJhbGciOiJSUzI1NiJ9.eyJpc3MiOiJqb2UiLA0KICJleHAiOjEzMDA4MTkzODAsDQogImh0dHA6Ly9leGFt"
                     b"cGxlLmNvbS9pc19yb290Ijp0cnVlfQ")
    sig_b64 = re.search(r"cC4hiUPo[A-Za-z0-9_\-\s]+?(?=\n\n)", section).group(0)
    sig = b64(re.sub(r"\s", "", sig_b64))
    digest = hashlib.sha256(signing_input).hexdigest()
    info = "3031300d060960864801650304020105000420" + digest
    lines.append(f'fmt.println("rfc7515 em " + hexOf(rsaOperation(hexBytes("{sig}"), hexBytes("010001"), hexBytes("{n}"))))')
    expected.append("rfc7515 em 0001" + "ff" * (256 - len(info) // 2 - 3) + "00" + info)
    lines.append(f'signLine("rfc7515 sign", "{n}", 65537, "{d}", "{p}", "{q}", "SHA-256", "{digest}", "", false)')
    expected.append(f"rfc7515 sign {sig}")
    lines.append(f'signLine("rfc7515 sign without primes", "{n}", 65537, "{d}", "", "", "SHA-256", "{digest}", "", false)')
    expected.append(f"rfc7515 sign without primes {sig}")
    lines.append(f'verifyLine("rfc7515 verify", "{n}", 65537, "SHA-256", "{digest}", "{sig}", -1)')
    expected.append("rfc7515 verify valid")
    # PKCS #1 v1.5 negatives from the RFC 7515 key.
    nn = int(n, 16)
    bad = {
        "tampered": sig[:-2] + "%02x" % (int(sig[-2:], 16) ^ 1),
        "short": sig[2:],
        "equal to n": n,
        "zero": "00" * 256,
    }
    for name, value in bad.items():
        lines.append(f'verifyLine("rfc7515 negative {name}", "{n}", 65537, "SHA-256", "{digest}", "{value}", -1)')
        expected.append(f"rfc7515 negative {name} invalid")
    wrong = hashlib.sha256(signing_input + b".").hexdigest()
    lines.append(f'verifyLine("rfc7515 negative wrong digest", "{n}", 65537, "SHA-256", "{wrong}", "{sig}", -1)')
    expected.append("rfc7515 negative wrong digest invalid")
    lines.append(f'verifyLine("rfc7515 negative wrong hash", "{n}", 65537, "SHA-384", "{hashlib.sha384(signing_input).hexdigest()}", "{sig}", -1)')
    expected.append("rfc7515 negative wrong hash invalid")
    lines.append(f'verifyLine("rfc7515 negative even exponent", "{n}", 65536, "SHA-256", "{digest}", "{sig}", -1)')
    expected.append("rfc7515 negative even exponent invalid")
    # Fixture SHA-1 self-check (FIPS 180-4 "abc").
    lines.append('fmt.println("sha1 abc " + hexOf(newTestSha1().sum(hexBytes(""))))')
    expected.append("sha1 abc " + hashlib.sha1(b"").hexdigest())
    lines.append('var h1 = newTestSha1()')
    lines.append('h1.write(hexBytes("616263"))')
    lines.append('fmt.println("sha1 abc " + hexOf(h1.sum(hexBytes(""))))')
    expected.append("sha1 abc " + hashlib.sha1(b"abc").hexdigest())
    # RFC 8017 RSASSA-PSS and RSAES-OAEP examples (SHA-1, MGF1-SHA-1).
    for kind, fname in [("pss", "pss-vect.txt"), ("oaep", "oaep-vect.txt")]:
        keys = rfc8017_examples(vectors / fname, kind)
        for number in [1, 2, 10]:
            key = keys[number]
            f = key["fields"]
            n, e = f["Modulus"], int(f["Exponent"], 16)
            d, p, q = f["Exponent again"], f["Prime 1"], f["Prime 2"]
            for ex in key["examples"][:3]:
                if kind == "pss":
                    digest = hashlib.sha1(bytes.fromhex(ex["Message to be signed"])).hexdigest()
                    label = f"rfc8017 pss {ex['id']}"
                    lines.append(f'signLine("{label} sign", "{n}", {e}, "{d}", "{p}", "{q}", "SHA-1", "{digest}", "{ex["Salt"]}", true)')
                    expected.append(f"{label} sign {ex['Signature']}")
                    lines.append(f'verifyLine("{label} verify", "{n}", {e}, "SHA-1", "{digest}", "{ex["Signature"]}", {len(ex["Salt"]) // 2})')
                    expected.append(f"{label} verify valid")
                else:
                    label = f"rfc8017 oaep {ex['id']}"
                    lines.append(f'encryptLine("{label} encrypt", "{n}", {e}, "SHA-1", "{ex["Message"]}", "", "{ex["Seed"]}")')
                    expected.append(f"{label} encrypt {ex['Encryption']}")
                    lines.append(f'decryptLine("{label} decrypt", "{n}", {e}, "{d}", "{p}", "{q}", "SHA-1", "{ex["Encryption"]}", "")')
                    expected.append(f"{label} decrypt {ex['Message']}")
            if kind == "oaep" and number == 1:
                ex = key["examples"][0]
                ct = ex["Encryption"]
                tampered = ct[:10] + "%02x" % (int(ct[10:12], 16) ^ 0x80) + ct[12:]
                lines.append(f'decryptLine("rfc8017 oaep negative tampered", "{n}", {e}, "{d}", "{p}", "{q}", "SHA-1", "{tampered}", "")')
                expected.append("rfc8017 oaep negative tampered error")
                lines.append(f'decryptLine("rfc8017 oaep negative label", "{n}", {e}, "{d}", "{p}", "{q}", "SHA-1", "{ct}", "00")')
                expected.append("rfc8017 oaep negative label error")
                lines.append(f'decryptLine("rfc8017 oaep negative short", "{n}", {e}, "{d}", "{p}", "{q}", "SHA-1", "{ct[2:]}", "")')
                expected.append("rfc8017 oaep negative short error")
                lines.append(f'encryptLine("rfc8017 oaep negative long message", "{n}", {e}, "SHA-1", "{"00" * 87}", "", "{ex["Seed"]}")')
                expected.append("rfc8017 oaep negative long message error")
            if kind == "pss" and number == 1:
                ex = key["examples"][0]
                digest = hashlib.sha1(bytes.fromhex(ex["Message to be signed"])).hexdigest()
                lines.append(f'verifyLine("rfc8017 pss negative salt length", "{n}", {e}, "SHA-1", "{digest}", "{ex["Signature"]}", 19)')
                expected.append("rfc8017 pss negative salt length invalid")
                tampered = ex["Signature"][:-2] + "%02x" % (int(ex["Signature"][-2:], 16) ^ 1)
                lines.append(f'verifyLine("rfc8017 pss negative tampered", "{n}", {e}, "SHA-1", "{digest}", "{tampered}", 20)')
                expected.append("rfc8017 pss negative tampered invalid")
    # pyca/cryptography OAEP SHA-256/MGF1-SHA-256 decryption vectors.
    text = (vectors / "oaep-sha256.txt").read_text()
    for block in text.split("# =============================================")[1:3]:
        fields = re.findall(r"# ([A-Za-z0-9 ]+):\n([0-9a-f]+)", block)
        key = {}
        for name, value in fields:
            key.setdefault(name, value)
        n, e = key["Modulus"], int(key["Exponent"], 16)
        exp = re.findall(r"# Exponent:\n([0-9a-f]+)", block)
        d = exp[1]
        for i, (msg, ct) in enumerate(re.findall(r"# Message:\n([0-9a-f]*)\n# Encryption:\n([0-9a-f]+)", block)[:3]):
            label = f"pyca oaep-sha256 {len(n) * 4}-bit {i + 1}"
            lines.append(f'decryptLine("{label}", "{n}", {e}, "{d}", "{key["Prime 1"]}", "{key["Prime 2"]}", "SHA-256", "{ct}", "")')
            expected.append(f"{label} {msg}")
    # NIST CAVS SigVer PKCS #1 v1.5 and PSS, 2048-bit modulus, SHA-2 digests.
    for kind, fname in [("pkcs1", "SigVer15_186-3.rsp"), ("pss", "SigVerPSS_186-3.rsp")]:
        for index, entry in enumerate(rsp(vectors / fname)):
            if entry["mod"] != 2048 or entry["SHAAlg"] == "SHA1":
                continue
            e = int(entry["e"], 16)
            salt = entry.get("SaltVal", "")
            if e >= 1 << 62 or (kind == "pss" and salt in ("", "00")):
                continue
            name = "SHA-" + entry["SHAAlg"][3:]
            digest = HASHES[name](bytes.fromhex(entry["Msg"])).hexdigest()
            label = f"nist {kind} {index}"
            n, sig = entry["n"], entry["S"].lower()
            saltLen = len(salt) // 2 if kind == "pss" else -1
            lines.append(f'verifyLine("{label} verify", "{n}", {e}, "{name}", "{digest}", "{sig}", {saltLen})')
            expected.append(f"{label} verify " + ("valid" if entry["Result"].startswith("P") else "invalid"))
            if entry["Result"].startswith("P"):
                lines.append(f'signLine("{label} sign", "{n}", {e}, "{entry["d"]}", "{entry["p"]}", "{entry["q"]}", '
                             f'"{name}", "{digest}", "{salt if kind == "pss" else ""}", {"true" if kind == "pss" else "false"})')
                expected.append(f"{label} sign {sig}")
    lines.append("keygenLine(2048)")
    expected.append("keygen ok")
    source = ("package rsa\n" + PRELUDE.replace('use "fmt"', 'use "fmt"\nuse "crypto"\nuse "unsafe"\nuse "crypto/sha256"\nuse "crypto/sha512"')
              + SHA1_RUN + RSA_HELPERS + "\n" + chunks(lines))
    return source, expected


def main():
    vectors = Path(sys.argv[1])
    expected = {}
    for name, build in [("ecdsa", ecdsa), ("ecdh", ecdh), ("rsa", rsa)]:
        source, lines = build(vectors)
        (HERE / f"{name}.run").write_text(source)
        expected[name] = lines
    (HERE / "nist_vectors.json").write_text(json.dumps(expected, indent=1) + "\n")
    print({k: len(v) for k, v in expected.items()})


if __name__ == "__main__":
    main()
