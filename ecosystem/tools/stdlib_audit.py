#!/usr/bin/env python3
"""Audit the standard library for stubs and functions that native code cannot call.

For every package in src/library/packages.txt the script

1. enumerates public declarations (functions, methods, types, globals) with
   file:line,
2. classifies each function body with source heuristics (empty, constant
   return, ignored inputs, pass-through, explicit "unsupported" error,
   TODO/placeholder comments), and
3. generates native probe programs that call every public function and method
   and builds them with `run build` and an empty PATH. A package probe that
   fails is split into one probe per function, so each function gets its
   own native diagnostic (for example "unsupported external function in
   native code" for a contract-only declaration).

The probes only need to compile. Nothing is executed. The compiler resolves
`use` paths against its own installed copy (`<prefix>/share/run/stdlib`), so
pass the `--run` built from the checkout being audited (`make build` refreshes
`zig-out/share/run/stdlib`).

Usage from the repository root:
    python3 ecosystem/tools/stdlib_audit.py [--root REPO] [--run zig-out/bin/run] [--out DIR]
        [--jobs 4] [--package encoding/base64 ...] [--no-probe] [--markdown FILE]
        [--baseline docs/stdlib/api-baseline.tsv] [--require-callable] [--check-regressions]
    python3 ecosystem/tools/stdlib_audit.py --verify-replay ORIGINAL/stdlib_audit.json

The compiler defaults to RUN_COMPILER or zig-out/bin/run. The separate
stdlib_coverage.json summarizes public, internal and baseline entry points.
The baseline tracks names, independent of receiver mutability and additions.
--require-callable fails if any selected probe fails or an original public
entry point disappears. This gate measures compilation only.

The JSON report is written to DIR/stdlib_audit.json (default
.zig-cache/stdlib_audit). Per-function statuses:

    implemented    probe compiles and no heuristic flag
    stub           body ignores its inputs or returns a constant/empty value
    partial        body does real work but carries TODO/simplified markers,
                   ignores some inputs or returns an explicit unsupported error
                   on some path
    contract-only  native probe reports that the declaration has no native body
    unknown        the probe could not be generated or type-checked

Heuristic statuses are leads for manual review, not verdicts.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STDLIB = ROOT / "src/library"
BASELINE = ROOT / "docs/stdlib/api-baseline.tsv"
ORIGINAL_HASH = "19b152832e446e7b68ac89b304f66f5520ee508fba9b6392f5722640d444ff9e"
ORIGINAL_TYPES = "9f2ee6e0943ac95839d1d507b121367d7a891415221555d8e14fd779d2127b4d"
HISTORY = BASELINE.with_name("original-diagnostics.json")
PROGRESS = BASELINE.with_name("compile-progress.json")
CHANGES = BASELINE.with_name("api-changes.json")


def set_root(root: Path) -> None:
    """Audit another checkout's stdlib (for example an in-flight worktree)."""
    global ROOT, STDLIB
    ROOT, STDLIB = root, root / "src/library"

MARKER = re.compile(
    r"\b(TODO|FIXME|XXX|simplif\w*|placeholder|stub\w*|not (yet )?implemented|unimplemented|"
    r"in a (real|full|complete) implementation|real implementation|would (happen|be|go|need)|for now|"
    r"not supported|unsupported|approximat\w*|pending|no-?op|dummy|fake|canned|hard-?coded|mock\w*)\b",
    re.I,
)
CONST_RETURN = re.compile(
    r"""^return\s*(
        ""|''|0|0\.0|-1|1|false|true|null|nil|
        alloc\(\s*[^,()]+(\([^()]*\))?\s*,\s*0\s*\)|
        alloc\(\s*map\[[^\]]+\][^,()]*\)|
        [A-Za-z_][\w.]*\{\s*\}|
        \.\w+|
        \.ok\(\s*(""|0|false|true|null|alloc\([^()]*\)|[A-Za-z_][\w.]*\{\s*\})?\s*\)|
        -?[0-9][0-9_.xXa-fA-F]*|
        "[^"\n]*"
    )?\s*$""",
    re.X,
)
ERROR_RETURN = re.compile(r"^return\s+(error\.\w+|\.\w+|\.err\(.*\)|[A-Z]\w*\.\w+)\s*$")
IDENT = re.compile(r"[A-Za-z_]\w*")


