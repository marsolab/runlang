"""Install an unpacked release and verify that its native tools survive relocation."""

import argparse
from pathlib import Path
import subprocess
import tempfile


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("tarball", type=Path)
    cli.add_argument("--native", action="store_true", help="execute the installed target binaries")
    args = cli.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        subprocess.run(["tar", "xzf", args.tarball.resolve(), "-C", root], check=True)
        (archive,) = root.iterdir()
        prefix = root / "installed prefix"
        subprocess.run(["sh", archive / "install.sh", prefix], cwd=root, check=True)
        expected = {"bin/run", "lib/librunrt.a", "lib/librunxev.a",
                    "include/run/run_owner.h", "share/run/stdlib/packages.txt", "share/run/native-abi",
                    "share/run/source-runtime", "share/run/runtime/system/runtime.run",
                    "share/run/runtime/native/start.run", "share/run/runtime/abi/wasm32-wasi.abi"}
        assert (prefix / "share/run/source-runtime").read_bytes().strip() == b"1"
        installed = {p.relative_to(prefix).as_posix() for p in prefix.rglob("*") if p.is_file()}
        darwin = "-darwin-" in args.tarball.name
        linux = "-linux-" in args.tarball.name
        if linux:
            expected.add("lib/librunrt-link.so")
        if darwin:
            expected.add("lib/librunrt-link.dylib")
        assert expected <= installed
        assert not any(p.startswith("include/run/tests/") for p in installed)
        assert {p for p in installed if p.startswith("bin/")} == {"bin/run"}
        packaged = {p.relative_to(archive).as_posix() for section in ("bin", "lib", "include", "share")
                    for p in (archive / section).rglob("*") if p.is_file()}
        assert installed == packaged, installed ^ packaged
        for name in installed:
            assert (prefix / name).read_bytes() == (archive / name).read_bytes(), name
        archive.rename(root / "unavailable archive")
        relocated = root / "relocated prefix"
        prefix.rename(relocated)
        if args.native:
            # Remove all optional SDK binaries, libraries and headers. Their
            # presence must never turn an installed compiler into a C driver.
            run = relocated / "bin/run"
            (relocated / "lib").rename(root / "unused-libraries")
            (relocated / "include").rename(root / "unused-headers")
            env = {"PATH": "", "HOME": str(root), "TMPDIR": str(root), "RUN_MAXPROCS": "1"}
            source = root / "app.run"
            source.write_text('package main\nuse "fmt"\nuse "strings"\npub fun main(){fmt.println(strings.contains("relocated","loc"))}\n')
            subprocess.run([run, "fmt", source], cwd=root, env=env, check=True)
            assert "    fmt.println" in source.read_text()
            subprocess.run([run, "fmt", "--check", source], cwd=root, env=env, check=True)
            binary = root / "app"
            obj = root / "app.o"
            subprocess.run([run, "build", "-o", binary, source], cwd=root, env=env, check=True)
            assert subprocess.check_output([binary], cwd=root, env=env) == b"true\n"
            subprocess.run([run, "build", "-c", "-o", obj, source], cwd=root, env=env, check=True)
            subprocess.run([run, "link", "-o", binary, obj], cwd=root, env=env, check=True)
            assert subprocess.check_output([binary], cwd=root, env=env) == b"true\n"
        print(f"Verified {len(installed)} installed files in a relocated prefix.")


if __name__ == "__main__":
    main()
