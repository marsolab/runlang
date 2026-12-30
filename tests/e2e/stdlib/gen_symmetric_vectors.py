#!/usr/bin/env python3
"""Write native fixtures for SHA-1, MD5, SHA-3, AES and the cipher modes.

python3 tests/e2e/stdlib/gen_symmetric_vectors.py VECTOR_DIR

VECTOR_DIR holds the unmodified downloads listed in crypto_vectors.md. The
script writes hashes.run, ciphers.run and symmetric_vectors.json next to
itself. Expected values come from the official files. Hash results are also
compared with Python's hashlib while generating, to catch parsing mistakes.
"""
import hashlib
import json
import re
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent

PRELUDE = """package main

use "fmt"
use "crypto"
{uses}

fun hexDigit(ch byte) int {{
    if ch <= 57 {{ return ch - 48 }}
    if ch <= 70 {{ return ch - 55 }}
    return ch - 87
}}

fun hexBytes(s string) []byte {{
    var data = alloc([]byte, len(s) / 2)
    for i in 0..len(s) / 2 {{ data = append(data, hexDigit(s[i * 2]) * 16 + hexDigit(s[i * 2 + 1])) }}
    return data
}}

fun hexOf(data []byte) string {{
    digits := "0123456789abcdef"
    var out = alloc([]byte, 2 * len(data))
    for x in data {{
        out = append(out, digits[x / 16])
        out = append(out, digits[x % 16])
    }}
    return string(out)
}}

fun zeroed(n int) []byte {{
    var out = alloc([]byte, n)
    for i in 0..n {{ out = append(out, 0) }}
    return out
}}

fun same(a []byte, b []byte) bool {{
    if len(a) != len(b) {{ return false }}
    for i in 0..len(a) {{
        if a[i] != b[i] {{ return false }}
    }}
    return true
}}
"""

HASH_HELPERS = """
fun repeated(pattern string, count int) []byte {
    var out = alloc([]byte, len(pattern) * count)
    for i in 0..count {
        for j in 0..len(pattern) { out = append(out, pattern[j]) }
    }
    return out
}

fun pattern(n int) []byte {
    var out = alloc([]byte, n)
    for i in 0..n { out = append(out, i % 251) }
    return out
}

// Write in 61-byte pieces with a sum in between, then check that sum keeps
// the prefix it is given.
fun streamed(h crypto.Hash, data []byte) []byte {
    h.reset()
    var pos = 0
    for pos < len(data) {
        var end = pos + 61
        if end > len(data) { end = len(data) }
        switch h.write(data[pos..end]) {
            .ok(n) :: { if n != end - pos { panic("short digest write") } },
            .err(e) :: { panic(e) },
        }
        if pos == 0 { h.sum([]byte{}) }
        pos = end
    }
    prefixed := h.sum([]byte{42})
    if prefixed[0] != 42 { fmt.println("sum lost its prefix") }
    return prefixed[1..len(prefixed)]
}

fun report(label string, oneShot []byte, h crypto.Hash, data []byte) {
    let block = if len(oneShot) == 32 :: 136 else if len(oneShot) == 64 :: 72 else 64
    if h.size() != len(oneShot) or h.blockSize() != block { panic("digest dimensions") }
    fmt.println(label + " " + hexOf(oneShot))
    if not same(streamed(h, data), oneShot) { fmt.println(label + " stream mismatch") }
}

fun sha1Case(label string, data []byte) {
    d := sha1.sum(data)
    var out = alloc([]byte, 20)
    for i in 0..20 { out = append(out, d[i]) }
    report(label, out, sha1.new(), data)
}

fun md5Case(label string, data []byte) {
    d := md5.sum(data)
    var out = alloc([]byte, 16)
    for i in 0..16 { out = append(out, d[i]) }
    report(label, out, md5.new(), data)
}

fun sha3Case256(label string, data []byte) {
    d := sha3.sum256(data)
    var out = alloc([]byte, 32)
    for i in 0..32 { out = append(out, d[i]) }
    report(label, out, sha3.new256(), data)
}

fun sha3Case512(label string, data []byte) {
    d := sha3.sum512(data)
    var out = alloc([]byte, 64)
    for i in 0..64 { out = append(out, d[i]) }
    report(label, out, sha3.new512(), data)
}

// One write and one read, then 50-byte writes and reads of 1, 7 and the
// remaining bytes. Both must give the same output stream.
fun shakeCase(label string, h sha3.ShakeHash, again sha3.ShakeHash, data []byte, n int) {
    h.write(data)
    var out = zeroed(n)
    h.read(out)
    fmt.println(label + " " + hexOf(out))
    var pos = 0
    for pos < len(data) {
        var end = pos + 50
        if end > len(data) { end = len(data) }
        again.write(data[pos..end])
        pos = end
    }
    var parts = alloc([]byte, n)
    var got = 0
    for got < n {
        var step = n - got
        if got == 0 { step = 1 }
        if got == 1 { step = 7 }
        if step > n - got { step = n - got }
        var piece = zeroed(step)
        again.read(piece)
        for b in piece { parts = append(parts, b) }
        got = got + step
    }
    if not same(parts, out) { fmt.println(label + " xof mismatch") }
    // A reset after squeezing must restore both the absorb phase and
    // the output cursor. Compare the complete replay to the vector.
    again.reset()
    switch again.write(data) {
        .ok(written) :: { if written != len(data) { panic("short SHAKE write after reset") } },
        .err(e) :: { panic(e) },
    }
    var replay = zeroed(n)
    switch again.read(replay) {
        .ok(count) :: { if count != n { panic("short SHAKE read after reset") } },
        .err(e) :: { panic(e) },
    }
    if not same(replay, out) { panic("SHAKE reset did not restore initial state") }
}

fun shakeWriteAfterRead() {
    var h = sha3.newShake128()
    h.read(zeroed(4))
    switch h.write([]byte{1}) {
        .ok(n) :: { fmt.println("shake write after read accepted") },
        .err(e) :: { fmt.println("shake write after read " + fmt.sprint(e)) },
    }
}
"""

