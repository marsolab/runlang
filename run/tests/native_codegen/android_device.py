#!/usr/bin/env python3
"""Run the Android stack-walk regression (#472) on a device or emulator.

build compiles each 64-bit Android program from source_cases.py as a Run
shared library with the source runtime, links the NDK caller used by
source_mobile.py and, on x86-64, the GWP-ASan control without Run code.

run pushes those files with adb and launches them in one shell per batch:
every program once normally and once with GWP-ASan sampling every
allocation, then memory_buffers.run --repeat times in each mode. On x86-64
the control must fault only when it frees sampled memory on an mmap'd
main-thread stack, which shows that the device exercises the stack walk.
The JSON receipt records the device, hashes, counts and failing launches.

  python3 tests/native_codegen/android_device.py build --compiler run-out/bin/run \\
      --prefix run-out --ndk "$ANDROID_NDK_HOME" --out device
  python3 tests/native_codegen/android_device.py run --out device --repeat 1000 \\
      --receipt device/receipt.json

--adb selects the adb command. bionic_adb.py provides one backed by the
Docker Bionic guest for checking this script without a device.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DEVICE = "/data/local/tmp/run-472"
GWP_ASAN = "GWP_ASAN_SAMPLE_RATE=1 GWP_ASAN_PROCESS_SAMPLING=1"
ENTRY = ("extern void run_main__main(void);\n"
         "extern int run_native_boot(int, char **, void (*)(void));\n"
         "int main(int argc, char **argv) { return run_native_boot(argc, argv, run_main__main); }\n")
REPEATED = "memory_buffers"


def build(args):
    sys.path.insert(0, str(HERE))
    from mobile_reference import android_flags
    from source_cases import programs
    from matrix import ANDROID

    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    cc, _, _ = android_flags(ANDROID[args.target][0], str(args.ndk), args.api)
    link = ["-Wl,-z,defs,--no-allow-shlib-undefined", "-lc", "-lm", "-ldl"]
    entry = out / "entry.c"
    entry.write_text(ENTRY)
    env = {"PATH": "", "HOME": str(out), "TMPDIR": str(out)}
    manifest = {"target": args.target, "programs": []}
    for case, expected in programs(args.target):
        name = case.stem if case.stem != "main" else case.parent.name
        if any(p["name"] == name for p in manifest["programs"]):
            name = f"{case.parent.name}-{case.stem}"
        folder = out / name
        folder.mkdir()
        subprocess.run([args.compiler.resolve(), "build", "--runtime-prefix", args.prefix.resolve(),
                        "--target", args.target, "--runtime-source", ROOT / "src/runtime", "--shared",
                        "-o", folder / "libnative.so", case], cwd=out, env=env, check=True,
                       stdout=subprocess.DEVNULL)
        subprocess.run([*cc, entry, folder / "libnative.so", *link, "-o", folder / "native-caller"], check=True)
        (folder / "expected").write_bytes(expected)
        manifest["programs"].append({"name": name, "source": case.relative_to(ROOT.parent).as_posix()})
    if args.target == "x86_64-linux-android":
        control = out / "gwp-control"
        control.mkdir()
        subprocess.run([*cc, "-O1", HERE / "bionic_gwp_control.c", *link, "-o", control / "gwp-control"], check=True)
        manifest["control"] = "gwp-control"
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Device:
    def __init__(self, adb):
        self.adb = shlex.split(adb)

    def call(self, *argv, timeout=600):
        return subprocess.run([*self.adb, *argv], capture_output=True, timeout=timeout)

    def shell(self, script, timeout=3600):
        # Report the status in band. Older adb servers drop the remote status.
        result = self.call("shell", f"{script}\necho __status=$?", timeout=timeout)
        text = result.stdout.decode(errors="replace").replace("\r\n", "\n")
        body, _, status = text.rpartition("__status=")
        if result.returncode or not status.strip().isdigit():
            raise RuntimeError(f"adb shell failed: {result.returncode} {text!r} {result.stderr!r}")
        return body, int(status)

    def prop(self, name):
        return self.shell(f"getprop {name}")[0].strip()


def batch(folder, binary, count, gwp, arguments=""):
    """A device shell loop. Each launch must exit 0 and print the expected bytes."""
    env = f"{GWP_ASAN} " if gwp else ""
    return (f"cd {DEVICE}/{folder} || exit 90\n"
            f"n=0; failed=0\n"
            f"while [ $n -lt {count} ]; do n=$((n+1))\n"
            f"  {env}LD_LIBRARY_PATH={DEVICE}/{folder} ./{binary}{arguments} >out 2>err; s=$?\n"
            f"  if [ $s -ne 0 ] || ! cmp -s out expected; then failed=$((failed+1))\n"
            f"    if [ $failed -le 5 ]; then echo \"launch $n status $s\"; head -c 400 err; fi; fi\n"
            f"done\n"
            f"echo \"launches $n failed $failed\"")


def counted(text):
    last = text.strip().splitlines()[-1].split()
    if len(last) != 4 or last[0] != "launches" or last[2] != "failed":
        raise RuntimeError(f"unexpected batch output {text!r}")
    return int(last[1]), int(last[3])


def run(args):
    out = args.out.resolve()
    manifest = json.loads((out / "manifest.json").read_text())
    device = Device(args.adb)
    if device.call("wait-for-device", timeout=600).returncode:
        raise SystemExit("adb wait-for-device failed")
    receipt = {
        "issue": 472,
        "target": manifest["target"],
        "repeat": args.repeat,
        "device": {name: device.prop(name) for name in (
            "ro.build.fingerprint", "ro.build.version.sdk", "ro.product.cpu.abi", "ro.kernel.qemu")},
        "kernel": device.shell("uname -a")[0].strip(),
        "sha256": {str(p.relative_to(out)): digest(p) for p in sorted(out.rglob("*"))
                   if p.is_file() and p.name in ("libnative.so", "native-caller", "gwp-control")},
        "programs": [],
        "repeated": {},
        "control": {},
    }
    device.shell(f"rm -rf {DEVICE} && mkdir -p {DEVICE}")
    folders = [p["name"] for p in manifest["programs"]] + ([manifest["control"]] if "control" in manifest else [])
    for folder in folders:
        pushed = device.call("push", str(out / folder), DEVICE + "/", timeout=1200)
        if pushed.returncode:
            raise SystemExit(f"adb push {folder} failed: {pushed.stderr!r}")
    device.shell(f"chmod 755 {DEVICE}/*/native-caller {DEVICE}/*/gwp-control 2>/dev/null; true")
    failures = 0
    for program in manifest["programs"]:
        row = {"name": program["name"]}
        for gwp in (False, True):
            text, _ = device.shell(batch(program["name"], "native-caller", 1, gwp))
            _, failed = counted(text)
            row["gwp_asan" if gwp else "normal"] = "pass" if not failed else text.strip()
            failures += failed
        receipt["programs"].append(row)
    for gwp in (False, True):
        text, _ = device.shell(batch(REPEATED, "native-caller", args.repeat, gwp), timeout=60 + 5 * args.repeat)
        launches, failed = counted(text)
        receipt["repeated"]["gwp_asan" if gwp else "normal"] = {
            "program": REPEATED, "launches": launches, "failed": failed, "log": text.strip()[-4000:]}
        failures += failed
    if "control" in manifest:
        folder = manifest["control"]
        for mode in ("main", "thread-mmap", "main-mmap"):
            device.shell(f"cd {DEVICE}/{folder} && printf '%s ok\\n' {mode} > expected")
            text, _ = device.shell(batch(folder, "gwp-control", 1, True, f" {mode}"))
            _, failed = counted(text)
            status = next((line.split()[3] for line in text.splitlines() if line.startswith("launch ")), "0")
            receipt["control"][mode] = {"failed": failed, "status": int(status), "log": text.strip()}
        control = receipt["control"]
        # Signal 11 appears as 139 in the device shell.
        active = (not control["main"]["failed"] and not control["thread-mmap"]["failed"]
                  and control["main-mmap"]["status"] == 139)
        receipt["control"]["trigger_active"] = active
        if not active:
            failures += 1
    receipt["failures"] = failures
    receipt["result"] = "pass" if not failures else "fail"
    args.receipt.write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps({k: receipt[k] for k in ("device", "repeated", "control", "failures", "result")}, indent=2))
    if failures:
        raise SystemExit(f"{failures} failing launches or an inactive control; see {args.receipt}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build")
    b.add_argument("--compiler", type=Path, required=True)
    b.add_argument("--prefix", type=Path, required=True)
    b.add_argument("--ndk", type=Path, required=True)
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--target", default="x86_64-linux-android",
                   choices=["x86_64-linux-android", "aarch64-linux-android"])
    b.add_argument("--api", type=int, default=29)
    r = sub.add_parser("run")
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--repeat", type=int, default=1000)
    r.add_argument("--receipt", type=Path, required=True)
    r.add_argument("--adb", default="adb")
    args = parser.parse_args()
    if args.command == "build":
        build(args)
    else:
        if args.repeat < 1:
            parser.error("--repeat must be positive")
        run(args)


if __name__ == "__main__":
    main()
