"""Validate Run IR independently. Optionally compare it to an archived compiler."""

import argparse
import re
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CASES = HERE.parent / "e2e" / "cases"
GOLDENS = HERE / "ir_expected"


def dump(compiler, path, flags=()):
    return subprocess.run(
        [compiler, "ir", "--no-color", *flags, path], cwd=path.parent,
        capture_output=True, timeout=60,
    )


def checked(compiler, path, flags=()):
    process = dump(compiler, path, flags)
    assert process.returncode == 0, (path, process.stderr.decode())
    return process.stdout.decode(), process.stderr.decode()


def verify_graph(text, entry="run_main__main"):
    """Check block, slot and module-table references against their declarations."""
    tables = {name: set() for name in ("call", "asm", "string", "field", "type", "slot", "vtable")}
    blocks, targets, functions = set(), set(), set()
    call_records, values, methods = {}, set(), set()
    for line in text.splitlines():
        declaration = re.match(r"^(call|asm|string|type|field|local|global|vtable) (\d+) ", line)
        if declaration:
            kind, index = declaration.groups()
            table = tables["slot" if kind in {"global", "local"} else kind]
            assert int(index) not in table, line
            table.add(int(index))
            if kind == "call":
                call_records[index] = line
        if line.startswith("  slot ") and line.split()[3] != "from":
            methods.add(line.split()[3])
        if line.startswith("fn "):
            values.clear()
            assert targets <= blocks, targets - blocks
            targets.clear()
            blocks.clear()
            name = line.split()[1]
            assert name not in functions, name
            functions.add(name)
        elif line.startswith("  param %"):
            values.add(line.split()[1][1:])
        elif line.startswith("  block "):
            block = int(line.split()[1])
            assert block not in blocks, line
            blocks.add(block)
        elif line.startswith("    %"):
            inst = re.fullmatch(r"    %(\d+) = (\w+) (\d+) (\d+)", line)
            assert inst and blocks, line
            result, op, a, b = inst.groups()
            if op == "br":
                targets.add(int(a))
            elif op == "br_cond":
                targets.add(int(b))
            elif op in {"call", "call_ptr", "spawn", "spawn_on_node", "closure_create"}:
                assert int(a) in tables["call"], line
            elif op == "interface_call":
                assert b in values and a in call_records, line
                record = call_records[a]
                assert re.search(r"\.\w+\[\d+\]\(.*\) -> ", record), record
                assert (result == "0") == (" -> void " in record + " "), record
                assert set(re.findall(r"%(\d+)", record)) <= values, record
            elif op in {"interface_box", "interface_view"}:
                assert result != "0" and a in values and int(b) in tables["vtable"], line
            elif op in {"any_box", "interface_to_any", "dynamic_is", "dynamic_assert"}:
                assert result != "0" and a in values and int(b) in tables["type"], line
            elif op == "inline_asm":
                assert int(a) in tables["asm"], line
            elif op in {"const_string", "const_float"}:
                assert int(a) in tables["string"], line
            elif op in {"type_size", "type_alignment", "type_visit_fn"}:
                assert int(a) in tables["type"], line
            if op.startswith("local_") or op == "owner_bind":
                assert int(a) in tables["slot"], line
            if op in {"field_ptr", "local_field_get", "local_field_set", "ptr_field_get"}:
                assert int(b) in tables["field"], line
            if result != "0" and op not in {"ptr_store_value", "local_field_set"}:
                values.add(result)
    assert targets <= blocks, targets - blocks
    assert methods <= functions, methods - functions
    if entry:
        assert entry in functions, entry


def verify_goldens(compiler):
    files = sorted(GOLDENS.glob("*.txt"))
    assert files, "missing IR snapshots"
    for golden in files:
        fields = re.split(r"^=== ([a-zA-Z ]+) ===\n", golden.read_text(), flags=re.MULTILINE)
        sections = dict(zip(fields[1::2], fields[2::2]))
        for flags, mode in [((), "optimized"), (("--no-dce",), "unoptimized")]:
            expected = (sections.get(f"{mode} IR", sections["optimized IR"]),
                        sections.get(f"{mode} diagnostics", ""))
            actual = checked(compiler, CASES / (golden.stem + ".run"), flags)
            assert actual == expected, (golden.name, mode, actual)
            verify_graph(actual[0])
    return len(files)


