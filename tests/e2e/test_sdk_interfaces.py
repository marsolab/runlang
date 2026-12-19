"""Check SDK interface identity, emitted method calls and native behavior."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
RUN = Path(os.environ.get("RUN_COMPILER", ROOT / "zig-out/bin/run")).resolve()
PREFIX = Path(os.environ.get("RUN_RUNTIME_PREFIX", RUN.parent.parent)).resolve()


class SdkInterfaces(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.prefix = PREFIX
        self.app = self.root / "app"
        self.app.mkdir()
        self.code = self.root / "program.c"

    def cli(self, *args, error=None):
        result = subprocess.run(
            [RUN, *args, "--runtime-prefix", self.prefix, self.app],
            cwd=self.root, capture_output=True, text=True, timeout=90,
            env=dict(os.environ, PATH="") if "--backend=native" in args else None,
        )
        self.assertEqual(result.returncode, int(error is not None), (args, result.stderr))
        if error:
            self.assertIn(error, result.stderr)
            self.assertEqual(result.stdout, "")
        return result.stdout

    def executable(self, source, expected, *methods):
        (self.app / "main.run").write_text(source)
        self.cli("check", "--no-color")
        ir = self.cli("ir", "--no-color")
        self.assertIn("interface_call", ir)
        for method in methods:
            self.assertIn("run_interface_" + method + "[", ir)
        binary = self.root / ("program.exe" if os.name == "nt" else "program")
        for flags in ([], ["--backend=native"], ["--backend=native", "--no-dce"]):
            with self.subTest(build=flags):
                binary.unlink(missing_ok=True)
                self.cli("build", *flags, "-o", binary)
                result = subprocess.run([binary], cwd=self.root, capture_output=True, text=True, timeout=15)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected, ""))

    def reject(self, message):
        self.code.unlink(missing_ok=True)
        self.cli("check", "--no-color", error=message)
        self.cli("ir", "--no-color", error=message)
        self.cli("build", "--emit-c-only", self.code, error=message)
        self.assertFalse(self.code.exists())
        obj = self.root / "rejected.o"
        self.cli("build", "--backend=native", "-c", "-o", obj, error=message)
        self.assertFalse(obj.exists())

    def test_file_and_byte_interfaces(self):
        self.executable("""package main
use "io"
use "io/fs"
use "fmt"

Store struct { implements (fs.FS) }
Handle struct { implements (fs.File, io.ByteReader, io.ByteWriter)
    value byte
}

pub fun (s Store) open(name string) !fs.File {
    var f fs.File = Handle{value: name[0]}
    return f
}
pub fun (h Handle) stat() !fs.FileInfo {
    var info fs.FileInfo
    return info
}
pub fun (h Handle) read(buf []byte) !int { return int(h.value) }
pub fun (h Handle) close() !void {}
pub fun (h @Handle) readByte() !byte { return h.value }
pub fun (h &Handle) writeByte(b byte) !void { h.value = b }

fun throughFile(s fs.FS) !int {
    f := try s.open("A")
    var reader io.Reader = f
    return reader.read("")
}
fun throughBytes(w io.ByteWriter, r io.ByteReader) !byte {
    try w.writeByte(42)
    return r.readByte()
}
pub fun main() {
    var h Handle
    store := Store{}
    switch throughFile(store) {
        .ok(n) :: { fmt.println(n) },
        .err(e) :: { fmt.println(e) },
    }
    switch throughBytes(&h, @h) {
        .ok(n) :: { fmt.println(int(n)) },
        .err(e) :: { fmt.println(e) },
    }
}
""", "65\n42\n", "io/fs.FS.open", "io.Reader.read", "io.ByteWriter.writeByte", "io.ByteReader.readByte")

    def test_stringer_key_and_wrapped_error(self):
        self.executable("""package main
use "crypto"
use "errors"
use "fmt"

Word struct { implements (fmt.Stringer, crypto.PublicKey, errors.Error)
    text string
}
Key struct { implements (crypto.Signer, errors.Wrapper) }

pub fun (w Word) string() string { return w.text }
pub fun (w Word) bytes() []byte { return w.text }
pub fun (w Word) message() string { return w.text }
pub fun (k @Key) publicKey() crypto.PublicKey { return Word{text: "key"} }
pub fun (k @Key) sign(msg []byte) ![]byte { return errors.new("key error") }
pub fun (k @Key) unwrap() errors.Error? {
    var e errors.Error = Word{text: "wrapped"}
    return e
}
fun keyText(k crypto.PublicKey) string { return k.bytes() }