CIPHER_HELPERS = """
fun gcmFor(b aes.Block, n int) !crypto.AEAD {
    if n == 12 { return try cipher.newGCM(b) }
    return try cipher.newGCMWithNonceSize(b, n)
}

fun ecb(label string, key string, pt string, ct string) {
    switch aes.newCipher(hexBytes(key)) {
        .ok(b) :: {
            var out = zeroed(16)
            b.encrypt(out, hexBytes(pt))
            fmt.println(label + " encrypt " + hexOf(out))
            var back = zeroed(16)
            b.decrypt(back, hexBytes(ct))
            fmt.println(label + " decrypt " + hexOf(back))
            var both = hexBytes(pt)
            b.encrypt(both, both)
            b.decrypt(both, both)
            if not same(both, hexBytes(pt)) { fmt.println(label + " in-place mismatch") }
        },
        .err(e) :: { fmt.println(label + " " + fmt.sprint(e)) },
    }
}

fun cbc(label string, key string, iv string, pt string, ct string) {
    switch aes.newCipher(hexBytes(key)) {
        .ok(b) :: {
            var enc = cipher.newCBCEncrypter(b, hexBytes(iv))
            var out = zeroed(len(pt) / 2)
            enc.cryptBlocks(out, hexBytes(pt))
            fmt.println(label + " encrypt " + hexOf(out))
            var dec = cipher.newCBCDecrypter(b, hexBytes(iv))
            if b.blockSize() != 16 or enc.blockSize() != 16 or dec.blockSize() != 16 { panic("AES block size") }
            var back = zeroed(len(ct) / 2)
            dec.cryptBlocks(back, hexBytes(ct))
            fmt.println(label + " decrypt " + hexOf(back))
            var again = cipher.newCBCDecrypter(b, hexBytes(iv))
            var buf = hexBytes(ct)
            again.cryptBlocks(buf, buf)
            fmt.println(label + " in-place " + hexOf(buf))
        },
        .err(e) :: { fmt.println(label + " " + fmt.sprint(e)) },
    }
}

fun streamFor(mode string, b aes.Block, iv []byte, decrypting bool) cipher.Stream {
    if mode == "ofb" { return cipher.newOFB(b, iv) }
    if mode == "ctr" { return cipher.newCTR(b, iv) }
    if decrypting { return cipher.newCFBDecrypter(b, iv) }
    return cipher.newCFBEncrypter(b, iv)
}

// Encrypt in pieces of 5 and the rest; decrypt in one call.
fun streamCase(label string, mode string, key string, iv string, pt string, ct string) {
    switch aes.newCipher(hexBytes(key)) {
        .ok(b) :: {
            input := hexBytes(pt)
            var s = streamFor(mode, b, hexBytes(iv), false)
            var head = zeroed(5)
            s.xorKeyStream(head, input[0..5])
            var tail = zeroed(len(input) - 5)
            s.xorKeyStream(tail, input[5..len(input)])
            for x in tail { head = append(head, x) }
            fmt.println(label + " encrypt " + hexOf(head))
            var d = streamFor(mode, b, hexBytes(iv), true)
            var back = zeroed(len(ct) / 2)
            d.xorKeyStream(back, hexBytes(ct))
            fmt.println(label + " decrypt " + hexOf(back))
        },
        .err(e) :: { fmt.println(label + " " + fmt.sprint(e)) },
    }
}

fun opened(label string, aead crypto.AEAD, nonce []byte, sealed []byte, aad []byte) {
    switch aead.open([]byte{}, nonce, sealed, aad) {
        .ok(pt) :: { fmt.println(label + " " + hexOf(pt)) },
        .err(e) :: { fmt.println(label + " " + fmt.sprint(e)) },
    }
}

fun flipped(data []byte, i int) []byte {
    var out = alloc([]byte, len(data))
    for x in data { out = append(out, x) }
    out[i] = byte(int(out[i]) + 1)
    return out
}

// Seal must give C || T, open must return P, and changing the tag, the
// ciphertext or the associated data must fail authentication.
fun gcm(label string, key string, iv string, aad string, pt string) {
    switch aes.newCipher(hexBytes(key)) {
        .ok(b) :: {
            nonce := hexBytes(iv)
            switch gcmFor(b, len(nonce)) {
                .ok(aead) :: {
                    data := hexBytes(aad)
                    sealed := aead.seal([]byte{}, nonce, hexBytes(pt), data)
                    fmt.println(label + " seal " + hexOf(sealed))
                    opened(label + " open", aead, nonce, sealed, data)
                    opened(label + " tag tamper", aead, nonce, flipped(sealed, len(sealed) - 1), data)
                    if len(pt) > 0 { opened(label + " ciphertext tamper", aead, nonce, flipped(sealed, 0), data) }
                    var longer = hexBytes(aad)
                    longer = append(longer, 0)
                    opened(label + " aad tamper", aead, nonce, sealed, longer)
                },
                .err(e) :: { fmt.println(label + " " + fmt.sprint(e)) },
            }
        },
        .err(e) :: { fmt.println(label + " " + fmt.sprint(e)) },
    }
}

fun gcmOpen(label string, key string, iv string, aad string, sealed string) {
    switch aes.newCipher(hexBytes(key)) {
        .ok(b) :: {
            nonce := hexBytes(iv)
            switch gcmFor(b, len(nonce)) {
                .ok(aead) :: { opened(label, aead, nonce, hexBytes(sealed), hexBytes(aad)) },
                .err(e) :: { fmt.println(label + " " + fmt.sprint(e)) },
            }
        },
        .err(e) :: { fmt.println(label + " " + fmt.sprint(e)) },
    }
}

fun negatives() {
    for n in []int{0, 1, 15, 17, 23, 25, 31, 33, 64} {
        switch aes.newCipher(zeroed(n)) {
            .ok(b) :: { fmt.println("aes key " + fmt.sprint(n) + " accepted") },
            .err(e) :: { fmt.println("aes key " + fmt.sprint(n) + " " + fmt.sprint(e)) },
        }
    }
    switch aes.newCipher(zeroed(16)) {
        .ok(b) :: {
            switch cipher.newGCMWithNonceSize(b, 0) {
                .ok(a) :: { fmt.println("gcm nonce size 0 accepted") },
                .err(e) :: { fmt.println("gcm nonce size 0 " + fmt.sprint(e)) },
            }
            switch cipher.newGCM(b) {
                .ok(aead) :: {
                    opened("gcm short ciphertext", aead, zeroed(12), zeroed(15), []byte{})
                    opened("gcm wrong nonce length", aead, zeroed(8), zeroed(16), []byte{})
                    fmt.println("gcm seal wrong nonce length " + fmt.sprint(len(aead.seal([]byte{}, zeroed(8), zeroed(4), []byte{}))))
                    fmt.println("gcm sizes " + fmt.sprint(aead.nonceSize()) + " " + fmt.sprint(aead.overhead()))
                    sealed := aead.seal([]byte{7}, zeroed(12), []byte{}, []byte{})
                    fmt.println("gcm seal keeps prefix " + hexOf(sealed))
                },
                .err(e) :: { fmt.println("gcm " + fmt.sprint(e)) },
            }
        },
        .err(e) :: { fmt.println(e) },
    }
}
"""