def verify_options(compiler, directory):
    path = directory / "probe.run"
    path.write_text(
        'package main\nuse "fmt"\nfun unused() int { return 7 }\n'
        'fun twice(x int) int { return x * 2 }\n'
        'pub fun main() {\n  dead := 3 + 4\n'
        '  if true { fmt.println("live", twice(21)) }\n}\n'
    )
    for flags in ((), ("--no-dce",)):
        text, warnings = checked(compiler, path, flags)
        assert checked(compiler, path, flags) == (text, warnings)
        verify_graph(text)
        assert ("fn run_main__unused" in text) == bool(flags)
        assert ("br_cond" in text) == bool(flags)
        assert "const_int 7 0" in text
        assert warnings == ("" if flags else
                            "warning: unused function 'unused'\n"
                            "warning: unused variable 'dead' in function 'main'\n")
    assert set(directory.iterdir()) == {path}, "IR left build artifacts"
    path.write_text('package library\npub fun twice(x int) int { return x * 2 }\n')
    text, _ = checked(compiler, path, ["--no-dce"])
    verify_graph(text, entry="run_main__twice")
    for op in ("/", "%"):
        path.write_text('package main\nuse "fmt"\npub fun main() { fmt.println(4 ' + op + ' (1 - 1)) }\n')
        for flags in ((), ("--no-dce",)):
            p = dump(compiler, path, flags)
            assert p.returncode != 0 and not p.stdout and b"zero" in p.stderr, p


def verify_interfaces(compiler, directory):
    def fixture(name, flags):
        path = HERE / "cases" / f"interface_{name}.run"
        text, warnings = checked(compiler, path, flags)
        verify_graph(text)
        assert "missing indirect call signature" not in warnings
        assert " = call_ptr " not in text
        return text

    library = directory / "library.run"
    library.write_text(
        "package lib\npub type Op interface { apply(n int) int }\n"
        "pub fun exported(op Op) int { return op.apply(42) }\n"
    )
    helper = directory / "helper"
    helper.mkdir()
    (helper / "op.run").write_text(
        "package helper\npub type Op interface { apply(n int) int }\n"
        "pub Add struct { implements(Op)\n pub amount int }\n"
        "pub fun (a Add) apply(n int) int { return n + a.amount }\n"
        "pub type Meter int { implements(Op) }\n"
        "pub fun (m @Meter) apply(n int) int { return int(m) + n }\n"
        "pub fun get(v any) Meter? { return v }\n"
    )
    imported = directory / "imported.run"
    imported.write_text(
        'package main\nuse "helper"\ntype Op interface { apply(n int) int }\n'
        "type Meter int { implements(helper.Op) }\n"
        "fun (m Meter) apply(n int) int { return int(m) + n + 1 }\n"
        "fun local(op Op) int { return op.apply(2) }\n"
        "pub fun main() {\n"
        "    local(helper.Op(helper.Add{amount: 40}))\n"
        "    meter := helper.Meter(40)\n"
        "    local(helper.Op(@meter))\n"
        "    helper.get(meter)\n    helper.get(Meter(40))\n    helper.get(40)\n}\n"
    )
    for flags in ((), ("--no-dce",)):
        dispatch = fixture("dispatch", flags)
        assert dispatch.count(" = interface_box ") == 5
        assert dispatch.count(" = interface_view ") == 2
        assert dispatch.count(" = interface_call ") == 4
        assert "run_interface_Op -> run_interface_Apply\n  slot 0 apply from 1" in dispatch
        assert "slot 0 show run_main__Plus__show @run_type_Plus" in dispatch
        assert "slot 1 apply run_main__Plus__apply run_type_Plus" in dispatch
        assert "&run_type_Plus -> run_interface_Op" in dispatch
        assert "run_type_Job.op run_interface_Op" in dispatch
        assert "fn run_main__choose -> run_interface_Op" in dispatch
        assert "fn run_main__add " in dispatch  # Transitive edge from a vtable target.
        assert ("fn run_main__Plus__unused " in dispatch) == bool(flags)
        assert "run_interface_Op.show[0]() -> void" in dispatch
        assert "run_interface_Apply.apply[0](int64_t) -> int64_t" in dispatch
        assert dispatch.count("run_interface_Op.apply[1](int64_t) -> int64_t") == 2
        # The receiver is evaluated once, before the explicit argument.
        calls = dict(re.findall(r"^call (\d+) (\S+)", dispatch, re.MULTILINE))
        operations = [calls[key] for key in re.findall(
            r" = (?:interface_call|call) (\d+) ", dispatch.split("fn run_main__main ")[1])]
        pos = operations.index("run_main__argument")
        assert operations.count("run_main__argument") == 1 and operations.count("run_main__choose") == 2
        assert operations[pos-1:pos+2] == [
            "run_main__choose", "run_main__argument", "run_interface_Op.apply[1](int64_t)"]

        dynamic = fixture("dynamic", flags)
        assert ("run_type_Unused -> run_interface_Counter" in dynamic) == bool(flags)
        assert ("fn run_main__Unused__count " in dynamic) == bool(flags)
        assert "run_type_Item -> run_interface_Counter" in dynamic
        assert "run_type_Item -> run_interface_Label" in dynamic
        assert " = any_box " in dynamic and " = interface_to_any " in dynamic
        types = dict(re.findall(r"^type (\d+) (\S+)", dynamic, re.MULTILINE))
        assert [types[i] for i in re.findall(r" = dynamic_assert \d+ (\d+)", dynamic)] == [
            "run_interface_Counter", "run_interface_Label", "run_type_Item"]
        # Optional extraction checks this exact object and type before accessing it.
        guarded = re.findall(
            r"%(\d+) = dynamic_is (\d+) (\d+)\n    %0 = br_cond \1 (\d+)\n"
            r"    %0 = br \d+ 0\n  block \4\n    %\d+ = dynamic_assert \2 \3\n", dynamic)
        assert len(guarded) == 2, dynamic

        signatures = fixture("signatures", flags)
        assert "run_simd_FactoryImpl" not in signatures
        assert "run_type_FactoryImpl -> run_interface_Factory" in signatures
        assert "fn run_init_globals -> void" in signatures
        assert "run_type_Job.c run_interface_Counter" in signatures
        assert signatures.count(" = interface_box ") == 4
        assert re.search(r" %(\d+) = ptr_load_value \d+ \d+\n    %\d+ = owner_copy \1 1", signatures)
        initial = re.search(r"global (\d+) int64_t run_global_0__initial ", signatures)[1]
        assert f" = local_get {initial} 0" in signatures.split("fn run_main__main ")[1]
        assert re.search(r"run_interface_Factory.apply\[0\]\(run_interface_Counter, run_slice_t\)"
                         r" -> run_interface_Counter %\d+ %\d+\n", signatures)
        sdk = fixture("sdk", flags)
        assert "@run_type_Stream -> run_interface_io.Reader" in sdk
        assert "run_interface_io.Reader.read[0](run_slice_t) -> run_err_int64_t" in sdk
        text, _ = checked(compiler, library, flags)
        verify_graph(text, entry="run_main__exported")
        assert " = interface_call " in text and "vtable " not in text
        text, _ = checked(compiler, imported, flags)
        verify_graph(text)
        assert "run_type_1_Add -> run_interface_p1_Op" in text
        assert "run_interface_p1_Op -> run_interface_Op\n  slot 0 apply from 0" in text
        assert "fn run_method1_3_Add_apply -> int64_t" in text
        assert "@run_newtype_p1_Meter -> run_interface_p1_Op" in text
        assert "fn run_method1_5_Meter_apply -> int64_t" in text
        assert "fn run_main__Meter__apply -> int64_t" in text
        types = dict(re.findall(r"^type (\d+) (\S+)", text, re.MULTILINE))
        assert [types[key] for key in re.findall(r" = any_box \d+ (\d+)", text)] == [
            "run_newtype_p1_Meter", "run_newtype_Meter"]
        assert types[re.search(r" = dynamic_is \d+ (\d+)", text)[1]] == "run_newtype_p1_Meter"
        assert "run_any_int -> run_any_t" in text