@dataclass
class Decl:
    package: str
    kind: str  # function, method, type, global
    name: str
    file: str
    line: int
    signature: str
    receiver: str = ""
    receiver_type: str = ""
    params: list = field(default_factory=list)
    result: str = ""
    body_lines: int = 0
    flags: list = field(default_factory=list)
    heuristic: str = ""
    native: str = ""  # ok, or the first native diagnostic of the probe
    native_state: str = ""
    status: str = ""


def catalog():
    entries = []
    for line in (STDLIB / "packages.txt").read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        source = line.startswith("+")
        entries.append((line.lstrip("+"), "source" if source else "runtime"))
    return entries


def strip_comments(text: str) -> tuple[str, list[str]]:
    """Remove // and /* */ comments outside string literals; return comments."""
    out, comments, i, n = [], [], 0, len(text)
    while i < n:
        c = text[i]
        if c == '"' or c == "'" or c == "`":
            j = i + 1
            while j < n and text[j] != c:
                if text[j] == "\\" and c != "`":
                    j += 1
                if c != "`" and text[j] == "\n":
                    break
                j += 1
            out.append(text[i:j + 1])
            i = j + 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            comments.append(text[i:j])
            out.append(" " * (j - i))
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            comments.append(text[i:j])
            out.append("".join("\n" if ch == "\n" else " " for ch in text[i:j]))
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out), comments


def match_brace(code: str, start: int) -> int:
    depth, i, n = 0, start, len(code)
    while i < n:
        c = code[i]
        if c == '"' or c == "'" or c == "`":
            j = i + 1
            while j < n and code[j] != c:
                if code[j] == "\\" and c != "`":
                    j += 1
                j += 1
            i = j + 1
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return n - 1


def body_brace(code: str, start: int) -> int:
    """Find the body's `{`, skipping `struct { ... }` in a result type."""
    i = start
    while True:
        brace = code.find("{", i)
        if brace < 0:
            return len(code)
        if re.search(r"\b(struct|interface)\s*$", code[i:brace]):
            i = match_brace(code, brace) + 1
            continue
        return brace


def split_top(text: str, sep: str = ",") -> list[str]:
    parts, depth, cur = [], 0, []
    for c in text:
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        if c == sep and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
    if "".join(cur).strip():
        parts.append("".join(cur))
    return [p.strip() for p in parts]


def close_paren(text: str, start: int) -> int:
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return i
    return -1


def parse_params(text: str) -> list[tuple[str, str]]:
    """Parse `a, b int, c []byte` into [(name, type)], Go-style grouping."""
    items = split_top(text)
    params, pending = [], []
    for item in items:
        bits = item.split(None, 1)
        if len(bits) == 1:
            pending.append(bits[0])
            continue
        name, ty = bits
        for p in pending:
            params.append((p, ty.strip()))
        pending = []
        params.append((name, ty.strip()))
    for p in pending:  # unnamed parameters: type only
        params.append(("_", p))
    return params


SIG = re.compile(r"^(?:inline\s+)?pub\s+fun\s+(\(([^)]*)\)\s*)?([A-Za-z_]\w*)\s*\(")
TYPE = re.compile(r"^pub\s+(?:type\s+)?([A-Z_a-z]\w*)\b(.*)$")
GLOBAL = re.compile(r"^pub\s+(var|let|const)\s+([A-Za-z_]\w*)")