def inflate(raw):
    try:
        return zlib.decompressobj().decompress(raw)
    except zlib.error:
        return b""


def pdf_objects(data):
    """Map object numbers to their bytes, including objects in object streams."""
    objects = {}
    for m in re.finditer(rb"(?<![0-9])(\d+)\s+0\s+obj\b", data):
        end = data.find(b"endobj", m.end())
        objects[int(m.group(1))] = data[m.end():end]
    for body in list(objects.values()):
        if b"/ObjStm" not in body:
            continue
        stream = inflate(stream_bytes(body))
        n = int(re.search(rb"/N\s+(\d+)", body).group(1))
        first = int(re.search(rb"/First\s+(\d+)", body).group(1))
        header = [int(x) for x in stream[:first].split()]
        offsets = [(header[2 * i], header[2 * i + 1]) for i in range(n)]
        for i, (number, offset) in enumerate(offsets):
            end = offsets[i + 1][1] if i + 1 < n else len(stream) - first
            objects.setdefault(number, stream[first + offset:first + end])
    return objects


def stream_bytes(body):
    m = re.search(rb"stream\r?\n", body)
    return body[m.end():body.rfind(b"endstream")] if m else b""


def refs(text):
    return [int(x) for x in re.findall(rb"(\d+)\s+0\s+R", text)]


