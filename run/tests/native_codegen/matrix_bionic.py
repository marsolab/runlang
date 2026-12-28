#!/usr/bin/env python3
"""Run an NDK probe in an ephemeral 32-bit QEMU Linux guest with Android Bionic.

The SDK directory supplies kernel-armv7/kernel-x86, init-arm/init-386 and
apex/apex-x86. Its init mounts proc/dev, invokes the Bionic linker on /work/probe
with LD_LIBRARY_PATH=/work, prints the guest status and powers down. Only the
new probe and its adjacent Run libraries enter the guest alongside the SDK.
No Android framework, persistent disk, host mount or networking is involved.
"""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


GUESTS = {
    "arm-linux-androideabi": ("arm", "armv7", "apex", "ttyAMA0", ["qemu-system-arm", "-machine", "virt"]),
    "x86-linux-android": ("386", "x86", "apex-x86", "ttyS0", ["qemu-system-i386"]),
}


def run(sdk, target, probe, *, expect_abort=False):
    arch, kernel, apex, console, cmd = GUESTS[target]
    with tempfile.TemporaryDirectory(dir=probe.parent) as scratch:
        root = Path(scratch)
        for folder in ("work", "dev", "proc", "apex/com.android.runtime/bin", "linkerconfig"):
            (root / folder).mkdir(parents=True)
        shutil.copy(sdk / ("init-" + arch), root / "init")
        shutil.copy(sdk / apex / "bin/linker", root / "apex/com.android.runtime/bin/linker")
        for name in ("libc.so", "libm.so", "libdl.so", "libdl_android.so"):
            shutil.copy(sdk / apex / "lib/bionic" / name, root / "work" / name)
        for library in probe.parent.glob("*.so"):
            shutil.copy(library, root / "work")
        shutil.copy(probe, root / "work/probe")
        (root / "linkerconfig/ld.config.txt").write_text(
            "dir.work = /work\n[work]\nnamespace.default.isolated = true\n"
            "namespace.default.search.paths = /work\nnamespace.default.permitted.paths = /work\n")
        names = "".join(f"{p.relative_to(root)}\n" for p in sorted(root.rglob("*")))
        archive = root / "guest.cpio"
        with archive.open("wb") as output:
            subprocess.run(["cpio", "-o", "-H", "newc"], cwd=root, stdout=output, stderr=subprocess.PIPE,
                           env=dict(os.environ, COPYFILE_DISABLE="1"), input=names.encode(), check=True)
        guest = subprocess.run([*cmd, "-cpu", "max", "-m", "384", "-nic", "none", "-display", "none",
                                "-serial", "stdio", "-monitor", "none", "-no-reboot",
                                "-kernel", sdk / ("kernel-" + kernel), "-initrd", archive,
                                "-append", f"console={console} panic=-1 rdinit=/init quiet"],
                               cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=50)
    probe.with_suffix(".console.log").write_bytes(guest.stdout + guest.stderr)
    status = b"signal: aborted" if expect_abort else b"<nil>"
    console = guest.stdout.replace(b"\r\n", b"\n")
    payload, marker, trailer = console.rpartition(b"Bionic probe result: " + status + b"\n")
    if (guest.returncode or guest.stderr or not marker
            or not re.fullmatch(rb"\[\s*[\d.]+\] reboot: Power down\n", trailer)):
        raise RuntimeError(f"QEMU {target}: exit {guest.returncode}, {guest.stdout!r} {guest.stderr!r}")
    if expect_abort:
        # The guest loader appends a fatal-signal line with variable PIDs.
        fatal = re.search(rb"libc: Fatal signal 6 \(SIGABRT\), code -1 \(SI_QUEUE\) in tid "
                          rb"\d+ \(linker\), pid \d+ \(linker\)\n\Z", payload)
        if not fatal:
            raise RuntimeError(f"Bionic did not report SIGABRT: {payload!r}")
        return payload[:fatal.start()]
    return payload


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("target", choices=GUESTS)
    parser.add_argument("probe", type=Path)
    args = parser.parse_args()
    sys.stdout.buffer.write(run(args.sdk.resolve(), args.target, args.probe.resolve()))