pub fun main() {
    label := fmt.Stringer(Word{text: "word"})
    k := Key{}
    signer := crypto.Signer(@k)
    var wrapper errors.Wrapper = @k
    fmt.println(label.string(), keyText(signer.publicKey()))
    switch signer.sign("data") {
        .ok(data) :: { fmt.println(len(data)) },
        .err(e) :: { fmt.println(e) },
    }
    switch wrapper.unwrap() {
        .some(e) :: { fmt.println(e.message()) },
        .null :: { fmt.println("none") },
    }
}
""", "word key\nkey error\nwrapped\n", "fmt.Stringer.string", "crypto.Signer.publicKey",
                        "crypto.PublicKey.bytes", "errors.Wrapper.unwrap", "errors.Error.message")

    def test_hash_signature_and_writer_projection(self):
        source = """package main
use "crypto"
use "hash"
use "io"
use "fmt"

Digest struct { implements (crypto.Hash, hash.Hash32, hash.Hash64)
    state int
}
pub fun (d &Digest) write(data []byte) !int {
    d.state = d.state + len(data)
    return len(data)
}
pub fun (d @Digest) sum(buf []byte) []byte { return buf }
pub fun (d &Digest) reset() { d.state = 0 }
pub fun (d @Digest) size() int { return d.state }
pub fun (d @Digest) blockSize() int { return 64 }
pub fun (d @Digest) sum32() u32 { return d.state + 32 }
pub fun (d @Digest) sum64() u64 { return d.state + 64 }
fun project(h crypto.Hash) io.Writer { return h }

pub fun main() {
    var d Digest
    a := hash.Hash32(&d)
    b := hash.Hash64(&d)
    w := project(&d)
    switch w.write("abc") {
        .ok(n) :: { fmt.println(n, int(a.sum32()), int(b.sum64())) },
        .err(e) :: { fmt.println(e) },
    }
    a.reset()
    fmt.println(b.size(), d.state)
}
"""
        self.executable(source, "3 35 67\n0 0\n", "io.Writer.write", "hash.Hash32.sum32", "hash.Hash64.sum64")
        (self.app / "main.run").write_text(source.replace("sum64() u64", "sum64() u32"))
        self.reject("method sum64 has wrong signature")

    def test_sdk_file_scopes_and_visibility(self):
        self.prefix = self.root / "sdk"
        lib = self.prefix / "share/run/stdlib"
        for directory in ("bridge", "left/item", "right/item", "record"):
            (lib / directory).mkdir(parents=True)
        (lib / "packages.txt").write_text("bridge\nleft/item\nright/item\n+record\n")
        for side in ("left", "right"):
            (lib / side / "item/types.run").write_text("package item\npub type View interface { get() int }\n")
        (lib / "record/model.run").write_text("package record\npub type Id struct { pub number int }\n")
        (lib / "bridge/a.run").write_text("""package bridge
use "left/item"
use "record"
pub type Read interface { read(src @item.View, keys []record.Id) ![]item.View }
type Hidden interface { close() !void }
pub let unreachableSdkGlobal = unreachableSdkFunction()
pub fun unreachableSdkFunction() int { return missingNativeImplementation() }
""")
        (lib / "bridge/b.run").write_text("""package bridge
use "right/item"
pub Write interface { write(dst &item.View, src Read) !int }
""")
        (self.app / "a.run").write_text("""package main
use "bridge"
use "left/item"
use "record"
Thing struct { implements (bridge.Read, bridge.Write) }
pub fun (t Thing) read(src @item.View, keys []record.Id) ![]item.View { return alloc([]item.View, 0) }
pub fun main() {}
""")
        other = """package main
use "bridge"
use "right/item"
pub fun (t Thing) write(dst &item.View, src bridge.Read) !int { return 1 }
"""
        sibling = self.app / "b.run"
        sibling.write_text(other)
        self.cli("check", "--no-color")
        self.assertNotIn("unreachableSdk", self.cli("ir", "--no-color", "--no-dce"))
        self.cli("build", "--no-dce", "--emit-c-only", self.code)
        first = self.code.read_bytes()
        self.assertNotIn(b"unreachableSdk", first)
        self.code.unlink()
        self.cli("build", "--no-dce", "--emit-c-only", self.code)
        self.assertEqual(first, self.code.read_bytes())
        sibling.write_text(other.replace("right/item", "left/item"))
        self.reject("method write has wrong signature")
        sibling.write_text(other.replace("&item.View", "@item.View"))
        self.reject("method write has wrong signature")
        sibling.write_text(other + "fun hidden(x bridge.Hidden) {}\n")
        self.reject("'bridge.Hidden' is private")


if __name__ == "__main__":
    unittest.main()