def literal_strings(raw):
    out = []
    for piece in re.split(rb"(?:T\*|Td|TD|ET|'|Tm)", raw):
        parts = re.findall(rb"\(((?:\\.|[^\\)])*)\)", piece)
        if parts:
            out.append(b"".join(parts).decode("latin-1"))
    text = " ".join(out)
    text = re.sub(r"\\\d{3}", " ", text)
    return text.replace("\\(", "(").replace("\\)", ")")


def stream_text(path):
    """Text of every Flate stream in file order. The GCM specification draws
    each test case table row by row in its streams, unlike its page order."""
    data = path.read_bytes()
    return literal_strings(b" ".join(inflate(data[m.end():data.find(b"endstream", m.end())])
                                    for m in re.finditer(rb"stream\r?\n", data)))


def pdf_text(path):
    """Text of a PDF in page order: the literal strings of each content stream."""
    data = path.read_bytes()
    objects = pdf_objects(data)
    root = int(re.findall(rb"/Root\s+(\d+)\s+0\s+R", data)[-1])
    pages = []

    def walk(number):
        body = objects[number]
        kids = re.search(rb"/Kids\s*\[([^\]]*)\]", body)
        if kids and re.search(rb"/Type\s*/Pages", body):
            for kid in refs(kids.group(1)):
                walk(kid)
        else:
            pages.append(body)

    walk(refs(re.search(rb"/Pages\s+\d+\s+0\s+R", objects[root]).group(0))[0])
    out = []
    for page in pages:
        contents = re.search(rb"/Contents\s*(\[[^\]]*\]|\d+\s+0\s+R)", page).group(1)
        numbers = refs(contents)
        if len(numbers) == 1 and b"stream" not in objects[numbers[0]]:
            numbers = refs(objects[numbers[0]])
        out.append(b"".join(inflate(stream_bytes(objects[n])) for n in numbers))
    return literal_strings(b" ".join(out))


