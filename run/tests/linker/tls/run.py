"""TLS object matrix. Cross-link everywhere, execute native targets or use --docker."""
import argparse
import os
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import sys
import tempfile

SRC = Path(__file__).resolve().parent
MODELS = ("local-exec", "initial-exec", "local-dynamic", "global-dynamic")
ARCHES = ("x86_64", "aarch64")


def run(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True)


def check_elf(path, arch, model):
    data = path.read_bytes()
    phoff, shoff = struct.unpack_from("<QQ", data, 32)
    phnum, _, shnum, strings = struct.unpack_from("<HHHH", data, 56)
    headers = [struct.unpack_from("<II6Q", data, phoff + i * 56) for i in range(phnum)]
    tls, = [h for h in headers if h[0] == 7]
    assert tls[2] % tls[7] == tls[3] % tls[7] == 0 and tls[7] >= 64
    assert 0 < tls[5] < tls[6]
    sections = [struct.unpack_from("<II4QIIQQ", data, shoff + i * 64) for i in range(shnum)]
    start = sections[strings][4]
    by_name = {data[start+s[0]:].split(b"\0", 1)[0]: s for s in sections}
    for name, kind in ((b".tdata", 1), (b".tbss", 8)):
        s = by_name[name]
        assert s[1] == kind and s[2] == 0x403 and s[3] % s[8] == 0
        assert tls[3] <= s[3] < s[3] + s[5] <= tls[3] + tls[6]
    if path.name == "fields":
        bss = by_name[b".tbss"][3] - tls[3]
        if arch == "x86_64":
            assert struct.unpack_from("<qq", data, by_name[b".data"][4]) == (-64 + 3, bss + 12)
        else:
            words = struct.unpack_from("<4I", data, by_name[b".text"][4])
            assert [(w >> 5) & 65535 for w in words[:3]] == [0, 0, 64 + bss]
            assert ((words[3] >> 10) & 4095) * 4 == 64 + bss + 12
    if path.name == "static":
        assert not any(h[0] in (2, 3) for h in headers)
        assert struct.unpack_from("<H", data, 16)[0] == 2
        return
    rela = by_name[b".rela.dyn"]
    ops = {struct.unpack_from("<I", data, at + 8)[0]
           for at in range(rela[4], rela[4] + rela[5], 24)}
    if path.name == "dynamic.so":
        required = {16, 17, 18, 36} if arch == "x86_64" else {1028, 1029, 1030, 1031}
        assert required <= ops
    elif path.suffix == ".so":
        if model == "initial-exec":
            assert (18 if arch == "x86_64" else 1030) in ops
        elif arch == "aarch64" or model == "desc":
            assert (36 if arch == "x86_64" else 1031) in ops
        else:
            assert 16 in ops and (model == "local-dynamic" or 17 in ops)
    else:
        assert not ops.intersection({16, 17, 18, 36, 1030, 1031})
    tool = shutil.which("llvm-readelf") or shutil.which("readelf")
    if tool:
        assert "TLS" in run(tool, "-lrs", path)


def check_pe(path, arch):
    data = path.read_bytes()
    pe, = struct.unpack_from("<I", data, 60)
    machine, = struct.unpack_from("<H", data, pe + 4)
    assert machine == {"aarch64": 0xAA64, "x86_64": 0x8664}[arch], (path, machine)
    opt = pe + 24
    base = struct.unpack_from("<Q", data, opt + 24)[0]
    directory, size = struct.unpack_from("<II", data, opt + 112 + 9 * 8)
    assert size == 40 and directory
    first, end, index, callbacks, zero, flags = struct.unpack_from("<4QII", data, directory)
    assert 4104 < end - first and base <= index < first and not zero
    assert (flags >> 20) & 15 >= 4 and first % 4096 == 0
    assert data[first-base:end-base].endswith(struct.pack("<I", 91))
    early, late, sentinel = struct.unpack_from("<3Q", data, callbacks - base)
    assert base < early < first and base < late < first and early != late and not sentinel
    # Each callback and each of the four VA fields in IMAGE_TLS_DIRECTORY64
    # must be rebased once, in a single ordered block per 4 KiB page.
    pos, length = struct.unpack_from("<II", data, opt + 112 + 5 * 8)
    limit = pos + length
    previous = -1
    locations = []
    while pos < limit:
        page, block = struct.unpack_from("<II", data, pos)
        assert page % 4096 == 0 and page > previous, (path, previous, page)
        assert 12 <= block <= limit - pos and block % 4 == 0
        for at in range(pos + 8, pos + block, 2):
            entry, = struct.unpack_from("<H", data, at)
            if not entry:
                assert at == pos + block - 2
                continue
            assert entry >> 12 == 10
            locations.append(page + (entry & 4095))
        previous = page
        pos += block
    expected = [callbacks - base, callbacks - base + 8, *range(directory, directory + 32, 8)]
    assert locations == sorted(expected), (path, locations, expected)
    tool = shutil.which("llvm-readobj")
    if tool:
        assert "AddressOfIndex" in run(tool, "--coff-tls-directory", path)