def scan_package(name: str) -> tuple[list[Decl], set[str], list[str]]:
    pkg_dir = STDLIB / name
    decls, local_types, uses = [], set(), []
    files = sorted(p for p in pkg_dir.glob("*.run") if not p.name.endswith("_test.run"))
    for path in files:
        raw = path.read_text()
        code, _ = strip_comments(raw)
        rel = path.relative_to(ROOT).as_posix()
        line_starts = [0]
        for m in re.finditer("\n", code):
            line_starts.append(m.end())
        for m in re.finditer(r'^use\s+"([^"]+)"(?:\s+as\s+(\w+))?', code, re.M):
            uses.append(m.group(1))
        for lineno, start in enumerate(line_starts, 1):
            end = code.find("\n", start)
            line = code[start:end if end >= 0 else len(code)].rstrip()
            prefix = 0
            if line.startswith("inline pub "):
                prefix = len("inline ")
                line = line[prefix:]
            elif not line.startswith("pub "):
                continue
            gm = GLOBAL.match(line)
            if gm:
                decls.append(Decl(name, "global", gm.group(2), rel, lineno, line.strip()))
                continue
            sm = SIG.match(line)
            if sm:
                open_paren = start + prefix + sm.end() - 1
                close = close_paren(code, open_paren)
                intrinsic = (name == "unsafe" and sm.group(3) in {"sizeof", "alignof", "offsetof"}
                             and "{" not in line)
                brace = (start + prefix + len(line)) if intrinsic else body_brace(code, close + 1)
                result = code[close + 1:brace].strip()
                params = parse_params(code[open_paren + 1:close])
                body_end = brace if intrinsic else match_brace(code, brace)
                body = code[brace + 1:body_end]
                receiver, receiver_type = "", ""
                if sm.group(2):
                    rbits = sm.group(2).split(None, 1)
                    receiver = rbits[0] if len(rbits) == 2 else ""
                    receiver_type = rbits[-1].strip()
                d = Decl(name, "method" if receiver_type else "function", sm.group(3), rel, lineno,
                         code[start:brace].strip(), receiver, receiver_type,
                         [list(p) for p in params], result)
                raw_body = raw[brace + 1:body_end]
                doc = doc_comment(raw, start)
                if intrinsic:
                    d.heuristic, d.flags = "intrinsic", ["compiler-intrinsic"]
                else:
                    classify(d, body, raw_body, doc)
                decls.append(d)
                continue
            tm = TYPE.match(line)
            if tm:
                local_types.add(tm.group(1))
                decls.append(Decl(name, "type", tm.group(1), rel, lineno, line.strip()))
    return decls, local_types, sorted(set(uses))


def doc_comment(raw: str, start: int) -> str:
    lines = raw[:start].splitlines()
    doc = []
    for line in reversed(lines):
        if line.strip().startswith("//"):
            doc.append(line.strip())
        else:
            break
    return "\n".join(reversed(doc))


def classify(d: Decl, body: str, raw_body: str, doc: str) -> None:
    stmts = [s.strip() for s in re.split(r"[\n;]", body) if s.strip()]
    d.body_lines = len(stmts)
    names = {p[0] for p in d.params if p[0] != "_"}
    if d.receiver:
        names.add(d.receiver)
    used = set(IDENT.findall(body))
    flags = []
    marks = sorted({m.group(0).lower() for m in MARKER.finditer(raw_body)})
    marks_doc = sorted({m.group(0).lower() for m in MARKER.finditer(doc)})
    if not stmts:
        flags.append("empty-body")
    elif len(stmts) == 1 and CONST_RETURN.match(stmts[0]):
        flags.append("constant-return")
    elif len(stmts) == 1 and ERROR_RETURN.match(stmts[0]):
        flags.append("error-return")
    if stmts and len(stmts) == 1 and stmts[0].startswith("return ") and stmts[0][7:].strip() in names:
        flags.append("pass-through")
    ignored = sorted(n for n in names if n not in used)
    if names and not (names - set(ignored)) and stmts:
        flags.append("ignores-all-inputs")
    elif ignored and stmts:
        flags.append("ignores:" + ",".join(ignored))
    if marks:
        flags.append("marker:" + ",".join(marks))
    if marks_doc:
        flags.append("doc-marker:" + ",".join(marks_doc))
    if re.search(r"alloc\(\s*\[\][^,]+,\s*0\s*,\s*\w+\s*\)", body) and "append" not in body:
        flags.append("reserve-only-buffer")
    d.flags = flags
    stubby = {"empty-body", "constant-return", "pass-through"}
    if stubby & set(flags) and (names or d.result):
        d.heuristic = "stub"
    elif "ignores-all-inputs" in flags and d.body_lines <= 3:
        d.heuristic = "stub"
    elif "error-return" in flags:
        d.heuristic = "stub"
    elif marks or "reserve-only-buffer" in flags or any(f.startswith("ignores:") for f in flags):
        d.heuristic = "partial"
    else:
        d.heuristic = "implemented"