def rsp(path):
    """Parse a CAVP response file into entries carrying their section."""
    entries, section, current = [], {}, None
    for line in path.read_text().splitlines():
        line = line.strip()
        if line.startswith("#") or not line:
            if current:
                entries.append(current)
                current = None
            continue
        if line.startswith("["):
            if current:
                entries.append(current)
                current = None
            body = line.strip("[]")
            if "=" in body:
                key, value = body.split("=", 1)
                section[key.strip()] = value.strip()
            else:
                section = {"kind": body}
            continue
        if current is None:
            current = {"section": dict(section)}
        if line == "FAIL":
            current["FAIL"] = True
            continue
        key, value = line.split("=", 1)
        current[key.strip()] = value.strip()
    if current:
        entries.append(current)
    return entries


def ishex(token):
    return re.fullmatch(r"[0-9a-fA-F]+", token) is not None


def hex_after(tokens, i):
    """Collect the hex tokens after position i, skipping page numbers."""
    out = []
    j = i + 1
    while j < len(tokens) and ishex(tokens[j]) and len(tokens[j]) % 2 == 0:
        if not (tokens[j].isdigit() and len(tokens[j]) < 4):
            out.append(tokens[j])
        j += 1
    return "".join(out).lower()


def message(cavp):
    return "" if cavp["Len"] == "0" else cavp["Msg"].lower()


def lines_to_source(uses, helpers, lines, size=12):
    names, body = [], []
    for i in range(0, len(lines), size):
        name = f"part{len(names)}"
        names.append(name)
        body.append(f"fun {name}() {{\n" + "\n".join("    " + l for l in lines[i:i + size]) + "\n}\n")
    body.append("pub fun main() {\n" + "".join(f"    {n}()\n" for n in names) + "}\n")
    return PRELUDE.format(uses=uses) + helpers + "\n" + "\n".join(body)


