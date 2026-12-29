#!/usr/bin/env python3
"""An adb stand-in backed by the Docker Bionic guest of matrix_bionic64.py.

It checks android_device.py without a device. start launches a disposable
container with the SDK's runtime APEX, a linker configuration for
/data/local/tmp and /system/bin/linker64, then prints its name. Set
BIONIC_ADB_CONTAINER to that name for the adb subcommands below. stop
removes the container. No host directory is mounted.

  name=$(python3 tests/native_codegen/bionic_adb.py start SDK x86_64-linux-android)
  BIONIC_ADB_CONTAINER=$name python3 tests/native_codegen/android_device.py run \\
      --adb "python3 tests/native_codegen/bionic_adb.py" --out device --repeat 20 --receipt r.json
  python3 tests/native_codegen/bionic_adb.py stop "$name"

Supported adb subcommands: wait-for-device, push LOCAL REMOTE, shell SCRIPT.
"""
import os
from pathlib import Path
import subprocess
import sys

from matrix_bionic64 import PLATFORMS

IMAGE = "golang:1.27.5-bookworm"
SETUP = """set -eu
mkdir -p /apex /linkerconfig /system/bin /data/local/tmp
ln -s /apex/com.android.runtime/bin/linker64 /system/bin/linker64
printf '%s\\n' 'dir.data = /data/local/tmp' '[data]' 'namespace.default.isolated = true' \\
  'namespace.default.search.paths = /apex/com.android.runtime/lib64/bionic' \\
  'namespace.default.permitted.paths = /data:/apex/com.android.runtime' > /linkerconfig/ld.config.txt
cat > /usr/local/bin/getprop <<'EOF'
#!/bin/sh
case "$1" in
  ro.build.fingerprint) echo docker-bionic-guest ;;
  ro.build.version.sdk) echo 34 ;;
  ro.product.cpu.abi) uname -m ;;
  *) echo ;;
esac
EOF
chmod 755 /usr/local/bin/getprop
"""


def docker(*argv, **kwargs):
    return subprocess.run(["docker", *argv], **kwargs)


def start(sdk, target):
    apex, platform = PLATFORMS[target]
    created = docker("run", "-d", "--rm", "--network", "none", "--pull=never", "--platform", platform,
                     IMAGE, "sleep", "infinity", capture_output=True, text=True, check=True)
    name = created.stdout.strip()
    docker("exec", name, "bash", "-c", SETUP, check=True)
    docker("cp", str(Path(sdk) / apex), f"{name}:/apex/com.android.runtime", check=True,
           stdout=subprocess.DEVNULL)
    print(name)


def adb(argv):
    name = os.environ["BIONIC_ADB_CONTAINER"]
    if argv[:1] == ["wait-for-device"]:
        running = docker("inspect", "-f", "{{.State.Running}}", name, capture_output=True, text=True)
        return 0 if running.stdout.strip() == "true" else 1
    if argv[:1] == ["push"] and len(argv) == 3:
        return docker("cp", argv[1], f"{name}:{argv[2]}", stdout=subprocess.DEVNULL).returncode
    if argv[:1] == ["shell"] and len(argv) == 2:
        # Each Bionic launch is a separate process, as with adb shell.
        return docker("exec", name, "bash", "-c", "ulimit -c 0; " + argv[1]).returncode
    sys.stderr.write(f"bionic_adb: unsupported command {argv!r}\n")
    return 2


def main():
    argv = sys.argv[1:]
    if argv[:1] == ["start"] and len(argv) == 3:
        start(argv[1], argv[2])
    elif argv[:1] == ["stop"] and len(argv) == 2:
        docker("rm", "-f", argv[1], check=True, stdout=subprocess.DEVNULL)
    else:
        sys.exit(adb(argv))


if __name__ == "__main__":
    main()