def compile_objects(folder, cc, options):
    for name in ("access", "data", "main"):
        run(*cc, "-O2", "-Werror", "-fno-stack-protector", "-fno-sanitize=all",
            *options, "-c", SRC / (name + ".c"), "-o", folder / (name + ".o"))


def check_fields(folder, cc, link, arch):
    run(*cc, "-g0", "-c", SRC / "offsets.S", "-o", "offsets.o", cwd=folder)
    inputs = ["offsets.o", "data.o", "access.o", "main.o"]
    run(*link, "-o", "fields", *inputs, cwd=folder)
    check_elf(folder / "fields", arch, "local-exec")

    run(*cc, "-g0", "-c", SRC / "dynamic.S", "-o", "dynamic.o", cwd=folder)
    run(*cc, "-O2", "-fPIC", "-fno-sanitize=all", "-c", SRC / "data.c", "-o", "pic.o", cwd=folder)
    run(*link, "--shared", "-o", "dynamic.so", "dynamic.o", "pic.o", cwd=folder)
    check_elf(folder / "dynamic.so", arch, None)

    # An unsupported TLS operation must fail before replacing a good output.
    original = (folder / "fields").read_bytes()
    obj = bytearray((folder / "offsets.o").read_bytes())
    table = struct.unpack_from("<Q", obj, 40)[0]
    count = struct.unpack_from("<H", obj, 60)[0]
    rel, = [table+i*64 for i in range(count) if struct.unpack_from("<I", obj, table+i*64+4)[0] == 4]
    pos = struct.unpack_from("<Q", obj, rel+24)[0]
    struct.pack_into("<I", obj, pos+8, 36 if arch == "x86_64" else 515)
    (folder / "bad.o").write_bytes(obj)
    bad = subprocess.run([*link, "-o", "fields", "bad.o", *inputs[1:]], cwd=folder, capture_output=True)
    assert bad.returncode and b"TlsRelocation" in bad.stderr, bad.stderr
    assert (folder / "fields").read_bytes() == original


def matrix(args, root, arch, windows, compiler):
    target = arch + ("-windows-gnu" if windows else "-linux-gnu")
    ref = [args.zig, "cc", "-target", target, "-O2"]
    clang_target = arch + "-pc-windows-msvc" if windows else target
    cc = ref if compiler == "zig" else [args.clang, "--target=" + clang_target]
    link = [args.compiler, "link", "--target", target]
    cases = [("native", [])] if windows else [
        (model, [pic, "-ftls-model=" + model])
        for model in MODELS for pic in ("-fPIE", "-fPIC")]
    if not windows and arch == "x86_64" and compiler == "zig":
        cases.append(("desc", ["-fPIC", "-mtls-dialect=gnu2"]))
        cases.append(("global-dynamic", ["-fPIC", "-fno-plt"]))
    programs = []
    for i, (model, flags) in enumerate(cases):
        folder = root / f"{compiler}-{target}-{i}"
        folder.mkdir()
        compile_objects(folder, cc, flags)
        exe = ".exe" if windows else ""
        objects = ["access.o", "data.o"]
        app = "test" + exe
        run(*link, "-o", app, *objects, "main.o", cwd=folder)
        if windows:
            check_pe(folder / app, arch)
        else:
            check_elf(folder / app, arch, model)
        if args.reference:
            run(*ref, "-o", "control" + exe, *objects, "main.o", cwd=folder)
        programs.append((folder, app, "control" + exe))
        if not windows and "-fPIC" in flags and compiler == "zig":
            if model == "local-exec":
                check_fields(folder, cc, link, arch)
            run(*cc, "-ffreestanding", "-O2", "-fno-sanitize=all", "-fno-stack-protector",
                "-c", SRC / "start.c", "-o", "start.o", cwd=folder)
            run(*link, "-o", "static", "start.o", *objects, cwd=folder)
            check_elf(folder / "static", arch, model)
            if args.reference:
                run(*ref, "-static", "-nostdlib", "-o", "static-ref", "start.o", *objects, cwd=folder)
            programs.append((folder, "static", "static-ref"))
        suffix = ".dll" if windows else ".so"
        lib = "libnative" + suffix
        shared = subprocess.run([*link, "--shared", "-o", lib, *objects], cwd=folder, capture_output=True)
        # Some Clang drivers lower even explicit PIE models to LE for local symbols.
        if model == "local-exec" or (shared.returncode and "-fPIE" in flags):
            assert shared.returncode and b"LocalExecTlsInSharedObject" in shared.stderr, shared.stderr
            continue
        assert shared.returncode == 0, shared.stderr
        if windows:
            check_pe(folder / lib, arch)
            run(*link, "-o", "client.exe", "main.o", lib, cwd=folder)
        else:
            check_elf(folder / lib, arch, model)
            run(*ref, "-o", "client", "main.o", "-L.", "-lnative", cwd=folder)
        if args.reference:
            extra = ["-Wl,--export-all-symbols"] if windows else []
            run(*ref, "-shared", *extra, "-o", "libreference" + suffix, *objects, cwd=folder)
            run(*ref, "-o", "reference" + exe, "main.o", "libreference" + suffix, cwd=folder)
        programs.append((folder, "client" + exe, "reference" + exe))
    print(compiler, target, len(programs), "images checked", flush=True)
    return programs