# ---------------------------------------------------------------- probes


def qualify(ty: str, alias: str, local: set[str]) -> str:
    def repl(m):
        word = m.group(0)
        start = m.start()
        if start > 0 and ty[start - 1] == ".":
            return word
        return f"{alias}.{word}" if word in local else word
    return IDENT.sub(repl, ty)


def zero_arg(ty: str, idx: int, alias: str, local: set[str], prelude: list[str]) -> str:
    ty = ty.strip()
    if ty.startswith("..."):
        return ""
    var = f"a{idx}"
    if ty[:1] in "&@" and not ty[1:2] in "[":
        inner = qualify(ty[1:], alias, local)
        prelude.append(f"    var {var} {inner}")
        return f"&{var}"
    if ty.startswith("map["):
        prelude.append(f"    var {var} = alloc({qualify(ty, alias, local)})")
        return var
    prelude.append(f"    var {var} {qualify(ty, alias, local)}")
    return var


# These public methods are reached through the result of a public factory.
# A declaration such as "var r cipher.GCM" is illegal outside the package.
FACTORIES = {
    ("crypto/chacha20poly1305", "AEAD"): 'try chacha20poly1305.new("0123456789abcdef0123456789abcdef")',
    ("crypto/cipher", "GCM"): "try cipher.newGCM(block)",
    ("crypto/cipher", "CTRStream"): 'cipher.newCTR(block, "0123456789abcdef")',
    ("crypto/cipher", "CBCEncrypter"): 'cipher.newCBCEncrypter(block, "0123456789abcdef")',
    ("crypto/cipher", "CBCDecrypter"): 'cipher.newCBCDecrypter(block, "0123456789abcdef")',
    ("crypto/cipher", "OFBStream"): 'cipher.newOFB(block, "0123456789abcdef")',
    ("crypto/cipher", "CFBEncrypter"): 'cipher.newCFBEncrypter(block, "0123456789abcdef")',
    ("crypto/cipher", "CFBDecrypter"): 'cipher.newCFBDecrypter(block, "0123456789abcdef")',
}


def call_text(d: Decl, alias: str, local: set[str], idx: int) -> tuple[list[str], str]:
    # Intrinsics taking types and compile-time literals cannot use zero
    # variables for these arguments. Exercise their documented call syntax.
    intrinsic = {
        ("simd", "shuffle"): "simd.shuffle(v4f32{1.0, 2.0, 3.0, 4.0}, 3, 2, 1, 0)",
        ("simd", "broadcast"): "simd.broadcast(v4f32, 1.0)",
        ("unsafe", "alignof"): "unsafe.alignof(v4i32)",
        ("unsafe", "sizeof"): "unsafe.sizeof(int)",
        ("unsafe", "offsetof"): 'unsafe.offsetof(AuditLayout, "value")',
        ("unsafe", "ptr"): "unsafe.ptr([]byte{1})",
    }.get((d.package, d.name))
    if intrinsic and d.kind == "function":
        return [], f"    let x{idx} = {intrinsic}"
    prelude: list[str] = []
    args = []
    for i, (_, ty) in enumerate(d.params):
        a = zero_arg(ty, idx * 16 + i, alias, local, prelude)
        if a:
            args.append(a)
    if d.kind == "method":
        rt = d.receiver_type.lstrip("&@").strip()
        recv = f"r{idx}"
        factory = FACTORIES.get((d.package, rt))
        if factory:
            prelude.append(f"    var {recv} = {factory}")
        else:
            prelude.append(f"    var {recv} {alias}.{rt}")
        callee = f"{recv}.{d.name}"
    else:
        callee = f"{alias}.{d.name}"
    call = f"{callee}({', '.join(args)})"
    result = d.result.strip()
    if result in ("", "!", "!void", "void"):
        stmt = f"    {call}" if result in ("", "void") else f"    let x{idx} = {call}"
    else:
        stmt = f"    let x{idx} = {call}"
    return prelude, stmt


