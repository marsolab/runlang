"""Check shipped sources, invalid function bodies, and public library contracts."""

import argparse
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[2]
FUNCTION_BODY = re.compile(r"^(?:(?:inline|pub) )*fun [^\n{}]*\{[ \t]*\n", re.MULTILINE)


def mutate(source, expression):
    statement = f"    let mutation int = {expression}\n"
    body = FUNCTION_BODY.search(source)
    if not body:
        # Tables, types and intrinsic declarations have no body to edit.
        return source + "\nfun semanticMutationProbe() {\n" + statement + "}\n"
    return source[:body.end()] + statement + source[body.end():]


def verify(compiler, prefix, source_root):
    paths = sorted(p for p in source_root.rglob("*.run") if not p.name.endswith("_test.run"))
    if not paths:
        raise AssertionError(f"no library sources under {source_root}")
    packages = sorted({path.parent for path in paths})
    command = [compiler, "check", "--no-color"]
    if prefix:
        command.extend(["--runtime-prefix", prefix])

    def check(path, expected=None, *, mutated=None):
        proc = subprocess.run([*command, path], capture_output=True, text=True, timeout=90)
        if proc.returncode != int(expected is not None) or (expected and expected not in proc.stderr):
            raise AssertionError(f"{path}: exit {proc.returncode}; expected {expected!r}: {proc.stderr}")
        if mutated and f"{mutated.name}:" not in proc.stderr:
            raise AssertionError(f"{mutated}: diagnostic reported for the wrong source: {proc.stderr}")

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        # Sibling files share declarations. Check each complete package,
        # then change just one file at a time in a private copy.
        library = root / "library"
        shutil.copytree(source_root, library, ignore=shutil.ignore_patterns("*_test.run"))
        for package in packages:
            check(package)
        for path in paths:
            target = library / path.relative_to(source_root)
            source = path.read_text()
            for expression, expected in (
                ('"wrong type"', "expected 'int', got 'string'"),
                ("unresolvedSemanticTestName", "undefined reference to 'unresolvedSemanticTestName'"),
            ):
                target.write_text(mutate(source, expression))
                check(target.parent, expected, mutated=target)
            target.write_text(source)

        consumer = root / "consumer.run"
        consumer.write_text("""package consumer
use "crypto"
use "crypto/ed25519"
use "crypto/rsa"
use "crypto/ecdsa"
use "context"
use "metrics"

fun asSigner(key @rsa.PrivateKey) crypto.Signer { return key }
fun asPublic(key @ed25519.PrivateKey) crypto.PublicKey { return key.public() }
fun asConcrete(key @ecdsa.PrivateKey) ecdsa.PublicKey { return key.concretePublic() }
fun parseKey(encoded []byte) !ed25519.PublicKey { return ed25519.newPublicKey(encoded) }
fun remove(values map[string]int, key string) bool { return delete(values, key) }
fun exerciseCancellation() {
    var task = context.withCancel(context.empty())
    task.cancel()
    task.cancel()
}
fun observe(name string) u64 {
    var counter = metrics.newCounter(name)
    counter.inc()
    return counter.get()
}
""")
        check(consumer)
        with consumer.open("a") as out:
            out.write("fun privateField(key ed25519.PublicKey) []byte { return key.data }\n")
        check(consumer, "'PublicKey.data' is private")
    print(f"Checked {len(paths)} sources in {len(packages)} packages, rejected {2 * len(paths)} semantic mutations, "
          "public API and privacy checks passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT / "zig-out/bin/run")
    parser.add_argument("--runtime-prefix", type=Path)
    parser.add_argument("--stdlib", type=Path, default=ROOT / "src/library")
    args = parser.parse_args()
    verify(args.compiler.resolve(), args.runtime_prefix, args.stdlib)
