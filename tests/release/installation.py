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
        expected = {"bin/run", "bin/run-tools", "lib/librunrt.a", "lib/librunxev.a",
                    "include/run/run_owner.h", "share/run/stdlib/packages.txt"}
        installed = {p.relative_to(prefix).as_posix() for p in prefix.rglob("*") if p.is_file()}
        darwin = "-darwin-" in args.tarball.name
        linux = "-linux-" in args.tarball.name
        if linux:
            expected.add("lib/librunrt-link.so")
        if darwin:
            expected.add("lib/librunrt-link.dylib")
        assert expected <= installed
        packaged = {p.relative_to(archive).as_posix() for section in ("bin", "lib", "include", "share")
                    for p in (archive / section).rglob("*") if p.is_file()}
        assert installed == packaged, installed ^ packaged
        for name in installed:
            assert (prefix / name).read_bytes() == (archive / name).read_bytes(), name
        archive.rename(root / "unavailable archive")
        relocated = root / "relocated prefix"
        prefix.rename(relocated)
        if args.native:
            run = relocated / "bin/run"
            source = root / "app.run"
            source.write_text('package main\nuse "fmt"\nuse "strings"\npub fun main(){fmt.println(strings.contains("relocated","loc"))}\n')
            subprocess.run([run, "fmt", source], cwd=root, check=True)
            assert "    fmt.println" in source.read_text()
            subprocess.run([run, "fmt", "--check", source], cwd=root, check=True)
            binary = root / "app"
            subprocess.run([run, "build", "-o", binary, source], cwd=root, check=True)
            assert subprocess.check_output([binary], cwd=root) == b"true\n"
            if darwin or linux:
                subprocess.run([run, "build", "--linker=run", "-o", binary, source], cwd=root, check=True)
                assert subprocess.check_output([binary], cwd=root) == b"true\n"
        print(f"Verified {len(installed)} installed files in a relocated prefix.")


if __name__ == "__main__":
    main()