def execute(args, root, arch, windows, programs):
    commands = [(folder.name, name) for folder, app, ref in programs
                for name in ([app, ref] if args.reference else [app])]
    if args.docker:
        arm = arch == "aarch64"
        image = (args.wine_arm if arm else args.wine_x64) if windows else (
            args.linux_arm if arm else args.linux_x64)
        runner = "timeout 60 /usr/lib/wine/wine64 " if windows else ""
        script = "set -e; export WINEDEBUG=-all LD_LIBRARY_PATH=.; " + " ".join(
            f"cd /work/{d}; echo {d}/{name} >&2; {runner}./{name};" for d, name in commands)
        output = run("docker", "run", "--rm", "--pull=never", "--network", "none",
                     "--platform", "linux/arm64" if arm else "linux/amd64",
                     "-v", f"{root}:/work:ro", image, "sh", "-c", script)
        assert output.splitlines() == ["tls ok" for _, name in commands if not name.startswith("static")], output
    elif (platform.machine().lower() in (arch, {"x86_64": "amd64", "aarch64": "arm64"}[arch])
          and sys.platform == ("win32" if windows else "linux")):
        for d, name in commands:
            print(f"Running {d}/{name}", flush=True)
            output = subprocess.check_output([root / d / name], cwd=root / d, text=True,
                                             env=dict(os.environ, LD_LIBRARY_PATH="."))
            assert output == ("" if name.startswith("static") else "tls ok\n"), output
    else:
        return
    print(arch, "Windows" if windows else "Linux", len(commands), "runs passed", flush=True)


def android(args, root, arch):
    sys.path.insert(0, str(SRC.parents[1] / "native_codegen"))
    from matrix_bionic64 import run as bionic

    target = arch + "-linux-android"
    cc = [str(args.ndk_bin.resolve() / (target + "29-clang"))]
    for model in MODELS[1:]:
        folder = root / f"{target}-{model}"
        folder.mkdir()
        compile_objects(folder, cc, ["-fPIC", "-ftls-model=" + model])
        outputs = []
        for variant in ("native", "reference"):
            linker = [args.compiler, "link", "--target", target, "--shared"] if variant == "native" else [*cc, "-shared"]
            lib = "lib" + variant + ".so"
            run(*linker, "-o", lib, "access.o", "data.o", cwd=folder)
            if variant == "native":
                check_elf(folder / lib, arch, model)
            caller = folder / (variant + "-caller")
            run(*cc, "-o", caller, "main.o", "-L.", "-l" + variant, cwd=folder)
            outputs.append(bionic(args.bionic_sdk.resolve(), target, caller, source_runtime=True))
        assert outputs == [b"tls ok\n", b"tls ok\n"], outputs
        print(target, model, "2 runs passed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--zig", default="zig")
    parser.add_argument("--clang", default=shutil.which("clang"))
    parser.add_argument("--docker", action="store_true")
    parser.add_argument("--reference", action="store_true")
    parser.add_argument("--linux-arm", default="runlang-runtime-qa:arm64")
    parser.add_argument("--linux-x64", default="runlang-ubuntu-qa")
    parser.add_argument("--wine-arm", default="runlang-selfhost-qa:winetr")
    parser.add_argument("--wine-x64", default="runlang-runtime-qa:wine64")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--ndk-bin", type=Path)
    parser.add_argument("--bionic-sdk", type=Path)
    args = parser.parse_args()
    if bool(args.ndk_bin) != bool(args.bionic_sdk):
        parser.error("--ndk-bin and --bionic-sdk must be supplied together")
    args.compiler = args.compiler.resolve()
    with tempfile.TemporaryDirectory() as temp:
        root = (args.output or Path(temp)).resolve()
        root.mkdir(exist_ok=True)
        if args.bionic_sdk:
            for arch in ARCHES:
                android(args, root, arch)
        for windows in (False, True):
            for arch in ARCHES:
                programs = matrix(args, root, arch, windows, "zig")
                if args.clang:
                    programs.extend(matrix(args, root, arch, windows, "clang"))
                execute(args, root, arch, windows, programs)


if __name__ == "__main__":
    main()
