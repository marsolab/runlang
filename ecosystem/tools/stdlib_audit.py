#!/usr/bin/env python3
"""Audit the standard library for stubs and functions that native code cannot call.

For every package in run/src/library/packages.txt the script

1. enumerates public declarations (functions, methods, types, globals) with
   file:line,
2. classifies each function body with source heuristics (empty, constant
   return, ignored inputs, pass-through, explicit "unsupported" error,
   TODO/placeholder comments), and
3. generates native probe programs that call every public function and method
   and builds them with `run build` and an empty PATH. A package probe that
   fails is bisected into one probe per function, so each function gets its
   own native diagnostic (for example "unsupported external function in
   native code" for a contract-only declaration).

The probes only need to compile. Nothing is executed. The compiler resolves
`use` paths against its own installed copy (`<prefix>/share/run/stdlib`), so
pass the `--run` built from the checkout being audited (`make build` refreshes
`run/zig-out/share/run/stdlib`).

Usage from the repository root:
    python3 ecosystem/tools/stdlib_audit.py [--run run/zig-out/bin/run] [--out DIR]
        [--jobs 4] [--package encoding/base64 ...] [--no-probe] [--markdown FILE]

The JSON report is written to DIR/stdlib_audit.json (default
run/.zig-cache/stdlib_audit). Per-function statuses:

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

ROOT = Path(__file__).resolve().parents[2] / "run"
STDLIB = ROOT / "src/library"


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
                brace = body_brace(code, close + 1)
                result = code[close + 1:brace].strip()
                params = parse_params(code[open_paren + 1:close])
                body_end = match_brace(code, brace)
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


def call_text(d: Decl, alias: str, local: set[str], idx: int) -> tuple[list[str], str] | None:
    prelude: list[str] = []
    args = []
    for i, (_, ty) in enumerate(d.params):
        a = zero_arg(ty, idx * 16 + i, alias, local, prelude)
        if a:
            args.append(a)
    if d.kind == "method":
        rt = d.receiver_type.lstrip("&@").strip()
        if rt not in local or rt[:1].islower():
            pass  # private receiver: still try by name, the checker will refuse
        recv = f"r{idx}"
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
    lines = ["package main", ""] + imports + ["", "pub fun main() {"]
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


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", default=str(ROOT / "zig-out/bin/run"))
    ap.add_argument("--out", default=str(ROOT / ".zig-cache/stdlib_audit"))
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--package", action="append", default=[])
    ap.add_argument("--root", help="language directory containing src/library/ (default: this one)")
    ap.add_argument("--no-probe", action="store_true")
    ap.add_argument("--markdown", help="also write the per-package summary table here")
    args = ap.parse_args()

    if args.root:
        set_root(Path(args.root).resolve())
    run = Path(args.run).resolve()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    entries = [e for e in catalog() if not args.package or e[0] in args.package]
    scanned = {}
    for name, kind in entries:
        decls, local, uses = scan_package(name)
        scanned[name] = (kind, decls, local, uses)

    if not args.no_probe:
        if not run.exists():
            sys.exit(f"{run}: build the compiler first (make build at the repository root)")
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
    if args.markdown:
        Path(args.markdown).write_text(table)
    print(table)
    print(f"wrote {out / 'stdlib_audit.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