def probe_source(package: str, decls: list[Decl], local: set[str], uses: list[str]) -> tuple[str, dict]:
    # `use` has no alias form: the package is referenced by its last element.
    alias = package.rsplit("/", 1)[-1]
    imports = [f'use "{package}"']
    base = package.rsplit("/", 1)[-1]
    for u in uses:
        if u != package and u.rsplit("/", 1)[-1] != base:
            imports.append(f'use "{u}"')
    via_factory = any((package, d.receiver_type.lstrip("&@").strip()) in FACTORIES for d in decls)
    if via_factory and package == "crypto/cipher" and "crypto/aes" not in uses:
        imports.append('use "crypto/aes"')
    lines = ["package main", ""] + imports + [""]
    if package == "unsafe":
        lines += ["AuditLayout struct { tag byte, value int }", ""]
    if via_factory:
        lines += ["pub fun main() {", "    switch exercise() {", "        .ok :: {},",
                  "        .err(e) :: { panic(e) },", "    }", "}", "", "fun exercise() !void {"]
        if package == "crypto/cipher":
            lines.append('    let block = try aes.newCipher("0123456789abcdef")')
    else:
        lines.append("pub fun main() {")
    where = {}
    for i, d in enumerate(decls):
        prelude, stmt = call_text(d, alias, local, i)
        lines.extend(prelude)
        where[len(lines) + 1] = i
        lines.append(stmt)
    lines.append("}")
    return "\n".join(lines) + "\n", where


def compile_probe(run: Path, source: str, tmp: Path, tag: str) -> tuple[int, str]:
    work = tmp / tag
    work.mkdir(parents=True, exist_ok=True)
    (work / "main.run").write_text(source)
    try:
        r = subprocess.run([str(run), "build", "-o", str(work / "app"), str(work / "main.run")],
                           capture_output=True, text=True, timeout=180, env={**os.environ, "PATH": ""})
        out = (r.stderr or r.stdout).strip()
        code = r.returncode
        app = work / "app"
        if code == 0 and (not app.is_file() or not app.stat().st_size):
            code, out = 1, "build produced no executable"
    except subprocess.TimeoutExpired:
        code, out = 124, "timeout"
    shutil.rmtree(work, ignore_errors=True)
    return code, out


def first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return "no diagnostic"


NATIVE_GAP = ("unsupported external function", "unresolved", "native code", "not supported in native",
              "unsupported", "cannot lower", "unknown symbol", "undefined symbol")


def diag_kind(msg: str) -> str:
    low = msg.lower()
    if "unsupported external function in native code" in low:
        return "contract-only"
    if " error" in low and ("check" in low or "type" in low or "expected" in low or "undefined" in low
                            or "cannot" in low or "argument" in low or "mismatch" in low):
        return "probe-check"
    if any(k in low for k in NATIVE_GAP):
        return "native-gap"
    return "other"


def probe_package(run: Path, tmp: Path, package: str, decls: list[Decl], local: set[str], uses: list[str]):
    funcs = [d for d in decls if d.kind in ("function", "method")]
    if not funcs:
        return
    src, _ = probe_source(package, funcs, local, uses)
    tag = re.sub(r"\W", "_", package)
    code, out = compile_probe(run, src, tmp, tag + "_all")
    if code == 0:
        for d in funcs:
            d.native = "ok"
        return
    for i, d in enumerate(funcs):
        s, _ = probe_source(package, [d], local, uses)
        c, o = compile_probe(run, s, tmp, f"{tag}_{i}")
        d.native = "ok" if c == 0 else first_line(o).split("main.run:", 1)[-1].strip()


def native_state(d: Decl) -> str:
    """callable, contract-only, native-gap, private-receiver or probe-error."""
    if d.kind not in ("function", "method"):
        return ""
    if not d.native:
        return "not-probed"
    if d.native == "ok":
        return "callable"
    if "is private" in d.native:
        return "private-receiver"
    kind = diag_kind(d.native)
    if kind == "contract-only":
        return "contract-only"
    if "native" in d.native.lower() or "shuffle" in d.native or "argument count" in d.native:
        return "native-gap"
    return "probe-error"


def final_status(d: Decl) -> str:
    """Combine body quality and native callability into one status.

    A stubbed or partial body wins: it must be written before binding helps.
    A plausible body that native code cannot call is contract-only. Methods
    on private receivers cannot be named by a probe; they inherit
    contract-only when the rest of the package is not callable (decided by
    the caller) and are otherwise unknown.
    """
    if d.kind not in ("function", "method"):
        return ""
    state = native_state(d)
    if d.heuristic in ("stub", "partial"):
        return d.heuristic
    if state in ("contract-only", "native-gap"):
        return "contract-only"
    if state in ("callable", "not-probed"):
        return "implemented"
    return "unknown"


