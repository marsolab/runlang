#!/usr/bin/env python3
"""Build Run iOS Simulator libraries, verify them, and execute them in a booted simulator.

For each client the script links a Run shared library (`run build --shared`) and an
independent Xcode-compiled C caller, checks the Mach-O platform, architecture and
code signatures, and then runs the caller with `xcrun simctl spawn` against a
simulator it created and booted itself. Standard output is compared with the
expected fixture, exactly as tests/native_codegen/source_mobile.py does for Android.

  ios_simulator.py --compiler run-out/bin/run --prefix run-out --target aarch64-ios-simulator --out DIR
  ios_simulator.py ... --dry-run      print the plan without touching Xcode or the simulator
  ios_simulator.py ... --build-only   build and verify, do not boot a simulator
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from common import ROOT, write_json
from matrix import IOS
from mobile_reference import ios_flags
from source_bootstrap import HERE, run
from source_cases import programs

# Like mobile_reference.ios_flags: prefer the full Xcode when only the command line tools are selected.
if Path("/Applications/Xcode.app/Contents/Developer").is_dir():
    os.environ.setdefault("DEVELOPER_DIR", "/Applications/Xcode.app/Contents/Developer")

MINIMUM = "15.0"
EXPECTED_PLATFORM = "IOSSIMULATOR"
ARCH = {"aarch64-ios-simulator": "arm64", "x86_64-ios-simulator": "x86_64"}

ENTRY = (
    "extern void run_main__main(void);\n"
    "extern int run_native_boot(int, char **, void (*)(void));\n"
    "int main(int argc, char **argv) { return run_native_boot(argc, argv, run_main__main); }\n")


def sh(*argv, **kwargs):
    return subprocess.run([str(a) for a in argv], check=True, capture_output=True, text=True, **kwargs).stdout


def cases(target):
    """(name, kind, source, expected) for every fixture executed in the simulator."""
    yield "object-caller", "object", HERE / "mathbox", b"ABI OK\n"
    yield "probe", "probe", HERE / "mathbox", b"ABI OK\n"
    for i, (case, expected) in enumerate(programs(target)):
        name = case.parent.name if case.stem == "main" else case.stem
        yield f"{i:02d}-{name}", "program", case, expected


def verify_image(path, target):
    """Signature, platform and architecture of one Mach-O file."""
    sh("codesign", "--verify", "--strict", path)
    info = subprocess.run(["codesign", "-dv", path], capture_output=True, text=True).stderr
    build = sh("xcrun", "vtool", "-show-build", path)
    if f"platform {EXPECTED_PLATFORM}" not in build:
        raise AssertionError(f"{path.name}: expected platform {EXPECTED_PLATFORM}\n{build}")
    archs = sh("lipo", "-archs", path).split()
    if archs != [ARCH[target]]:
        raise AssertionError(f"{path.name}: architectures {archs}")
    return {"file": path.name, "signature": re.findall(r"Signature=.*|flags=.*", info)}


def build(compiler, prefix, target, folder, dry):
    """Link every case; return {name: (binary, expected)} and the verification records."""
    folder.mkdir(parents=True, exist_ok=True)
    flags = ["--runtime-prefix", prefix, "--target", target]
    source = ROOT / "src/runtime"
    built, records, failures = {}, [], []
    if dry:
        for name, kind, src, expected in cases(target):
            print(f"plan: {name} ({kind}) from {src.relative_to(ROOT.parent)}, expect {expected[:30]!r}")
        return built, records, failures
    cc, ext, _ = ios_flags(IOS[target][0], MINIMUM)
    client_flags = ["-Wl,-rpath,@executable_path"]
    entry = folder / "entry.c"
    entry.write_text(ENTRY)

    def client(out, caller, *inputs):
        subprocess.run([*cc, caller, *inputs, *client_flags, "-o", out], check=True)
        # Xcode's linker signs arm64 output only; an x86-64 client is unsigned.
        # Signing it ad hoc is what an Xcode build does. The Run-built images
        # are never re-signed: they must be signed by Run itself.
        if subprocess.run(["codesign", "--verify", out], capture_output=True).returncode != 0:
            subprocess.run(["codesign", "--force", "-s", "-", out], check=True, capture_output=True)
        return out

    runtime = folder / "runtime.o"
    run(folder, compiler, "build-runtime", *flags, "-o", runtime, source)
    for name, kind, src, expected in cases(target):
        work = folder / name
        try:
            work.mkdir()
            if kind == "object":
                obj = work / "mathbox.o"
                run(work, compiler, "build", *flags, "--backend=native", "-c", "-o", obj, src)
                binary = client(work / name, HERE / "caller.c", obj, runtime)
                images = [binary]
            else:
                dylib = work / (("libmathbox" if kind == "probe" else "libnative") + "." + ext)
                run(work, compiler, "build", *flags, "--runtime-source", source, "--shared", "-o", dylib, src)
                deps = sh("otool", "-L", dylib)
                if f"@rpath/{dylib.name}" not in deps or "librunrt" in deps:
                    raise AssertionError(deps)
                binary = client(work / name, HERE / "caller.c" if kind == "probe" else entry, dylib)
                images = [dylib, binary]
            records += [{"case": name, **verify_image(image, target)} for image in images]
            built[name] = (binary, expected)
        except (AssertionError, subprocess.CalledProcessError, OSError) as err:
            detail = getattr(err, "stderr", "") or ""
            failures.append({"name": name, "phase": "build", "error": (str(err) + detail)[:2000]})
    return built, records, failures


def pick_runtime(minimum):
    data = json.loads(sh("xcrun", "simctl", "list", "-j", "runtimes", "available"))
    ios = [r for r in data["runtimes"] if r.get("platform", "iOS") == "iOS" and r["identifier"].split(".")[-1].startswith("iOS")]
    if not ios:
        raise SystemExit("No iOS simulator runtime is installed on this runner")
    key = lambda r: tuple(int(x) for x in re.findall(r"\d+", r["version"]))
    best = max(ios, key=key)
    if key(best) < tuple(int(x) for x in minimum.split(".")):
        raise SystemExit(f"Newest iOS runtime {best['version']} is older than {minimum}")
    return best


def pick_device(runtime):
    kinds = [d for d in runtime.get("supportedDeviceTypes", []) if "iPhone" in d["name"]]
    if not kinds:
        raise SystemExit(f"Runtime {runtime['name']} lists no iPhone device type")
    return kinds[-1]


class Simulator:
    def __init__(self):
        self.runtime = pick_runtime(MINIMUM)
        self.device_type = pick_device(self.runtime)
        self.udid = None

    def __enter__(self):
        self.udid = sh("xcrun", "simctl", "create", "run-platform-verify",
                       self.device_type["identifier"], self.runtime["identifier"]).strip()
        sh("xcrun", "simctl", "boot", self.udid)
        subprocess.run(["xcrun", "simctl", "bootstatus", self.udid, "-b"], check=True, timeout=900,
                       stdout=subprocess.DEVNULL)
        return self

    def __exit__(self, *exc):
        if self.udid:
            subprocess.run(["xcrun", "simctl", "shutdown", self.udid], capture_output=True)
            subprocess.run(["xcrun", "simctl", "delete", self.udid], capture_output=True)

    def spawn(self, binary):
        return subprocess.run(["xcrun", "simctl", "spawn", self.udid, binary], capture_output=True, timeout=180)

    def describe(self):
        return {"runtime": self.runtime["name"], "runtime_version": self.runtime["version"],
                "runtime_build": self.runtime.get("buildversion"), "device_type": self.device_type["name"],
                "xcode": sh("xcodebuild", "-version").strip().replace("\n", " ")}


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--compiler", required=True, type=Path)
    cli.add_argument("--prefix", required=True, type=Path)
    cli.add_argument("--target", required=True, choices=sorted(ARCH))
    cli.add_argument("--out", required=True, type=Path)
    cli.add_argument("--results", type=Path)
    cli.add_argument("--dry-run", action="store_true")
    cli.add_argument("--build-only", action="store_true")
    args = cli.parse_args()
    out = args.out.resolve()
    if out.exists() and not args.dry_run:
        shutil.rmtree(out)
    built, records, failures = build(args.compiler.resolve(), args.prefix.resolve(), args.target, out, args.dry_run)
    if args.dry_run:
        print("plan: create and boot a simulator, `xcrun simctl spawn` each caller, delete the simulator")
        return 0
    passed, simulator = [], {}
    if not args.build_only:
        with Simulator() as sim:
            simulator = sim.describe()
            print(f"booted {simulator}", flush=True)
            for name, (binary, expected) in built.items():
                proc = sim.spawn(binary)
                if proc.returncode == 0 and proc.stdout == expected:
                    passed.append(name)
                    print(f"PASS {name}", flush=True)
                else:
                    failures.append({"name": name, "phase": "run", "error":
                                     f"exit {proc.returncode}, stdout {proc.stdout[:400]!r}, stderr {proc.stderr[:400]!r}, expected {expected[:120]!r}"})
                    print(f"FAIL {name}: {failures[-1]['error']}", flush=True)
    summary = {"target": args.target, "passed": len(passed), "failed": len(failures), "failures": failures,
               "built": len(built), "signature_checks": len(records), "executed_in_simulator": not args.build_only,
               "simulator": simulator, "images": records}
    if args.results:
        write_json(args.results, summary)
    print(f"{args.target}: {len(built)} built and signature-checked, {len(passed)} executed in simulator, "
          f"{len(failures)} failed", flush=True)
    return 1 if failures or (not args.build_only and len(passed) != len(built)) else 0


if __name__ == "__main__":
    sys.exit(main())