def corpus(compiler, reference):
    accepted = rejected = identical = 0
    for path in sorted(CASES.glob("*.run")):
        result = dump(compiler, path)
        marker = re.search(r"^// compile-error:\s*(.+)$", path.read_text(), re.MULTILINE)
        if marker:
            assert result.returncode != 0 and not result.stdout, path.name
            assert marker[1].encode() in result.stderr, (path.name, result.stderr)
            rejected += 1
        else:
            assert result.returncode == 0, (path.name, result.stderr)
            verify_graph(result.stdout.decode())
            accepted += 1
        if reference:
            old = dump(reference, path)
            assert result.returncode == old.returncode, (path.name, result.stderr, old.stderr)
            identical += result.returncode == 0 and result.stdout == old.stdout
    assert accepted and rejected
    print(f"{accepted} well-formed dumps, {rejected} checked negative diagnostics")
    if reference:
        print(f"{identical} dumps byte-identical to the archived compiler")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frontend", type=Path, required=True)
    parser.add_argument("--stage0", type=Path, help="optional migration reference for the corpus")
    parser.add_argument("--corpus", action="store_true")
    args = parser.parse_args()
    frontend = args.frontend.resolve()
    count = verify_goldens(frontend)
    with tempfile.TemporaryDirectory() as directory:
        verify_options(frontend, Path(directory))
        verify_interfaces(frontend, Path(directory))
    ownership, _ = checked(frontend, CASES / "aggregate_ownership.run")
    verify_graph(ownership)
    assert all(op in ownership for op in ("owner_root", "owner_bind", "owner_move", "owner_replace", "owner_unwind"))
    assembly, _ = checked(frontend, HERE / "cases" / "inline_asm.run")
    verify_graph(assembly)
    for record in ("asm 0 int64_t", "  input r0 %", "  clobber cc", "  platform arm64",
                   "  platform x86_64", "inline_asm 0 0", "inline_asm 1 0"):
        assert record in assembly, record
    print(f"{count} golden fixtures and interface dispatch checks passed in both modes")
    if args.corpus:
        corpus(frontend, args.stage0.resolve() if args.stage0 else None)


if __name__ == "__main__":
    main()
