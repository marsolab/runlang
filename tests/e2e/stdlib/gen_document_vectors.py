"""Pack the two offline corpora from clean, pinned upstream checkouts.

Usage: python3 gen_document_vectors.py /path/to/toml-test /path/to/yaml-test-suite
The YAML data branch lacks a license file. Fetch the pinned main commit
listed below into the same checkout before regenerating.
"""
import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
TOML_REV = "ce08da1ddb075d1c7596d663c7fcba9a2ae02c5c"  # toml-lang/toml-test v2.2.0
YAML_REV = "6ad3d2c62885d82fc349026c136ef560838fdf3d"  # yaml/yaml-test-suite data
YAML_LICENSE = "da267a5c4782e7361e82889e76c0dc7df0e1e870"  # yaml/yaml-test-suite main

# Run accepts core tags plus binary, requires scalar keys and rejects
# duplicates after conversion. Each unsupported case asserts its error.
TAGS = set("2XXW 5TYM 6CK3 6WLZ 7FWL 9WXW C4HZ CC74 CUP7 J7PZ M5C3 P76L UGM3 Z67P Z9M4".split())
COMPLEX_KEYS = set("4FJ6 6BFJ 6PBE 9MMW KK5P LX3P M2N8/00 M2N8/01 M5DY Q9WF RZP5 SBG9 V9D5 X38W XW4D".split())

# These examples have no in.json. Translate test.event to Run's scalar
# key convention. Each outer array is the stream of documents.
EMPTY = {"null": None}
OMITTED = {
    "4ABK": [{"unquoted": "separate", "http://foo.com": None, "omitted value": None}],
    "6M2F": [{"a": "b", "null": "a"}],
    "CFD4": [[[{"null": "empty key"}], [{"null": "another empty key"}]]],
    "DFF7": [{"explicit": "entry", "implicit": "entry", **EMPTY}],
    "FH7J": [["", {"null": "a", "b": ""}, {"": None}]],
    "FRK4": [{"foo": None, "null": "bar"}],
    "NHX8": [EMPTY],
    "NKF9": [{"key": "value", "null": "empty key"}] * 2 + [EMPTY, EMPTY],
    "PW8X": [[None, "a", {"null": "a", "b": None}, EMPTY, EMPTY, EMPTY]],
    "S3PD": [{"plain key": "in-line value", **EMPTY, "quoted key": ["entry"]}],
    "SM9W/01": [EMPTY],
    "UKK6/00": [[EMPTY]],
    "UKK6/02": [""],
}


def verify(root, revision):
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    if head != revision or subprocess.check_output(["git", "status", "--porcelain"], cwd=root):
        raise ValueError(f"expected clean checkout {revision} at {root}")


def row(name, path, **data):
    source = path.read_bytes()
    try:
        payload = {"input": source.decode("utf-8")}
    except UnicodeDecodeError:
        payload = {"hex": source.hex()}
    return {"id": name, **payload, **data}


def toml(root):
    for name in (root / "files-toml-1.0.0").read_text().splitlines():
        if name.endswith(".toml"):
            path = root / name
            if name.startswith("invalid/"):
                yield row(name, path, invalid=True)
            else:
                yield row(name, path, value=json.loads(path.with_suffix(".json").read_bytes()))


def documents(source):
    decoder = json.JSONDecoder()
    text = source.strip()
    while text:
        value, end = decoder.raw_decode(text)
        yield value
        text = text[end:].strip()


def yaml(root):
    for path in sorted(root.rglob("in.yaml")):
        name = path.parent.relative_to(root).as_posix()
        if not re.fullmatch(r"[A-Z0-9]{4}(/\d+)?", name):
            continue  # The name/ and tags/ indexes point to the same cases.
        if (path.parent / "error").exists():
            yield row(name, path, invalid=True)
        elif name in TAGS:
            yield row(name, path, error="unsupported_tag")
        elif name in COMPLEX_KEYS:
            yield row(name, path, error="type_mismatch")
        elif name == "2JQS":
            yield row(name, path, error="duplicate_key")
        elif name in OMITTED:
            yield row(name, path, docs=OMITTED[name])
        else:
            docs = list(documents((path.parent / "in.json").read_text(encoding="utf-8")))
            if name == "565N":
                yield row(name, path, binary=docs[0])
            else:
                yield row(name, path, docs=docs)


def save(folder, rows, total, invalid, license_text):
    if len(rows) != total or len({r["id"] for r in rows}) != total or sum("invalid" in r for r in rows) != invalid:
        raise ValueError(f"unexpected inventory for {folder}")
    dest = HERE / folder
    dest.mkdir(exist_ok=True)
    (dest / "LICENSE").write_bytes(license_text)
    data = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows)
    (dest / "cases.jsonl").write_bytes(data.encode("ascii"))


if __name__ == "__main__":
    toml_root, yaml_root = map(Path, sys.argv[1:])
    verify(toml_root, TOML_REV)
    verify(yaml_root, YAML_REV)
    license_data = subprocess.check_output(["git", "show", YAML_LICENSE + ":License"], cwd=yaml_root)
    save("toml_suite", list(toml(toml_root / "tests")), 679, 474, (toml_root / "LICENSE").read_bytes())
    save("yaml_suite", list(yaml(yaml_root)), 402, 94, license_data)