def summarize(packages: dict) -> str:
    rows = ["| Package | Kind | Functions | implemented | partial | stub | contract-only | unknown | natively callable |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for name, info in packages.items():
        counts = info["counts"]
        callable_ = sum(1 for d in info["declarations"] if d.get("native_state") == "callable")
        rows.append(f"| `{name}` | {info['kind']} | {sum(counts.values())} | " + " | ".join(
            str(counts.get(k, 0)) for k in ("implemented", "partial", "stub", "contract-only", "unknown"))
            + f" | {callable_} |")
    return "\n".join(rows) + "\n"


def call_key(package: str, receiver_type: str, name: str) -> str:
    receiver = receiver_type.lstrip("&@").strip()
    return ".".join(part for part in (package, receiver, name) if part)


def entry_points(report: dict) -> dict:
    """Use the same identity for current and historical compiler results."""
    entries = {}
    for package, info in report.items():
        for d in info["declarations"]:
            if d["kind"] not in ("function", "method"):
                continue
            key = call_key(package, d["receiver_type"], d["name"])
            if key in entries:
                raise ValueError(f"duplicate entry point: {key}")
            entries[key] = d
    return entries


def read_baseline(path: Path) -> dict:
    rows = {}
    for line in path.read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        package, symbol, ok = line.split("\t")
        key = f"{package}.{symbol}"
        if not package or not symbol or ok not in {"0", "1"} or key in rows:
            raise ValueError(f"invalid baseline entry: {line}")
        rows[key] = ok == "1"
    if not rows:
        raise ValueError("empty baseline")
    if path.resolve() == BASELINE.resolve():
        # Pin names and outcomes, allowing comments and row order to change.
        canonical = "\n".join(f"{k} {int(rows[k])}" for k in sorted(rows))
        if hashlib.sha256(canonical.encode()).hexdigest() != ORIGINAL_HASH:
            raise ValueError("the original 73847f1 baseline changed")
    return rows


def original_failures(report: dict, baseline: dict) -> dict:
    """Replay 73847f1 and retain the compiler's diagnostic for each failed probe."""
    entries = {k: d for k, d in entry_points(report).items() if "/internal/" not in k}
    if entries.keys() != baseline.keys():
        raise ValueError(f"original inventory mismatch: {sorted(entries.keys() ^ baseline.keys())}")
    failures = {}
    for key, d in entries.items():
        if (d["native_state"] == "callable") != baseline[key]:
            raise ValueError(f"original compilation status changed: {key}")
        if baseline[key]:
            continue
        message = d["native"].split("/share/run/stdlib/")[-1]
        message = re.sub(r"^\d+:\d+: ", "", message)
        if not message or message in {"timeout", "no diagnostic"}:
            raise ValueError(f"missing original diagnostic: {key}")
        failures.setdefault(message, []).append(key)
    return {message: sorted(keys) for message, keys in sorted(failures.items())}


def call_types(report: dict, baseline: dict) -> dict:
    """Preserve receiver mode, ordered parameter types, result and field visibility."""
    def normalize(text):
        return " ".join(text.split())

    return {k: [d["receiver_type"], [normalize(t) for _, t in d["params"]], normalize(d["result"])]
            for k, d in entry_points(report).items() if k in baseline}


def verify_types(types: dict, baseline: dict, changes: dict, original_hash: str) -> None:
    """Reconstruct the original list using only explicitly recorded type changes."""
    if types.keys() != baseline.keys():
        raise ValueError(f"missing or extra signatures: {sorted(types.keys() ^ baseline.keys())}")
    restored = types.copy()
    for key, row in changes.items():
        before, after = row["original"], row["current"]
        if types.get(key) != after or before == after or not row["change"].strip():
            raise ValueError(f"stale signature change: {key}")
        if baseline[key]:
            fields = before[:2] == after[:2] and before[2] == after[2].replace("pub ", "")
            # #540 widens the argument. Both direct call forms must keep working.
            widened = (key == "text/template.must" and before == ["", ["Template"], "Template"]
                       and after == ["", ["!Template"], "Template"])
            if not (fields or widened):
                raise ValueError(f"previously callable signature changed: {key}")
        restored[key] = before
    digest = hashlib.sha256(json.dumps(restored, sort_keys=True).encode()).hexdigest()
    if digest != original_hash:
        raise ValueError("unrecorded change in the original 73847f1 signatures")


def coverage(report: dict, baseline: Path, selected: set[str]) -> dict:
    """Compare entry points by package, receiver type and method name."""
    rows = read_baseline(baseline)
    original = {k for k in rows if not selected or k.split(".", 1)[0] in selected}
    accepted = {k for k in original if rows[k]}
    entries = entry_points(report)
    internal = {k for k in entries if "/internal/" in k}
    current = set(entries) - internal
    compiled = {k for k, d in entries.items() if d["native_state"] == "callable"}

    def stats(keys):
        return {"total": len(keys), "compiled": len(keys & compiled),
                "missing": sorted(keys - compiled)}

    return {
        "public": stats(current),
        "internal": stats(internal),
        "baseline": {**stats(original), "previously_compiled": len(accepted),
                     "regressions": sorted(accepted - compiled), "removed": sorted(original - current),
                     "added": sorted(current - original),
                     "originally_compiled": stats(accepted),
                     "originally_unconfirmed": stats(original - accepted)},
    }


def regressions(counts: dict, expected: dict) -> list[str]:
    """A gain elsewhere must never mask a lost call. Remove closed gaps immediately."""
    base = counts["baseline"]
    missing = set(counts["public"]["missing"])
    known = set(expected["unconfirmed"])
    return (["removed: " + k for k in base["removed"]] +
            ["regressed: " + k for k in base["regressions"]] +
            ["new failure: " + k for k in sorted(missing - known)] +
            ["remove closed gap: " + k for k in sorted(known - missing)] +
            ["removed addition: " + k for k in sorted(set(expected["added"]) - set(base["added"]))] +
            ["record addition: " + k for k in sorted(set(base["added"]) - set(expected["added"]))] +
            ["internal failure: " + k for k in counts["internal"]["missing"]])


def check_sdk(run: Path) -> None:
    """Reject stale installations before measuring native calls."""
    installed = run.parent.parent / "share/run/stdlib"

    def sources(root):
        return {p.relative_to(root) for p in root.rglob("*.run") if not p.name.endswith("_test.run")}

    local, sdk = sources(STDLIB), sources(installed)
    different = (local ^ sdk) | {p for p in local & sdk if (STDLIB / p).read_bytes() != (installed / p).read_bytes()}
    manifest = installed / "packages.txt"
    if not manifest.is_file() or manifest.read_bytes() != (STDLIB / "packages.txt").read_bytes():
        different.add(Path("packages.txt"))
    if different:
        raise ValueError("installed SDK differs from source: " + ", ".join(map(str, sorted(different))))


def totals(counts: dict) -> str:
    lines = []
    for group in ("public", "baseline", "internal"):
        row = counts[group]
        if row["total"]:
            lines.append(f'{group}: {row["compiled"]}/{row["total"]} '
                         f'({row["compiled"] / row["total"]:.1%})')
    base = counts["baseline"]
    for group in ("originally_compiled", "originally_unconfirmed"):
        row = base[group]
        if row["total"]:
            lines.append(f'{group}: {row["compiled"]}/{row["total"]}')
    if base["total"]:
        lines.append(f'{len(base["regressions"])} regressions, {len(base["removed"])} removed, '
                     f'{len(base["added"])} added')
    return "Native import compilation only. " + ", ".join(lines) + ".\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", type=Path, default=os.environ.get("RUN_COMPILER"))
    ap.add_argument("--out", type=Path)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--package", action="append", default=[])
    ap.add_argument("--root", type=Path, help="repository containing src/ and build.zig (default: this one)")
    ap.add_argument("--no-probe", action="store_true")
    ap.add_argument("--baseline", type=Path, default=BASELINE)
    ap.add_argument("--require-callable", action="store_true")
    ap.add_argument("--check-regressions", action="store_true", help="compare the complete SDK to the compilation progress file")
    ap.add_argument("--verify-replay", type=Path, help="compare a fresh 73847f1 report with the original outcomes and diagnostics")
    ap.add_argument("--markdown", help="also write the per-package summary table here")
    args = ap.parse_args()

    if args.verify_replay:
        if args.no_probe or args.package or args.check_regressions or args.require_callable or args.baseline != BASELINE:
            ap.error("--verify-replay is a separate full historical check")
        report = json.loads(args.verify_replay.read_text())
        baseline = read_baseline(BASELINE)
        failures = original_failures(report, baseline)
        verify_types(call_types(report, baseline), baseline, {}, ORIGINAL_TYPES)
        if failures != json.loads(HISTORY.read_text()):
            ap.error("historical diagnostics changed")
        print("Matched all 1493 original signatures and outcomes and all 872 diagnostics.")
        return 0
    if args.check_regressions and (args.package or args.no_probe or args.baseline != BASELINE):
        ap.error("--check-regressions requires the full SDK and the original baseline")
    if args.require_callable and args.no_probe:
        ap.error("--require-callable needs native probes")
    if args.jobs < 1:
        ap.error("--jobs must be positive")
    if args.root:
        set_root(args.root.resolve())
    run = (args.run or ROOT / "zig-out/bin/run").resolve()
    out = args.out or ROOT / ".zig-cache/stdlib_audit"
    out.mkdir(parents=True, exist_ok=True)
    entries = [e for e in catalog() if not args.package or e[0] in args.package]
    unknown = set(args.package) - {name for name, _ in entries}
    if unknown:
        ap.error("unknown package: " + ", ".join(sorted(unknown)))
    if not entries:
        ap.error("no SDK packages found")
    scanned = {}
    for name, kind in entries:
        decls, local, uses = scan_package(name)
        scanned[name] = (kind, decls, local, uses)

    if not args.no_probe:
        if not run.exists():
            sys.exit(f"{run}: build the compiler first (make build at the repository root)")
        if args.require_callable or args.check_regressions:
            check_sdk(run)
        tmp = Path(tempfile.mkdtemp(prefix="stdlib_audit_"))
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            jobs = [pool.submit(probe_package, run, tmp, n, d, l, u) for n, (_, d, l, u) in scanned.items()]
            for j in jobs:
                j.result()
        shutil.rmtree(tmp, ignore_errors=True)

    report = {}
    for name, (kind, decls, _, uses) in scanned.items():
        counts = {}
        funcs = [d for d in decls if d.kind in ("function", "method")]
        nameable = [native_state(d) for d in funcs if native_state(d) not in ("private-receiver", "probe-error")]
        uncallable = bool(nameable) and all(st != "callable" for st in nameable)
        for d in decls:
            d.status = final_status(d)
            st = native_state(d)
            d.native_state = st
            if d.status == "unknown" and st == "private-receiver" and uncallable:
                d.status = "contract-only"
                d.native_state = "private-receiver (package not callable)"
            if d.status:
                counts[d.status] = counts.get(d.status, 0) + 1
        report[name] = {"kind": kind, "uses": uses, "counts": counts,
                        "declarations": [asdict(d) for d in decls]}
    (out / "stdlib_audit.json").write_text(json.dumps(report, indent=1))
    table = summarize(report)
    if not args.no_probe:
        counts = coverage(report, args.baseline, set(args.package))
        (out / "stdlib_coverage.json").write_text(json.dumps(counts, indent=2) + "\n")
        table += "\n" + totals(counts)
    else:
        table += "\nSource heuristics only. No native probes ran.\n"
    if args.markdown:
        Path(args.markdown).write_text(table)
    print(table)
    print(f"wrote {out / 'stdlib_audit.json'}")
    if args.check_regressions:
        problems = regressions(counts, json.loads(PROGRESS.read_text()))
        baseline = read_baseline(BASELINE)
        try:
            verify_types(call_types(report, baseline), baseline, json.loads(CHANGES.read_text()), ORIGINAL_TYPES)
        except ValueError as error:
            problems.append(str(error))
        if problems:
            print("\n".join(problems), file=sys.stderr)
            return 1
    if args.require_callable and any(group["missing"] for group in counts.values()):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
