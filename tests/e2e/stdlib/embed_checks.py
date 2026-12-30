"""Compile disposable asset trees. Verify results after removing source access."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
FILES = {
    "assets/nested/binary": bytes(range(256)),
    "assets/empty": b"",
    "assets/λ file.txt": "πλ".encode(),
    "assets/a.txt": b"a",
    "assets/nested/.skip": b"inner",
    "assets/_private/hide": b"word",
    "assets/.hidden": b"dot",
    "assets/_under": b"under",
    "assets/a-b": b"b",
    "assets/β": b"x",
}


def expected_lines():
    visible = [p for p in FILES if all(part[0] not in "._" for part in p.split("/"))]
    selected = [p for p in FILES if p.endswith(".txt") or p == "assets/nested/binary"]
    wildcard = [p for p in FILES if p != "assets/nested/.skip"]
    rows = [f"{len(names)} |" + "|".join(sorted(names)) for names in [visible, FILES, selected, wildcard]]
    rows.extend(["assets/nested/binary false 256 0 true 0", "πλ πλ true true", "EmbedError.notFound",
                 "binary 256 false", "0 0", "1 0", "root . true dir"])
    for path in sorted([*visible, "assets", "assets/nested"]):
        base = path.split("/")[-1]
        directory = str(path not in FILES).lower()
        flags = f"{directory} {directory}"
        mode = "file" if path in FILES else "dir"
        rows.append(f"walk {path} {base} {flags} {mode} {mode}")
        rows.append(f"info {base} {len(FILES.get(path, b''))} {flags} {mode} 0 0")
    return [*rows, "FsError.invalid_path", "FsError.not_directory", "EmbedError.invalidPattern"]


def compile_cli(run, root, *args, success=True):
    result = subprocess.run([run, *args], cwd=root, env=dict(os.environ, PATH=""), capture_output=True,
                            text=True, timeout=180)
    if success != (result.returncode == 0):
        raise AssertionError((args, result.returncode, result.stderr[:1200]))
    return result


def check(case, run):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        app = root / "app"
        src = root / "src"
        for name, data in FILES.items():
            target = src / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        program = src / "main.run"
        shutil.copyfile(HERE / "embed.run", program)
        compile_cli(run, root, "fmt", program)
        compile_cli(run, root, "fmt", "--check", program)
        case.assertIn('#embed "assets/*.txt" "assets/nested/binary"\nvar selected embed.Dir', program.read_text())
        case.assertIn("hash", compile_cli(run, root, "tokens", program).stdout)
        case.assertIn("embed_literal", compile_cli(run, root, "ast", program).stdout)
        compile_cli(run, root, "check", "--no-color", src)
        compile_cli(run, root, "build", "--emit-c", "embedded.c", "-o", app, src)
        case.assertIn("static const char g_", (root / "embedded.c").read_text())
        wasm = root / "app.wasm"
        compile_cli(run, root, "build", "--target", "wasm32-wasi", "-o", wasm, src)
        src.rename(root / "moved")
        for command in ([app], ["node", "--no-warnings", ROOT / "tests/linker/wasi_command.cjs", wasm]):
            result = subprocess.run(command, cwd=root, text=True, capture_output=True, timeout=30)
            case.assertEqual((result.returncode, result.stderr), (0, ""))
            case.assertEqual(result.stdout.splitlines(), expected_lines())
            for action in ["write", "grow", "mutate"]:
                failed = subprocess.run([*command, action], cwd=root, text=True, capture_output=True, timeout=15)
                case.assertNotEqual(failed.returncode, 0)
                case.assertIn("read-only", failed.stderr)
        patterns = json.loads((HERE / "embed_glob.json").read_text())
        invalid = ["[", "\\", "[]", "[^]", "[a-]", "[-]", "[b-\\]", "never/[", "x[]"]
        result = subprocess.check_output([app, *patterns, *invalid], text=True, cwd=root, timeout=30)
        rows = ["|".join(["ok", *names]) for names in patterns.values()]
        case.assertEqual(result.splitlines(), rows + ["EmbedError.invalidPattern"] * len(invalid))


def invalid_inputs(case, run):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        src = root / "main.run"
        target = root / "out"
        (root / "empty").mkdir()
        (root / "empty/.dot").write_text("ignored")
        (root / "one.txt").write_text("first")
        (root / "two.txt").write_text("second")
        with (root / "oversize").open("wb") as f:
            f.truncate((256 << 20) + 1)
        (root / "link").symlink_to("one.txt")
        (root / "dir-link").symlink_to("empty", target_is_directory=True)
        os.mkfifo(root / "fifo")
        for pattern, ty, error in [
            ('"none"', "string", "no matching files"),
            ('".."', "string", "invalid relative path"),
            ('"./x"', "[]byte", "invalid relative path"),
            ('"x//file"', "string", "invalid relative path"),
            ('"/one.txt"', "string", "invalid relative path"),
            ('"C:/one.txt"', "string", "invalid path"),
            ('"["', "string", "invalid pattern"),
            ('"empty"', "embed.Dir", "no matching files"),
            ('"one.txt"', "int", "requires string"),
            ('"one.txt" "two.txt"', "embed.File", "expected one pattern"),
            ('"*.txt"', "[]byte", "exactly one regular file"),
            ('"one.txt" "*.txt"', "embed.Dir", "duplicate file"),
            ('"link"', "embed.File", "non-regular input"),
            ('"dir-link/.dot"', "embed.Dir", "non-regular input"),
            ('"fifo"', "string", "non-regular input"),
            ('"oversize"', "[]byte", "256 MiB total limit"),
        ]:
            with case.subTest(pattern=pattern):
                src.write_text(f'package main\nuse "embed"\n#embed {pattern}\nvar x {ty}\npub fun main() {{}}\n')
                result = compile_cli(run, root, "check", "--no-color", src, success=False)
                case.assertIn(error, result.stderr)
                case.assertIn("main.run:3:1", result.stderr)
                failed = compile_cli(run, root, "build", "-o", target, src, success=False)
                case.assertIn(error, failed.stderr)
                case.assertFalse(target.exists())
        for declaration in ["#embed\nvar data string", '#embed "one.txt"\nlet data = 1',
                            '#embed "one.txt"\nvar data string = "a"', '#embed "one.txt"\n\nvar data string']:
            src.write_text(f"package main\n{declaration}\npub fun main() {{}}\n")
            result = compile_cli(run, root, "check", "--no-color", src, success=False)
            case.assertIn("#embed", result.stderr)