def hashes(v):
    lines, expected = [], []

    def add(call, label, digest):
        lines.append(call)
        expected.append(f"{label} {digest}")

    # RFC 3174 section 7.3: TEST1 to TEST4 with their repeat counts.
    rfc = (v / "rfc3174.txt").read_text()
    defines = dict(re.findall(r'#define (TEST\d[ab]?)\s+"([^"]*)"', rfc))
    tests = [defines["TEST1"], defines["TEST2a"] + defines["TEST2b"], defines["TEST3"],
             defines["TEST4a"] + defines["TEST4b"]]
    counts = [int(x) for x in re.search(r"repeatcount\[4\] = \{([^}]*)\}", rfc).group(1).split(",")]
    results = re.findall(r'"((?:[0-9A-F]{2} ){19}[0-9A-F]{2})"', rfc)
    assert counts == [1, 1, 1000000, 10] and len(results) == 4
    for i, (text, count, result) in enumerate(zip(tests, counts, results)):
        digest = result.replace(" ", "").lower()
        assert hashlib.sha1(text.encode() * count).hexdigest() == digest
        add(f'sha1Case("rfc3174 test{i + 1}", repeated("{text}", {count}))', f"rfc3174 test{i + 1}", digest)

    # CAVP SHA-1 byte-oriented messages: every short message, four long ones.
    sha = v / "shabytetestvectors/shabytetestvectors"
    for name, limit in [("SHA1ShortMsg", None), ("SHA1LongMsg", 4)]:
        for entry in rsp(sha / f"{name}.rsp")[:limit]:
            msg, md = message(entry), entry["MD"].lower()
            assert hashlib.sha1(bytes.fromhex(msg)).hexdigest() == md
            label = f"cavp {name} {entry['Len']}"
            add(f'sha1Case("{label}", hexBytes("{msg}"))', label, md)

    # RFC 1321 appendix A.5. The text wraps the two longest messages.
    rfc = (v / "rfc1321.txt").read_text()
    for text, digest in re.findall(r'MD5 \("((?:[^"]|\n)*)"\) =\s*([0-9a-f]{32})', rfc):
        text = text.replace("\n", "")
        assert hashlib.md5(text.encode()).hexdigest() == digest
        add(f'md5Case("rfc1321 {text}", repeated("{text}", 1))', f"rfc1321 {text}", digest)
    # No official file has these: hashlib (OpenSSL) supplies them.
    million = hashlib.md5(b"a" * 1000000).hexdigest()
    add('md5Case("md5 million a", repeated("a", 1000000))', "md5 million a", million)
    for n in [55, 56, 57, 63, 64, 65, 119, 120, 128, 1000]:
        data = bytes(i % 251 for i in range(n))
        add(f'md5Case("md5 pattern {n}", pattern({n}))', f"md5 pattern {n}", hashlib.md5(data).hexdigest())

    # NIST SHA-3 example values: the empty message and 200 bytes of 0xa3.
    def example(name):
        text = pdf_text(v / f"{name}.pdf")
        tokens = text.split()
        for i in range(len(tokens) - 2):
            if tokens[i] in ("Hash", "Output") and tokens[i + 1] == "val" and tokens[i + 2] == "is":
                start = i + 3
        out = []
        while start < len(tokens) and re.fullmatch(r"[0-9A-F]{2}", tokens[start]):
            out.append(tokens[start])
            start += 1
        return "".join(out).lower()

    a3 = "a3" * 200
    for bits, fn, call in [(256, hashlib.sha3_256, "sha3Case256"), (512, hashlib.sha3_512, "sha3Case512")]:
        for name, msg in [(f"SHA3-{bits}_Msg0", ""), (f"SHA3-{bits}_1600", a3)]:
            digest = example(name)
            assert fn(bytes.fromhex(msg)).hexdigest() == digest, name
            add(f'{call}("nist {name}", hexBytes("{msg}"))', f"nist {name}", digest)
    for bits, fn in [(128, hashlib.shake_128), (256, hashlib.shake_256)]:
        for name, msg in [(f"SHAKE{bits}_Msg0", ""), (f"SHAKE{bits}_Msg1600", a3)]:
            out = example(name)
            assert len(out) == 1024 and fn(bytes.fromhex(msg)).hexdigest(512) == out, name
            add(f'shakeCase("nist {name}", sha3.newShake{bits}(), sha3.newShake{bits}(), hexBytes("{msg}"), 512)',
                f"nist {name}", out)

    # CAVP SHA-3: every short message, three long ones.
    s3 = v / "sha-3bytetestvectors"
    for bits, fn in [(256, hashlib.sha3_256), (512, hashlib.sha3_512)]:
        for name, limit in [(f"SHA3_{bits}ShortMsg", None), (f"SHA3_{bits}LongMsg", 3)]:
            for entry in rsp(s3 / f"{name}.rsp")[:limit]:
                msg, md = message(entry), entry["MD"].lower()
                assert fn(bytes.fromhex(msg)).hexdigest() == md
                label = f"cavp {name} {entry['Len']}"
                add(f'sha3Case{bits}("{label}", hexBytes("{msg}"))', label, md)
    # CAVP SHAKE variable output lengths: every 20th case.
    sk = v / "shakebytetestvectors"
    for bits, fn in [(128, hashlib.shake_128), (256, hashlib.shake_256)]:
        for entry in rsp(sk / f"SHAKE{bits}VariableOut.rsp")[::20]:
            n = int(entry["Outputlen"]) // 8
            msg, out = entry["Msg"].lower(), entry["Output"].lower()
            assert fn(bytes.fromhex(msg)).hexdigest(n) == out
            label = f"cavp SHAKE{bits}VariableOut {entry['COUNT']} {n}"
            add(f'shakeCase("{label}", sha3.newShake{bits}(), sha3.newShake{bits}(), hexBytes("{msg}"), {n})',
                label, out)
    lines.append("shakeWriteAfterRead()")
    expected.append("shake write after read sha3: write after read")
    uses = 'use "crypto/md5"\nuse "crypto/sha1"\nuse "crypto/sha3"'
    return lines_to_source(uses, HASH_HELPERS, lines), expected


