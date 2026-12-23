#!/usr/bin/env python3
"""Run one NDK caller with Bionic in a streamed, disposable Docker guest.

Use a locally cached golang:1.27.5-bookworm image and an SDK containing
apex/{bin/linker64,lib64/bionic} and its apex-x86 equivalent. Only the loader,
four libraries, and the selected caller's artifacts enter the container. This
exercises the Bionic userspace ABI without an Android system or device.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys


PLATFORMS = {
    "aarch64-linux-android": ("apex", "linux/arm64"),
    "x86_64-linux-android": ("apex-x86", "linux/amd64"),
}
LIBRARIES = {
    "probe": ["libmathbox.so"],
    "object-caller": [],
    "native-caller": ["libnative.so"],
    "reference-caller": ["libreference.so"],
}
LIBPATH = "/work:/apex/com.android.runtime/lib64/bionic:/apex/com.android.runtime/lib64"


def run(sdk, target, probe, *, expect_abort=False, source_runtime=False, repetitions=1):
    if repetitions < 1 or (expect_abort and repetitions != 1):
        raise ValueError("invalid Bionic repetition count")
    apex, platform = PLATFORMS[target]
    if probe.name not in LIBRARIES:
        raise ValueError(f"unknown Bionic probe: {probe}")
    libs = ("libc.so", "libm.so", "libdl.so", "libdl_android.so")
    archive = ["tar", "-cf", "-", "--no-xattrs", "-C", sdk, f"{apex}/bin/linker64",
               *(f"{apex}/lib64/bionic/{lib}" for lib in libs), "-C", probe.parent,
               probe.name, *([] if source_runtime else ["librunrt-link.so"]), *LIBRARIES[probe.name]]
    # Keep Bash as PID 1. The Bionic process needs ordinary signal handling,
    # including default SIGABRT termination for a call on an empty interface.
    launch = f"LD_LIBRARY_PATH={LIBPATH} /apex/com.android.runtime/bin/linker64 /work/{probe.name}"
    if expect_abort:
        command = f'{launch}; result=$?; exit "$result"'
    else:
        command = (f'for i in $(seq 1 {repetitions}); do {launch}; result=$?; '
                   'if test "$result" -ne 0; then '
                   'printf "failed repetition %s\\n" "$i" >&2; '
                   'exit "$result"; fi; done')
    script = (
        "set -eu; tar -xf -; cat >/dev/null; mkdir -p /apex /linkerconfig; "
        f'mv {apex} /apex/com.android.runtime; printf "%s\\n" "dir.work = /work" "[work]" '
        f'"namespace.default.isolated = true" "namespace.default.search.paths = {LIBPATH}" '
        '"namespace.default.permitted.paths = /work:/apex/com.android.runtime" > /linkerconfig/ld.config.txt; '
        f'ulimit -c 0; set +e; {command}'
    )
    docker = ["docker", "run", "-i", "--rm", "--network", "none", "--pull=never",
              "--platform", platform, "-w", "/work", "golang:1.27.5-bookworm", "bash", "-c", script]
    with subprocess.Popen(archive, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env=dict(os.environ, COPYFILE_DISABLE="1")) as tar:
        result = subprocess.run(docker, stdin=tar.stdout, capture_output=True, timeout=45)
        tar.stdout.close()
        tar_status = tar.wait(timeout=5)
        tar_error = tar.stderr.read().decode(errors="replace")
    receipt = {"platform": platform, "tar": tar_status, "tar_error": tar_error,
               "status": result.returncode,
               "stdout": result.stdout.decode(errors="replace"), "stderr": result.stderr.decode(errors="replace")}
    probe.with_suffix(".docker.json").write_text(json.dumps(receipt, indent=2) + "\n")
    if not tar_status:
        if not expect_abort and not result.returncode and not result.stderr:
            return result.stdout
        if expect_abort and result.returncode == 134 and not result.stdout:
            # Require both the Bionic fatal signal and Bash's matching child
            # status. A process that merely exits 134 cannot satisfy this.
            fatal = re.search(rb"libc: Fatal signal 6 \(SIGABRT\), code -1 \(SI_QUEUE\) in tid "
                              rb"(\d+) \(linker64\), pid \1 \(linker64\)\n"
                              rb"bash: line 1: +\1 Aborted +" + re.escape(launch.encode()) + rb"\n\Z",
                              result.stderr)
            if fatal:
                return result.stderr[:fatal.start()]
    raise RuntimeError(f"Bionic {target} {probe}: {receipt}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdk", type=Path)
    parser.add_argument("target", choices=PLATFORMS)
    parser.add_argument("probe", type=Path)
    parser.add_argument("--repeat", type=int, default=1,
                        help="run the same binary repeatedly inside one guest")
    parser.add_argument("--source-runtime", action="store_true",
                        help="the caller's Run library contains the runtime")
    args = parser.parse_args()
    sys.stdout.buffer.write(run(args.sdk.resolve(), args.target, args.probe.resolve(),
                                repetitions=args.repeat, source_runtime=args.source_runtime))