def ciphers(v):
    lines, expected = [], []

    # FIPS 197 (2001) appendix C.1 to C.3.
    text = pdf_text(v / "fips-197-2001.pdf")
    for n, rounds in [(1, 10), (2, 12), (3, 14)]:
        start = [m.start() for m in re.finditer(rf"C\.{n}\s+AES-\d+\s+\(Nk=\d, Nr=\d+\)", text)][-1]
        pt = re.search(r"PLAINTEXT:\s*([0-9a-f]{32})", text[start:]).group(1)
        key = re.search(r"KEY:\s*([0-9a-f]+)", text[start:]).group(1)
        ct = re.search(rf"round\[\s*{rounds}\]\.output\s+([0-9a-f]{{32}})", text[start:]).group(1)
        label = f"fips197 c.{n}"
        lines.append(f'ecb("{label}", "{key}", "{pt}", "{ct}")')
        expected += [f"{label} encrypt {ct}", f"{label} decrypt {pt}"]

    # CAVP AESAVS known answers: all GFSbox and KeySbox, every 16th
    # VarKey and VarTxt case.
    kat = v / "KAT_AES"
    for kind, step in [("GFSbox", 1), ("KeySbox", 1), ("VarKey", 16), ("VarTxt", 16)]:
        for bits in [128, 192, 256]:
            entries = [e for e in rsp(kat / f"ECB{kind}{bits}.rsp") if e["section"].get("kind") == "ENCRYPT"]
            for entry in entries[::step]:
                label = f"cavp ECB{kind}{bits} {entry['COUNT']}"
                key, pt, ct = entry["KEY"], entry["PLAINTEXT"], entry["CIPHERTEXT"]
                lines.append(f'ecb("{label}", "{key}", "{pt}", "{ct}")')
                expected += [f"{label} encrypt {ct}", f"{label} decrypt {pt}"]

    # SP 800-38A appendix F: CBC, CFB128, OFB and CTR, encrypt sections.
    tokens = pdf_text(v / "nistspecialpublication800-38a.pdf").split()
    sections = {}
    for i, token in enumerate(tokens):
        m = re.fullmatch(r"F\.(\d)\.(\d+)", token)
        if m and i + 1 < len(tokens) and tokens[i + 2] == "Key":
            sections[(int(m.group(1)), int(m.group(2)))] = i
    parsed = {}
    modes = {2: ("cbc", range(1, 7)), 3: ("cfb", range(13, 19)), 4: ("ofb", range(1, 7)), 5: ("ctr", range(1, 7))}
    for major, (mode, numbers) in modes.items():
        for number in numbers:
            i = sections[(major, number)]
            name = tokens[i + 1]
            end = min([j for j in sections.values() if j > i] + [len(tokens)])
            body = tokens[i:end]
            # Text is not always in reading order: the key can be followed by
            # the IV value. Cut the key to its size; for the feedback and
            # counter modes take the IV from the first input block.
            size = int(re.search(r"AES(\d+)", name).group(1)) // 4
            key = hex_after(body, body.index("Key"))[:size]
            if mode == "cbc":
                iv = hex_after(body, body.index("IV"))[:32]
            else:
                iv = body[[j for j in range(len(body) - 1) if body[j:j + 2] == ["Input", "Block"]][0] + 2].lower()
            pts = [body[j + 1].lower() for j in range(len(body) - 1) if body[j] == "Plaintext"]
            cts = [body[j + 1].lower() for j in range(len(body) - 1) if body[j] == "Ciphertext"]
            if not name.endswith("Encrypt"):
                # Decrypt sections repeat the values of the Encrypt section.
                assert (key, iv, pts, cts) == parsed[(major, number - 1)], name
                continue
            assert len(pts) == 4 and len(cts) == 4 and len(iv) == 32, name
            parsed[(major, number)] = (key, iv, pts, cts)
            pt, ct = "".join(pts), "".join(cts)
            label = f"sp800-38a {name}"
            if mode == "cbc":
                lines.append(f'cbc("{label}", "{key}", "{iv}", "{pt}", "{ct}")')
                expected += [f"{label} encrypt {ct}", f"{label} decrypt {pt}", f"{label} in-place {pt}"]
            else:
                lines.append(f'streamCase("{label}", "{mode}", "{key}", "{iv}", "{pt}", "{ct}")')
                expected += [f"{label} encrypt {ct}", f"{label} decrypt {pt}"]

    # McGrew and Viega, "The Galois/Counter Mode of Operation", test
    # cases 1 to 18.
    tokens = stream_text(v / "gcm-revised-spec.pdf").split()
    starts = [i for i in range(len(tokens) - 2) if re.fullmatch(r"TestCase\d+", tokens[i])
              and tokens[i + 1] == "Variable"]
    assert len(starts) == 18, len(starts)
    for n, i in enumerate(starts, 1):
        assert tokens[i] == f"TestCase{n}"
        end = starts[n] if n < len(starts) else len(tokens)
        body = tokens[i:end]
        fields = {}
        for j, token in enumerate(body):
            if token in ("K", "P", "A", "IV"):
                value = hex_after(body, j)
                if value and token not in fields:
                    fields[token] = value
        key, iv, aad, pt = fields["K"], fields["IV"], fields.get("A", ""), fields.get("P", "")
        # The streams draw each table more than once, and "len(C)" also
        # precedes a value. Take the first C row as long as P, then the
        # first 128-bit T after it.
        position = 0
        ct = ""
        if pt:
            position = next(j for j, token in enumerate(body)
                            if token == "C" and body[j - 1] != "len" and len(hex_after(body, j)) == len(pt))
            ct = hex_after(body, position)
        tag = next(hex_after(body, j) for j in range(position, len(body))
                   if body[j] == "T" and len(hex_after(body, j)) == 32)
        assert len(tag) == 32 and len(ct) == len(pt), n
        label = f"gcm spec case {n}"
        lines.append(f'gcm("{label}", "{key}", "{iv}", "{aad}", "{pt}")')
        expected += [f"{label} seal {ct}{tag}", f"{label} open {pt}",
                     f"{label} tag tamper CryptoError.authenticationFailed"]
        if pt:
            expected.append(f"{label} ciphertext tamper CryptoError.authenticationFailed")
        expected.append(f"{label} aad tamper CryptoError.authenticationFailed")

    # CAVP GCM decryption with 128-bit tags: the first passing and the first
    # failing case of selected sections.
    keep = {("0", "0"), ("128", "0"), ("0", "128"), ("104", "160"), ("408", "720")}
    for bits in [128, 192, 256]:
        seen = set()
        for entry in rsp(v / f"gcmtestvectors/gcmDecrypt{bits}.rsp"):
            s = entry["section"]
            if s.get("Taglen") != "128" or (s["PTlen"], s["AADlen"]) not in keep:
                continue
            fail = entry.get("FAIL", False)
            category = (s["IVlen"], s["PTlen"], s["AADlen"], fail)
            if category in seen:
                continue
            seen.add(category)
            label = f"cavp gcmDecrypt{bits} iv{s['IVlen']} pt{s['PTlen']} aad{s['AADlen']} {entry['Count']}"
            sealed = entry["CT"] + entry["Tag"]
            lines.append(f'gcmOpen("{label}", "{entry["Key"]}", "{entry["IV"]}", "{entry["AAD"]}", "{sealed}")')
            expected.append(f"{label} CryptoError.authenticationFailed" if fail else f"{label} {entry['PT']}")

    lines.append("negatives()")
    for n in [0, 1, 15, 17, 23, 25, 31, 33, 64]:
        expected.append(f"aes key {n} CryptoError.invalidKeyLength")
    expected += ["gcm nonce size 0 CryptoError.invalidParameter",
                 "gcm short ciphertext CryptoError.authenticationFailed",
                 "gcm wrong nonce length CryptoError.invalidParameter",
                 "gcm seal wrong nonce length 0",
                 "gcm sizes 12 16",
                 # Test case 1 tag after the prefix byte.
                 "gcm seal keeps prefix 0758e2fccefa7e3061367f1d57a4e7455a"]
    uses = 'use "crypto/aes"\nuse "crypto/cipher"'
    return lines_to_source(uses, CIPHER_HELPERS, lines), expected


def main():
    vectors = Path(sys.argv[1])
    expected = {}
    for name, build in [("hashes", hashes), ("ciphers", ciphers)]:
        source, lines = build(vectors)
        (HERE / f"{name}.run").write_text(source)
        expected[name] = lines
    (HERE / "symmetric_vectors.json").write_text(json.dumps(expected, indent=2) + "\n")
    print({k: len(v) for k, v in expected.items()})


if __name__ == "__main__":
    main()
