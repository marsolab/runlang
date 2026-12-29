"""Check the bootstrap snapshots and standalone native runtime objects."""

import argparse
import os
import platform
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "src/runtime"
C_RUNTIME = ROOT / "stage0/runtime"
TOOLS = ROOT / "ecosystem/tools"
sys.path.insert(0, str(TOOLS))
import runtime_headers


def verify_installed(build, zig, work):
    # Apple's linker rejects Mach-O members aligned to only four bytes.
    prefix = build[0].parents[1]
    cc = [zig, "cc"]
    if platform.system() == "Darwin" and shutil.which("clang"):
        cc = ["clang", f"-mmacosx-version-min={platform.mac_ver()[0]}"]
    # A client may include just one SDK header. A translation unit per
    # header catches both missing transitive includes and duplicated types.
    headers = work / "headers"
    headers.mkdir()
    for path in sorted(C_RUNTIME.glob("run_*.h")):
        if path.name.endswith(("_decls.h", "_snapshot.h")):
            continue
        (headers / (path.stem + ".c")).write_text(f'#include "{path.name}"\n' * 2)
    subprocess.run([*cc, "-std=c11", "-D_GNU_SOURCE", "-Wall", "-Wextra", "-Werror",
                    "-I", prefix / "include/run", "-c", *sorted(headers.glob("*.c"))],
                   cwd=headers, check=True)
    libraries = [prefix / "lib/librunrt.a"]
    if (prefix / "lib/librunxev.a").exists():
        libraries.append(prefix / "lib/librunxev.a")
    if platform.system() == "Linux":
        libraries.append("-lunwind")
    # Put the client's main before the archive's optional Run entry point.
    # zig cc can place objects compiled from source after input archives.
    clients = []
    for name in ("installed", "installed_simd"):
        client = work / f"{name}.o"
        subprocess.run([*cc, "-fsanitize=undefined", "-I", prefix / "include/run", "-c",
                        Path(__file__).with_name(f"{name}.c"), "-o", client], check=True)
        clients.append(client)
    if platform.system() in ("Darwin", "Linux"):
        body = work / "string_return.inc"
        subprocess.run([*build, "-c", "--emit-c-only", body,
                        Path(__file__).with_name("string_return.run")], check=True)
        obj = work / "string_return.o"
        exe = work / "string_return"
        subprocess.run([*cc, "-O2", "-D_GNU_SOURCE", "-UNDEBUG", "-fsanitize=undefined",
                        "-I", prefix / "include/run", "-I", work, "-c",
                        Path(__file__).with_name("string_return.c"), "-o", obj], check=True)
        subprocess.run([*cc, "-fsanitize=undefined", obj, *libraries,
                        "-lpthread", "-o", exe], check=True)
        subprocess.run([exe], check=True)
        poller = work / "poller"
        # Existing clients may link just the public event archive.
        obj = work / "poller.o"
        subprocess.run([*cc, "-O2", "-D_GNU_SOURCE", "-UNDEBUG", "-fsanitize=undefined",
                        "-I", prefix / "include/run", "-c", Path(__file__).with_name("poller.c"),
                        "-o", obj], check=True)
        subprocess.run([*cc, "-fsanitize=undefined", obj, prefix / "lib/librunxev.a", "-lpthread",
                        "-o", poller], check=True)
        subprocess.run([poller], check=True, timeout=15)
        if platform.system() == "Linux":
            # Exercise the fallback even on hosts with a working io_uring.
            fallback = work / "epoll"
            subprocess.run([*cc, "-O2", "-UNDEBUG", "-D_GNU_SOURCE", "-DRUN_FORCE_EPOLL",
                            "-fsanitize=undefined", obj, "-x", "c", C_RUNTIME / "run_events_snapshot.inc",
                            "-x", "none", "-lpthread", "-o", fallback], check=True)
            env = dict(os.environ)
            if os.access("/proc/self/fd", os.R_OK | os.X_OK):
                env["RUN_EXPECT_POLLER"] = "epoll"
            else:
                env.pop("RUN_EXPECT_POLLER", None)
            subprocess.run([fallback], env=env, check=True, timeout=15)
        clock = work / "clock"
        obj = work / "clock.o"
        subprocess.run([*cc, "-O1", "-D_GNU_SOURCE", "-UNDEBUG", "-fsanitize=undefined",
                        "-I", C_RUNTIME, "-c", Path(__file__).with_name("clock.c"),
                        "-o", obj], check=True)
        subprocess.run([*cc, "-fsanitize=undefined", obj, *libraries, "-lpthread",
                        "-o", clock], check=True)
        subprocess.run([clock], env=dict(os.environ, RUN_MAXPROCS="1"), check=True, timeout=20)
    if platform.system() == "Linux" and platform.machine() in ("aarch64", "arm64"):
        repeats = int(os.environ.get("RUN_CONTENTION_REPEATS", "1"))
        for flags in ([], ["-DRUN_DISABLE_LSE"]):
            obj = work / "contention.o"
            exe = work / "contention"
            subprocess.run([*cc, "-O3", "-D_GNU_SOURCE", "-fno-sanitize=all", *flags,
                            "-I", C_RUNTIME, "-I", ROOT / "tests/runtime", "-c",
                            Path(__file__).with_name("contention.c"),
                            "-o", obj], check=True)
            subprocess.run([*cc, obj, *libraries, "-lpthread", "-o", exe], check=True)
            subprocess.run([exe, str(repeats)], env=dict(os.environ, RUN_MAXPROCS="1"),
                           check=True, timeout=20 + 2 * repeats)
    for backend in ([], ["--backend=native"]):
        obj = work / "memory.o"
        exe = work / "installed"
        subprocess.run([*build, *backend, "-c", "-o", obj, RUNTIME / "core/memory.run"],
                       check=True)
        subprocess.run([*cc, "-fsanitize=undefined", *clients, obj, *libraries,
                        "-lpthread", "-o", exe], check=True)
        subprocess.run([exe], check=True)


def snapshots(build, work, update):
    subprocess.run([sys.executable, TOOLS / "decimal_powers.py",
                    RUNTIME / "system/decimal_powers.run", *([] if update else ["--check"])], check=True)
    generated = runtime_headers.generate(build, RUNTIME, work, C_RUNTIME)
    standalone = sorted(p.stem for p in RUNTIME.glob("*.run") if not p.stem.endswith("_test"))
    for name in ["core", "simd", "system", *standalone]:
        source = RUNTIME / (name if name in ("core", "system") else f"{name}.run")
        if name == "simd":
            # The header and its inline implementation share the same specialization.
            source = work / "simd.run"
        extra = ["--freestanding"] if name in ("core", "scalar") else ["--unsafe-c-abi"]
        suffix = "h" if name in ("simd", "platform", "posix_threads") else "inc"
        output = work / f"{name}.{suffix}"
        snapshot = C_RUNTIME / f"run_{name}_snapshot.{suffix}"
        subprocess.run([*build, "-c", *extra, "--emit-c-only", output, source], check=True)
        generated[snapshot] = output
    # Wait for every translation to succeed before replacing any file.
    for path, output in generated.items():
        if not path.exists() or path.read_bytes() != output.read_bytes():
            if not update:
                raise SystemExit(f"{path} differs from its Run source. Run zig build update-runtime")
            shutil.copyfile(output, path)
            print(f"Updated {path.relative_to(ROOT)}")


def verify_standalone_c(build, zig, work):
    # Compile the portable objects without any installed headers or runtime.
    # Include every word operation and the same cross-package call fixture.
    client = work / "caller-c.exe"
    units = []
    for source in (RUNTIME / "core", RUNTIME / "scalar.run",
                   ROOT / "tests/native_codegen/freestanding.run", ROOT / "tests/runtime_policy/words.run"):
        unit = work / f"standalone-{source.stem}.c"
        subprocess.run([*build, "--freestanding", "-c", "--emit-c-only", unit, source], check=True)
        header = unit.with_suffix(".h")
        subprocess.run([*build, "--freestanding", "-c", "--emit-c-prototypes", header, source],
                       check=True)
        if any(symbol in unit.read_bytes() for symbol in (b"run_native_", b"run_owner_", b"run_stack_check",
                                                         b"run_check_divisor", b"run_preemption_check",
                                                         b"run_loop_poll")):
            raise SystemExit(f"unexpected runtime dependency in {unit}")
        obj = unit.with_suffix(".o")
        subprocess.run([zig, "cc", "-std=c11", "-O2", "-ffreestanding", "-fno-builtin",
                        "-include", "stdint.h", "-include", "stdbool.h", "-include", header,
                        "-c", unit, "-o", obj], check=True)
        units.append(obj)
    subprocess.run([zig, "cc", "-I", C_RUNTIME, ROOT / "tests/runtime_policy/caller.c",
                    *units, "-o", client], check=True)
    subprocess.run([client], check=True)
    if os.name == "posix":
        for op in ("quotient", "remainder"):
            if subprocess.run([client, op], cwd=work).returncode >= 0:
                raise SystemExit(f"zero divisor did not trap in freestanding C {op}")
    bad = work / "managed.run"
    bad.write_text('package bad\npub fun test() string { return "hosted" }\n')
    output = work / "rejected.c"
    output.write_bytes(b"keep")
    result = subprocess.run([*build, "--freestanding", "-c", "--emit-c-only", output, bad],
                            capture_output=True)
    if not result.returncode or output.read_bytes() != b"keep":
        raise SystemExit("freestanding C accepted a managed value or replaced a rejected output")
    bad.write_text('package bad\npub fun test() int { return __builtin_runtime_num_cpu() }\n')
    for flags in (["--emit-c-only"], ["-o"]):
        result = subprocess.run([*build, "--freestanding", "-c", *flags, output, bad],
                                capture_output=True, text=True)
        if result.returncode != 1 or "requires a runtime" not in result.stderr or output.read_bytes() != b"keep":
            raise SystemExit(f"freestanding translation allowed a hosted intrinsic: {result}")


def verify_bindings(build, zig, work):
    # Compile the translation itself as a source file, with no handwritten
    # ABI preamble. A separate client overrides the weak default.
    (work / "example.h").write_text("""#include <stdint.h>
#include <stdbool.h>
#include <stdatomic.h>
#define SDK_LEVEL 3
#define fixed_lane(n) ((int)sizeof(struct { unsigned bit : (n) + 1; }) > 0 ? (n) : -1)
struct packet { int64_t payload; };
""")
    source = work / "bindings.run"
    source.write_text("""package example
use "unsafe"
abi {
    header("example.h")
    if unsafe.defined(SDK_LEVEL) and unsafe.macro(SDK_LEVEL) >= 3 {
        bind(CPacket, record(packet))
        bind(CPayload, member(record(packet), payload))
    } else {
        header("unavailable.h")
        bind(CPacket, other_packet)
        bind(CPayload, int64_t)
    }
    bind(CAtomicBool, atomic(bool))
    bind(CBuffer, ptr(char))
    callback(CUnary)
    prototype(apply)
    cold(unavailable)
    weak(plusOne)
    external(base, int64_t)
}
type CAtomicBool bool
type CBuffer int
type CPayload int
type CPacket struct { payload CPayload }
type CUnary = fun(int) int
pub var testEnabled CAtomicBool = true
pub var testSlot int = unsafe.threadLocal()
fun fixedLane(value i32) i32
fun apply(op CUnary, value int) int
/// Override this weak definition in the host.
pub fun plusOne(x int) int { return x + 1 }
pub fun invoke(op CUnary, x int) int { return op(x) }
fun unavailable() int { return -1 }
pub fun inspect(packet @CPacket) int {
    if not unsafe.atomicSwap(&testEnabled, false, seqCst) { return unavailable() }
    n := unsafe.hostValue(int, base) + int(packet.payload) + int(fixedLane(2))
    return apply(plusOne, n)
}
""")
    generated = work / "bindings.c"
    subprocess.run([*build, "--unsafe-c-abi", "-c", "--emit-c-only", generated, source], check=True)
    if "__attribute__((cold, noinline))" not in generated.read_text():
        raise SystemExit("lost cold function annotation")
    declarations = work / "example_api.h"
    extract = [*build, "--unsafe-c-abi", "-c", "--emit-c-prototypes", declarations, source]
    declarations.write_text("keep me")
    p = subprocess.run(extract, capture_output=True, text=True)
    if (not p.returncode or "no portable C prototype for CPacket" not in p.stderr or
            declarations.read_text() != "keep me"):
        raise SystemExit(f"ambiguous C prototype was not rejected: {p}")
    source.write_text(source.read_text().replace("bind(CPacket, other_packet)",
                                                "bind(CPacket, record(packet))"))
    subprocess.run(extract, check=True)
    if "/// Override this weak definition" not in declarations.read_text():
        raise SystemExit("prototype lost its documentation")
    if "unavailable" in declarations.read_text():
        raise SystemExit("private cold function leaked into the public header")
    client = work / "external.c"
    client.write_text("""#include "example.h"
#include "example_api.h"
int64_t base = 3;
int64_t plus_one(int64_t x) { return x + 10; }
int64_t apply(int64_t (*op)(int64_t), int64_t x) { return op(x); }
int main(void) {
    struct packet packet = { 27 };
    if (test_slot != 0) return 3;
    test_slot = 5;
    if (invoke(plus_one, 4) != 14) return 2;
    if (!test_enabled || inspect(&packet) != 42 || test_enabled) return 1;
    return inspect(&packet) != -1;
}
""")
    for opt in ("-O0", "-O3"):
        exe = work / "bindings.exe"
        subprocess.run([zig, "cc", opt, generated, client, "-o", exe], check=True)
        subprocess.run([exe], check=True)
    p = subprocess.run([*build, "-c", "--emit-c-only", work / "managed.c", source],
                       capture_output=True, text=True)
    if not p.returncode or "abi declarations require --unsafe-c-abi" not in p.stderr:
        raise SystemExit(f"unrestricted ABI declarations in a hosted build: {p}")


def verify_layouts(build, zig, work):
    source = work / "layouts.run"
    source.write_text("""package example
use "unsafe"
abi {
    header("stdbool.h")
    header("stdint.h")
    header("stddef.h")
    header("layout_api.h")
    bind(CGrid, array(array(uint32_t, 3), 2))
    layout(CPayload, example_payload_t, asUnion())
    layout(CScale, example_scale_t)
    layout(CRow, example_row_t, tag(example_row), field(count, size_t))
    layout(CChoice, example_choice_t, field(extra, uint64_t, unsafe.defined(EXAMPLE_XYZ)))
    layout(CStatus, example_status_t)
    initializer(EXAMPLE_STATUS, makeStatus)
    layout(v4i32, run_simd_v4i32_t)
    layout(v32bool, run_simd_v32bool_t)
    alias(CRow, example_record_t)
    feature(example_has_xyz, unsafe.defined(EXAMPLE_XYZ) and unsafe.macro(EXAMPLE_XYZ) == 42)
    noreturn(exampleFatal)
    tag(Hidden, opaque_handle, example_handle_t)
    define(EXAMPLE_COLUMNS, columns)
    enumeration(example_kind_t, item(EXAMPLE_NONE, 0), item(EXAMPLE_DATA, dataKind))
    enumeration(_, item(EXAMPLE_CODE, 42))
    enumeration(_, item(EXAMPLE_FAILURE, -3))
}
let dataKind i32 = 1
let columns = 3
fun exampleFatal()
type CStatus struct { pValue bool value int }
pub fun makeStatus(value int) CStatus { return CStatus{pValue: true, value: value} }
type CChoice struct {
    base u64
    extra u64
}
type Hidden struct { code int }
type CGrid struct {}
type CPayload struct {
    value int
    real f64
}
type CScale = fun(int) int
/// C and Run share the order and external spelling of these fields.
type CRow struct {
    count int
    itemGrid CGrid
    _camelCase CPayload
    scale CScale
    handle &Hidden
}
pub fun readRow(row @CRow) int {
    switch row.count {
        dataKind :: { return -1 }
        _ :: { return row.scale(row._camelCase.value) + row.count }
    }
}
""")
    header = work / "layout_api.h"
    unit = work / "layouts.c"
    for flag, dest in [("--emit-c-only", unit), ("--emit-c-prototypes", header)]:
        subprocess.run([*build, "-c", "--unsafe-c-abi", flag, dest, source], check=True)
    if "/// C and Run share" not in header.read_text():
        raise SystemExit("lost public layout documentation")
    client = work / "layout_client.c"
    client.write_text("""#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include "layout_api.h"
_Static_assert(EXAMPLE_COLUMNS == 3 && EXAMPLE_DATA == 1, "named constants");
_Static_assert(EXAMPLE_NONE == 0 && EXAMPLE_CODE == 42, "literal constants");
_Static_assert(EXAMPLE_FAILURE == -3, "signed constants");
_Static_assert(sizeof(example_payload_t) == 8, "union layout");
_Static_assert(sizeof(run_simd_v4i32_t) == 16 && _Alignof(run_simd_v4i32_t) == 16, "vector ABI");
_Static_assert(sizeof(run_simd_v32bool_t) == 32 && _Alignof(run_simd_v32bool_t) == 32, "mask ABI");
_Static_assert(_Generic((example_record_t *)0, example_row_t *: 1, default: 0), "record alias");
_Static_assert(example_has_xyz() == EXPECT_FEATURE, "client target feature");
_Static_assert(sizeof(example_choice_t) == 8 + EXPECT_FEATURE * 8, "conditional storage");
static const example_status_t initial = EXAMPLE_STATUS(41);
_Static_assert(offsetof(struct example_row, item_grid) == sizeof(size_t), "field width");
_Static_assert(sizeof(((example_row_t *)0)->item_grid[0]) == 3 * sizeof(uint32_t), "row width");
_Static_assert(sizeof(((example_row_t *)0)->item_grid) == 6 * sizeof(uint32_t), "grid size");
static int64_t twice(int64_t v) { return v * 2; }
int main(void) {
    int n = 41;
    example_status_t status = EXAMPLE_STATUS(n++ + 1);
    if (!initial.p_value || initial.value != 41 || status.value != 42 || n != 42) return 3;
    if (make_status(42).value != status.value) return 4;
    example_handle_t *handle = NULL;
    example_kind_t kind = EXAMPLE_DATA;
    example_row_t row = { .count = kind, .camelCase = { .value = 19 }, .scale = twice, .handle = handle };
    if (read_row(&row) != -1) return 1;
    row.count = 4;
    return read_row(&row) != EXAMPLE_CODE;
}
""")
    for opt, flags in [("-O0", ["-DEXPECT_FEATURE=0"]), ("-O3", ["-DEXPECT_FEATURE=1", "-DEXAMPLE_XYZ=42"])]:
        exe = work / "layout_client.exe"
        subprocess.run([zig, "cc", opt, *flags, "-Wall", "-Werror", unit, client, "-o", exe], check=True)
        subprocess.run([exe], check=True)

    # The target compiler, including a client built without the Run host,
    # chooses the concrete layout and checks assembly-visible offsets.
    source.write_text("""package contexts
use "unsafe"
abi {
    header("stdint.h")
    if unsafe.defined(VECTOR_STATE) {
        macro(EXAMPLE_SIZE, VECTOR_BYTES)
        typedef(example_word_t, uint64_t)
        bind(CBlock, aligned(array(uint8_t, 16), 16))
        declare(CWide, example_state_t, offset(vector, 16))
    } else {
        macro(EXAMPLE_SIZE, SCALAR_BYTES)
        typedef(example_word_t, uint32_t)
        declare(CSmall, example_state_t, offset(value, 0))
    }
    bind(CState, example_state_t)
    prototype(exampleSwitch)
}
type CBlock struct {}
type CWide struct { value u64 vector CBlock }
type CSmall struct { value u64 }
type CState struct {}
fun exampleSwitch(state &CState)
""")
    subprocess.run([*build, "-c", "--unsafe-c-abi", "--emit-c-only", header, source], check=True)
    client.write_text("""#define VECTOR_BYTES 8
#define SCALAR_BYTES 4
#define f_exampleSwitch 17
typedef char s_CState;
#include "layout_api.h"
_Static_assert(f_exampleSwitch == 17, "client macro shadowed");
_Static_assert(sizeof(example_word_t) == EXAMPLE_SIZE, "target alias");
_Static_assert(sizeof(example_state_t) == EXPECT_SIZE, "wrong size");
#ifdef VECTOR_STATE
_Static_assert(_Alignof(example_state_t) == 16, "wrong alignment");
#endif
void (*entry)(example_state_t *) = example_switch;
""")
    for flags in [["-DEXPECT_SIZE=8"], ["-DVECTOR_STATE", "-DEXPECT_SIZE=32"]]:
        subprocess.run([zig, "cc", *flags, "-Wall", "-Werror", "-c", client, "-o", work / "state.o"], check=True)
    source.write_text(source.read_text().replace("offset(vector, 16)", "offset(vector, 8)"))
    subprocess.run([*build, "-c", "--unsafe-c-abi", "--emit-c-only", header, source], check=True)
    error = subprocess.run([zig, "cc", "-DVECTOR_STATE", "-DEXPECT_SIZE=32", "-c", client, "-o", work / "state.o"],
                           text=True, capture_output=True)
    if not error.returncode or "example_state_t.vector offset" not in error.stderr:
        raise SystemExit("an incorrect assembly offset escaped target validation")


def verify_abi(build, zig, work):
    source = work / "raw.run"
    include = work / "raw.inc"
    raw = ["--unsafe-c-abi", "-c", "--emit-c-only", include]
    source.write_text('package headers\nabi { header("stddef.h") }\n')
    subprocess.run([*build, *raw, source], check=True)
    if include.read_text().strip().splitlines()[1:] != ['#include "stddef.h"']:
        raise SystemExit("a standalone header should contain only the requested declarations")
    source.write_text("""package small
abi { bind(CSize, size_t) }
type CSize int
pub fun clamp(n CSize) int {
    if int(n) < 1 { return 1 }
    return int(n)
}
""")
    subprocess.run([*build, *raw, source], check=True)
    # Compile the translation in isolation. Including it from the full runtime
    # would hide a missing bool, size_t or int64_t declaration.
    subprocess.run([zig, "cc", "-std=c11", "-Werror", "-x", "c", "-c", include,
                    "-o", work / "small.o"], check=True)
    source.write_text("""package example
use "unsafe"
type CHandle int
type CChars int
type CString struct { ptr CChars len int }
pub fun rawText() CString { return CString("A\\nß7\\\"?") }
pub fun rawChars() CChars { return CChars("C\\\\test") }
pub fun hasTrap() bool {
    if unsafe.hasBuiltin(__builtin_trap) { return true }
    return false
}
type CPair struct { firstValue int payload CHandle _hostValue i32 }
type CAtomic32 u32
type CAtomicNarrow int
type CAtomicPair &CPair
type CUnary = fun(x int) int
fun invokeCallback(fnValue CUnary, x int) int
fun plusTwo(x int) int { return x + 2 }
pub fun testCallback(x int) int { return invokeCallback(plusTwo, x) }
type CVaList struct {}
pub fun inspectArgs(skip i32, args ...CVaList) int {
    if skip != 0 { return 0 }
    copy := unsafe.vaCopy(args)
    a := unsafe.vaArg(args, i32)
    if unsafe.vaArg(copy, i32) != a { return -1 }
    if unsafe.vaArg(copy, f64) != 0.5 { return -2 }
    return int(a) + unsafe.vaArg(copy, int)
}
type CCallbacks struct { cb CUnary }
pub fun literalDivision(n int) int {
    return n / (2 + 1) + n % 8 + n / -1 + n % -1
}
pub fun highProduct(a int, b int) int { return unsafe.mulHigh(a, b) }
pub fun hostFeature(callbacks @CCallbacks) bool {
    if not (unsafe.defined(_HOST_FEATURE) or unsafe.defined(HOST_ABSENT)) {
        return unsafe.constant(MISSING_PLATFORM_HEADER) != 0
    } else if unsafe.defined(HOST_ABSENT) {
        return unsafe.constant(MISSING_PLATFORM_HEADER) != 0
    } else if unsafe.defined(_HOST_FEATURE) and not unsafe.defined(HOST_ABSENT) {
        p := unsafe.hostPointer(i32, hostCounter)
        p.* = i32(callbacks.cb(40))
        if unsafe.fieldSize(CPair, _hostValue) != 4 { return false }
        if unsafe.fieldOffset(CPair, payload) != 8 { return false }
        return unsafe.hostValue(i32, hostCounter) == 41 and unsafe.defined(_HOST_FEATURE)
    } else {
        return false
    }
}
var previous &CPair = unsafe.threadLocal()
var initial CPair = unsafe.constant(HOST_PAIR)
let table = unsafe.staticArray(CPair, HOST_LENGTH)
let words = unsafe.staticWords(0, 0xffffffffffffffff, 0x8000000000000000)
pub fun updateStorage(slot &CAtomicPair) bool {
    if unsafe.offset(words, 1).* != u64(-1) or unsafe.offset(words, 2).* != u64(unsafe.shiftLeft(1,63)) { return false }
    unsafe.offset(table, 1).* = initial
    entry := unsafe.offset(table, 1)
    previous = unsafe.atomicSwap(slot, entry, acqRel)
    if unsafe.address(previous) != 0 { return false }
    if unsafe.atomicCompareExchange(slot, &previous, entry, acquire, acquire) { return false }
    if unsafe.address(previous) != unsafe.address(entry) { return false }
    return unsafe.atomicCompareExchange(slot, &previous, entry, acqRel, relaxed)
}
fun _HostAdd(value int) int
var count int
// Model a C size_t narrower than Run's int, including the high bytes
// of the expected value after a failed compare-exchange.
pub fun updateNarrow(counter &CAtomicNarrow) bool {
    expected := -1
    if unsafe.atomicCompareExchange(counter, &expected, 7, seqCst, acquire) { return false }
    if expected != 4294967294 { return false }
    if not unsafe.atomicCompareExchange(counter, &expected, 7, release, relaxed) { return false }
    return expected == 4294967294
}
pub fun updateCounter(counter &CAtomic32) bool {
    unsafe.atomicStore(counter, 1, release)
    if unsafe.atomicLoad(counter, acquire) != 1 { return false }
    if unsafe.atomicFetchAdd(counter, 2, relaxed) != 1 { return false }
    if unsafe.atomicFetchSub(counter, 1, acqRel) != 3 { return false }
    var expected u32
    if unsafe.atomicCompareExchange(counter, &expected, 5, seqCst, acquire) { return false }
    if expected != 2 { return false }
    if not unsafe.atomicCompareExchange(counter, &expected, 5, release, relaxed) { return false }
    unsafe.atomicFence(seqCst)
    return unsafe.atomicSwap(counter, 6, seqCst) == 5
}
pub fun updatePair(pair &CPair) int {
    count = count + 1
    next := unsafe.pointer(CPair, unsafe.address(pair))
    next.firstValue = _HostAdd(next.firstValue)
    next._hostValue = i32(unsafe.constant(HOST_NUMBER))
    next.payload = CHandle(unsafe.alignOf(CPair) + count)
    return unsafe.sizeOf(CPair)
}
""")
    subprocess.run([*build, *raw, source], check=True)
    expected = include.read_bytes()
    if any(item in expected for item in (b"run_stack_check", b"run_preemption_check", b"run_loop_poll",
                                         b"run_owner_", b"run_check_divisor")):
        raise SystemExit("unexpected managed call in a runtime ABI unit")
    caller = work / "raw.c"
    caller.write_text("""#include <stdint.h>
#include <stdbool.h>
#include <stdatomic.h>
#include <stdarg.h>
typedef va_list s_CVaList;
typedef _Atomic uint32_t s_CAtomic32;
typedef _Atomic uint32_t s_CAtomicNarrow;
typedef void *s_CHandle;
typedef const char *s_CChars;
typedef struct { const char *ptr; int64_t len; bool managed; } s_CString;
#include <string.h>
#define HOST_NUMBER 0x1234
#define _HOST_FEATURE 0
static int32_t hostCounter;
typedef int64_t (*s_CUnary)(int64_t);
typedef struct { s_CUnary cb; } s_CCallbacks;
typedef struct { int64_t first_value; s_CHandle payload; int32_t hostValue; } s_CPair;
typedef _Atomic(s_CPair *) s_CAtomicPair;
#define HOST_LENGTH 3
#define HOST_PAIR { .first_value = 41, .hostValue = 42 }
static int64_t HostAdd(int64_t x) { return x + 1; }
static int64_t invoke_callback(s_CUnary callback, int64_t x) { return callback(x); }
#include "raw.inc"
int main(void) {
    if (test_callback(40) != 42) return 13;
    s_CString text = raw_text();
    if (text.len != 7 || text.managed || memcmp(text.ptr, "A\\nß7\\\"?", 8)) return 11;
    if (strcmp(raw_chars(), "C\\\\test") || !has_trap()) return 12;
    if (literal_division(11) != -5 || (uint64_t)literal_division(INT64_MIN) != (uint64_t)(INT64_MIN / 3) + (uint64_t)INT64_MIN) return 7;
    if (high_product(-1, -1) != -2 || high_product(INT64_MIN, -1) != INT64_MAX) return 8;
    uint64_t a = 123456789, b = 12345;
    for (int i = 0; i < 10000; ++i) {
        a = a * UINT64_C(6364136223846793005) + 1;
        b = b * UINT64_C(1442695040888963407) + 1;
#if defined(__clang__) && (defined(__x86_64__) || defined(__aarch64__))
        if ((uint64_t)high_product(a, b) != (uint64_t)(((__uint128_t)a * b) >> 64)) return 9;
#endif
    }
    if (inspect_args(1) || inspect_args(0, 7, 0.5, INT64_C(8)) != 15) return 6;
    const s_CCallbacks callbacks = { HostAdd };
    if (!host_feature(&callbacks) || hostCounter != 41) return 5;
    s_CAtomicPair slot = 0;
    if (!update_storage(&slot) || slot->first_value != 41 || slot->hostValue != 42) return 3;
    if (update_storage(&slot)) return 4;
    s_CAtomic32 counter = 0;
    if (!update_counter(&counter) || counter != 6) return 2;
    s_CAtomicNarrow narrow = UINT32_MAX - 1;
    if (!update_narrow(&narrow) || narrow != 7) return 13;
    s_CPair pair = {0};
    int64_t (*update)(s_CPair *) = update_pair;
    if (update(&pair) != sizeof(pair) || update(&pair) != sizeof(pair)) return 1;
    return pair.hostValue != HOST_NUMBER || pair.first_value != 2 || (uintptr_t)pair.payload != _Alignof(s_CPair) + 2;
}
""")
    exe = work / "raw.exe"
    for options in ([], ["-U__SIZEOF_INT128__"]):
        subprocess.run([zig, "cc", "-Werror", *options, caller, "-o", exe], check=True)
        subprocess.run([exe], check=True)
    for args, message in [
        (["--unsafe-c-abi"], "requires run build -c --emit-c-only"),
        ([*raw, "--unsafe-c-abi"], "duplicate option"),
        ([*raw, "--freestanding"], "requires run build -c --emit-c-only"),
        ([*raw, "--backend=native"], "requires run build -c --emit-c-only"),
        ([*raw, "-g"], "requires run build -c --emit-c-only"),
    ]:
        p = subprocess.run([*build, *args, source], capture_output=True, text=True)
        if p.returncode != 1 or message not in p.stderr or include.read_bytes() != expected:
            raise SystemExit(f"invalid ABI arguments changed output or escaped validation: {p}")
    for decl, message in [
        ('abi { header("../private.h") }', "relative header path"),
        ('abi { header("foo\\nbar") }', "relative header path"),
        ('abi { header(42) }', "relative header path"),
        ('abi { if true { header("invalid.h") } }', "target feature test"),
        ('abi { bind(CAbsent, size_t) }', "declared imported type"),
        ('abi { typedef(word_t, int)\ntypedef(word_t, int) }', "duplicate abi declaration"),
        ('abi { macro(LOCK, "INITIALIZER") }', "host constant name"),
        ('abi { macro(lock, INITIALIZER) }', "host constant name"),
        ('abi { define(NEGATIVE, -9223372036854775809) }', "integer literal outside int range"),
        ('type CWord int\nabi { bind(CWord, aligned(uint64_t, 3)) }', "constant power of two"),
        ('type CWord int\nabi { bind(CWord, aligned(uint64_t, 0)) }', "constant power of two"),
        ('type CRow struct { a int }\nabi { declare(CRow, row_t, offset(b, 0)) }', "unknown or duplicate"),
        ('type CRow struct { a int }\nabi { declare(CRow, row_t, offset(a, 0), offset(a, 0)) }',
         "unknown or duplicate"),
        ('type CA struct { a int }\ntype CB struct { b int }\n'
         'abi { declare(CA, same_t)\ndeclare(CB, same_t) }', "duplicate abi declaration"),
        ('type CSize int\nabi { bind(CSize, size_t)\nbind(CSize, int64_t) }', "duplicate abi binding"),
        ('type CSize int\nabi { bind(CSize, ptr()) }', "invalid abi host type"),
        ('type CRow struct { a int }\nabi { layout(CRow) }', "wrong argument count"),
        ('type CRow struct {}\nabi { layout(CRow, row_t) }', "nonempty struct"),
        ('type CRow int\nabi { layout(CRow, row_t) }', "record or function type"),
        ('abi { layout(v4i32, other_t) }', "canonical SDK name"),
        ('abi { alias(Unknown, handle_t) }', "no portable C prototype"),
        ('abi { feature(example_arch, true) }', "target feature test"),
        ('abi { initializer(MISSING, absent) }', "local constructor"),
        ('type CF struct { a int b int }\nabi { layout(CF, item_t)\ninitializer(ITEM, makeItem) }\n'
         'fun makeItem(p int) CF { return CF{a: p, b: p} }', "argument exactly once"),
        ('type CF struct { a int }\nabi { layout(CF, item_t)\ninitializer(ITEM, makeItem) }\n'
         'fun makeItem(p int) CF { return CF{a: 0} }', "argument exactly once"),
        ('type CF struct { a int }\nabi { layout(CF, item_t)\ninitializer(ITEM, makeItem) }\n'
         'fun makeItem(p int) CF { return CF{a: p + 1} }', "unchanged argument"),
        ('type CF struct { a int }\nabi { layout(CF, item_t)\ninitializer(ITEM, makeItem) }\n'
         'fun makeItem(p int, q int) CF { return CF{a: p} }', "at most one argument"),
        ('fun stop() int\nabi { noreturn(stop) }', "void import"),
        ('type CRow struct { a int }\nabi { layout(CRow, row_t, field(a, size_t, true)) }',
         "abi field requires a target feature test"),
        ('type CRow struct { a int }\nabi { layout(CRow, row_t, field(b, size_t)) }',
         "unknown or duplicate abi layout field"),
        ('type CRow struct { a int }\nabi { layout(CRow, row_t, field(a, int), field(a, int)) }',
         "unknown or duplicate abi layout field"),
        ('type CRow struct { aB int _a_b int }\nabi { layout(CRow, row_t) }',
         "duplicate or invalid abi layout field"),
        ('type CRow struct { a int }\nabi { if unsafe.defined(OS) { layout(CRow, row_t) } }',
         "unconditional declaration"),
        ('type CRow struct {}\nabi { bind(CRow, array(int, 0)) }', "positive decimal integer"),
        ('abi { define(X) }', "wrong argument count"),
        ('abi { define(LOW, 010) }', "abi constant requires a decimal integer"),
        ('var n = 1\nabi { define(VALUE, n) }', "abi constant requires"),
        ('let n byte = 256\nabi { define(VALUE, n) }', "exceeds declared width"),
        ('let n = true\nabi { define(VALUE, n) }', "requires an integer let"),
        ('abi { enumeration(state_t) }', "wrong argument count"),
        ('abi { enumeration(_, item(ONE)) }', "expected an abi enumeration item"),
        ('abi { enumeration(_, item(ONE, 1), item(ONE, 2)) }', "duplicate abi layout"),
        ('abi { define(ONE, 1)\nenumeration(_, item(ONE, 1)) }', "duplicate abi layout"),
        ('abi { if unsafe.defined(OS) { define(ONE, 1) } }', "requires an unconditional declaration"),
        ('type CA struct { a int }\ntype CB struct { b int }\n'
         'abi { layout(CA, same_t)\nlayout(CB, same_t) }', "duplicate abi layout"),
        ('type CSize int\nabi { callback(CSize) }', "function type"),
        ('type CSize int\nabi { tag(CSize, number) }', "local record"),
        ('abi { prototype(missing) }', "imported function"),
        ('abi { cold(missing) }', "requires a function definition"),
        ('fun absent()\nabi { cold(absent) }', "requires a function definition"),
        ('inline fun hot() {}\nabi { cold(hot) }', "conflicts with inline"),
        ('fun stop() {}\nabi { cold(stop)\ncold(stop) }', "duplicate abi cold directive"),
        ('fun stop() {}\nabi { if unsafe.defined(OS) { cold(stop) } }', "requires an unconditional declaration"),
        ('abi { unknown(bad) }', "unknown abi directive"),
        ('abi { if unsafe.macro(VERSION) < 0x20 { flag(MODE) } }', "decimal integer"),
        ('pub let table = unsafe.staticWords(1)', "private binding"),
        ("pub fun wrong() int", "ABI imports must be private"),
        ("pub fun wrong(n []int) int { return len(n) }", "unsupported in the unsafe C ABI"),
        ("pub fun wrong() int { return unsafe.address(42) }", "requires a reference or function"),
        ("pub fun wrong() int { return unsafe.constant(42) }", "requires a host constant name"),
        ("pub fun wrong() bool { if unsafe.defined(1) { return true } return false }", "requires a host identifier"),
        ("pub fun wrong() bool { if unsafe.defined() { return true } return false }", "wrong argument count"),
        ("pub fun wrong() bool { return unsafe.hasBuiltin(1) }", "requires a host identifier"),
        ("pub fun wrong() int { return unsafe.hostValue(int, a + 1) }", "requires a host identifier"),
        ("pub fun wrong() int { return unsafe.fieldOffset(int, data) }", "requires an imported record"),
        ("pub fun wrong(x ...int) {}", "final ...CVaList"),
        ("type CVaList struct {}\nfun wrong(x int, args ...CVaList)", "variadic functions require a body"),
        ("type CVaList struct {}\npub fun wrong(x f32, args ...CVaList) {}", "last fixed parameter"),
        ("type CVaList struct {}\npub fun wrong(x int, args ...CVaList) { unsafe.vaArg(args, byte) }", "default argument promotions"),
        ("pub fun wrong(p &int) { unsafe.vaCopy(p) }", "mutable CVaList"),
        ("type CUnary = fun(x int) int\nfun take(callback CUnary) int\n"
         "fun wrong(x bool) int { return 1 }\npub fun test() int { return take(wrong) }",
         "argument 1 type mismatch: expected 'CUnary'"),
        ("type CBox struct {}\npub fun wrong() int { return unsafe.fieldSize(CBox, 1) }", "requires a host identifier"),
        ("pub fun wrong() int { return unsafe.sizeOf(42) }", "requires a named ABI type"),
        ("pub fun wrong() int { return unsafe.alignOf(Absent) }", "requires a named ABI type"),
        ("pub fun wrong(p &int) int { return unsafe.atomicLoad(p, release) }", "invalid memory order"),
        ("pub fun wrong(p &int) { unsafe.atomicStore(p, 1, acquire) }", "invalid memory order"),
        ("pub fun wrong(p @int) { unsafe.atomicStore(p, 1, seqCst) }", "invalid atomic reference"),
        ("pub fun wrong(p &int, v &int) bool { return unsafe.atomicCompareExchange(p, v, 7, release, acquire) }", "invalid atomic failure order"),
        ("pub fun wrong(p &bool) { unsafe.atomicFetchSub(p, true, relaxed) }", "atomic arithmetic requires an integer"),
        ("var global int = unsafe.threadLocal(4)", "requires a typed variable"),
        ("let global = unsafe.staticArray(int, 4)", "requires a host constant name"),
        ("let global = unsafe.staticWords()", "at least one word"),
        ("let global = unsafe.staticWords(1, true)", "unsigned integer literals"),
        ("let global = unsafe.staticWords(18446744073709551616)", "outside uint64 range"),
        ("var global = unsafe.staticArray(int, MAX)", "requires an inferred let binding"),
        ("pub fun wrong() int { return unsafe.offset(12, 1).* }", "requires a reference"),
        ("var global int = 1 + 1\npub fun wrong() int { return global }", "scalar literal"),
    ]:
        source.write_text('package bad\nuse "unsafe"\n' + decl + '\n')
        p = subprocess.run([*build, *raw, source], capture_output=True, text=True)
        if p.returncode != 1 or message not in p.stderr or include.read_bytes() != expected:
            raise SystemExit(f"invalid ABI declaration changed output or escaped validation: {p}")


def verify_memory_resolution(build, work):
    # A package or function name alone does not opt into a runtime intrinsic.
    local = work / "memory"
    local.mkdir()
    (local / "custom.run").write_text(
        "package memory\n"
        "pub fun memcpy(a int, b int, n int) int { return a + b + n }\n"
        "pub fun memcmp(a int, b int, n int) int { return a - b - n }\n"
    )
    entry = work / "shadow.run"
    entry.write_text(
        'package main\nuse "fmt"\nuse "memory"\n'
        "pub fun main() {\n"
        "    fmt.println(memory.memcpy(8, 3, 0), memory.memcmp(7, 5, 0))\n"
        "}\n"
    )
    for backend in ([], ["--backend=native"]):
        exe = work / "shadow.exe"
        subprocess.run([*build, *backend, "-o", exe, entry], check=True)
        result = subprocess.run([exe], capture_output=True, text=True, check=True)
        if result.stdout.splitlines() != ["11 2"] or result.stderr:
            raise SystemExit(f"wrong memory package with {backend}: {result}")


def verify_static_strings(build, work):
    # One immortal descriptor must serve direct uses and switch tables.
    # Check each object format, including bytes past the embedded zero.
    source = work / "literals.run"
    literal = '"one\\0é and two"'
    value = "one\0é and two".encode()
    image = bytes(8) + len(value).to_bytes(8, "little") + value
    source.write_text("package literals\n"
                      f"fun value() string {{ return {literal} }}\n"
                      "fun choose(n int) string {\n"
                      "    switch n {\n"
                      f"        8 :: {{ return {literal} }}\n"
                      '        7 :: { return "early" }\n'
                      f"        6 :: {{ return {literal} }}\n"
                      '        9 :: { return "late" }\n'
                      "    }\n"
                      '    return "outside"\n'
                      "}\n"
                      "pub fun size(n int) int { return len(choose(n)) }\n"
                      "pub fun length() int { return len(value()) }\n"
                      f"pub fun at(i int) int {{ s := value()\nreturn int(s[i]) + len({literal}) }}\n")
    generated = work / "literals.c"
    subprocess.run([*build, "-c", "--emit-c-only", generated, source], check=True)
    if "run_owner_push(" in generated.read_text():
        raise SystemExit("literal returns should not acquire owned C temporaries")
    for arch in ("x86_64", "aarch64"):
        for os_name in ("macos", "linux-gnu", "windows-gnu"):
            target = f"{arch}-{os_name}"
            obj = work / f"strings-{target}.o"
            subprocess.run([*build, "--backend=native", "--target", target, "-c",
                            "-o", obj, source], check=True)
            data = obj.read_bytes()
            if data.count(image) != 1 or data.count(b".Lrun.table.") != 1 or any(name in data for name in (
                    b"run_native_str_new", b"run_native_str_chunk", b"run_native_str_frame_open",
                    b"run_native_str_retain", b"run_native_str_adopt", b"run_native_str_store")):
                raise SystemExit(f"invalid static string representation on {target}")
    # An existing SDK may have static descriptors and no table instruction.
    # Model that installation without touching the active toolchain.
    prefix = build[0].parents[1]
    compat = work / "old-sdk"
    share = compat / "share/run"
    shutil.copytree(prefix / "share/run/stdlib", share / "stdlib")
    (share / "native-abi").write_text("static-strings-v1\nunsigned-conditions-v1\n")
    (compat / "bin").mkdir()
    for tool in (prefix / "bin").glob("run-tools*"):
        if tool.is_file():
            shutil.copy2(tool, compat / "bin")
    obj = work / "strings-old.o"
    subprocess.run([*build, "--backend=native", "--runtime-prefix", compat,
                    "--target", "aarch64-linux-gnu", "-c", "-o", obj, source], check=True)
    data = obj.read_bytes()
    if data.count(image) != 1 or b".Lrun.table." in data:
        raise SystemExit("static strings require a table-free fallback for older SDKs")
    source = work / "ranges.run"
    source.write_text('package main\npub fun width(start int) int {\n'
                      '    s := "borrowed"[start..]\n    return len(s)\n}\n')
    for sdk, expected, absent in ((compat, b"run_native_str_range", b"run_native_str_frame_range"),
                                  (prefix, b"run_native_str_frame_range", b"run_native_str_range")):
        subprocess.run([*build, "--backend=native", "--runtime-prefix", sdk,
                        "--target", "aarch64-linux-gnu", "-c", "-o", obj, source], check=True)
        data = obj.read_bytes()
        if expected not in data or absent in data:
            raise SystemExit(f"wrong string range ABI for {sdk}")
    verify_loop_polls(build, work, prefix, compat)


def verify_loop_polls(build, work, prefix, compat):
    source = work / "loop.run"
    source.write_text('package main\npub fun sum(n int) int {\n'
                      '    var total = 0\n    for i in 0..n { total = total + i }\n'
                      '    return total\n}\n')
    obj = source.with_suffix(".o")
    emitted = source.with_suffix(".c")
    direct, legacy = b"run_loop_poll", b"run_preemption_check"
    for feature in (None, "loop-poll-v1", "loop-poll-v2"):
        sdk = prefix if feature == "loop-poll-v2" else compat
        if sdk == compat:
            (sdk / "share/run/native-abi").write_text(feature + "\n" if feature else "")
        args = [*build, "--runtime-prefix", sdk, "-c"]
        subprocess.run([*args, "--emit-c-only", emitted, source], check=True)
        subprocess.run([*args, "--backend=native", "--target", "aarch64-linux-gnu",
                        "-o", obj, source], check=True)
        for path in (emitted, obj):
            wide = path == obj or platform.machine().lower() in ("arm64", "aarch64", "x86_64", "amd64")
            expected = {direct} if sdk == prefix and wide else {legacy}
            if path == obj and not feature:
                expected = set()  # Original SDK uses run_morestack on each iteration.
            data = path.read_bytes()
            actual = {name for name in (legacy, direct) if name in data}
            if expected != actual or (not expected and b"run_morestack" not in data):
                raise SystemExit(f"incorrect loop poll for {feature} in {path.name}: {actual}")


def verify_sync(build, work):
    config = work / "workers.run"
    config.write_text('package main\nuse "fmt"\nuse "runtime"\n'
                      'pub fun main() { fmt.println(runtime.gomaxprocs(0)) }\n')
    for backend in ([], ["--backend=native"]):
        exe = work / "sync.exe"
        subprocess.run([*build, *backend, "-o", exe, config], check=True)
        env = {k: v for k, v in os.environ.items() if k not in ("RUN_STACK_MAX", "RUN_MAXPROCS")}
        default = subprocess.check_output([exe], env=env, text=True, timeout=20).strip()
        for limit, result in (("  \t+002xyz", "2"), ("0001", "1"), ("0", default),
                              ("-2", default), ("1" + "0" * 99, default), ("+", default)):
            p = subprocess.run([exe], env=dict(env, RUN_MAXPROCS=limit), timeout=20,
                               capture_output=True, text=True, check=True)
            if p.stdout.strip() != result or p.stderr:
                raise SystemExit(f"wrong RUN_MAXPROCS={limit!r} with {backend}: {p}")
        for limit in ("0", "1234567x", "1" + "0" * 99):
            p = subprocess.run([exe], env=dict(env, RUN_STACK_MAX=limit, RUN_MAXPROCS="1"),
                               capture_output=True, text=True, timeout=20)
            if p.returncode != 1 or "invalid RUN_STACK_MAX" not in p.stderr:
                raise SystemExit(f"wrong RUN_STACK_MAX={limit!r} with {backend}: {p}")
        source = Path(__file__).with_name("loop_poll.run")
        subprocess.run([*build, *backend, "-o", exe, source], check=True)
        for workers in (1, 2, 4):
            # One worker needs real timer preemption to pass the turn back.
            p = subprocess.run([exe], env=dict(env, RUN_MAXPROCS=str(workers), RUN_PREEMPT="1"),
                               capture_output=True, text=True, check=True, timeout=15)
            if p.stdout.splitlines() != ["8"] or p.stderr:
                raise SystemExit(f"loop poll failed with {backend} and {workers} workers: {p}")
        for case in ("sync_shared", "sync_handoff", "time_timers"):
            source = ROOT / f"tests/e2e/cases/{case}.run"
            expected = [s.removeprefix("// expect: ") for s in source.read_text().splitlines()
                        if s.startswith("// expect: ")]
            subprocess.run([*build, *backend, "-o", exe, source], check=True)
            for workers in (1, 2, 4, 8, 16):
                env = dict(os.environ, RUN_MAXPROCS=str(workers))
                for _ in range(4):
                    p = subprocess.run([exe], env=env, capture_output=True, text=True,
                                       check=True, timeout=20)
                    if p.stdout.splitlines() != expected or p.stderr:
                        raise SystemExit(f"{case} failed with {backend} and {workers} workers: {p}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--zig", default="zig")
    parser.add_argument("--runtime-prefix", type=Path, help="source prefix for the snapshot compiler")
    parser.add_argument("--update", action="store_true", help="regenerate all runtime bootstrap includes")
    args = parser.parse_args()
    build = [args.compiler.resolve(), "build"]
    if args.runtime_prefix:
        build.extend(["--runtime-prefix", args.runtime_prefix.resolve()])
    if args.update:
        os.environ["PATH"] = ""
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary)
        snapshots(build, work, args.update)
        if args.update:
            return
        verify_standalone_c(build, args.zig, work)
        verify_abi(build, args.zig, work)
        verify_bindings(build, args.zig, work)
        verify_layouts(build, args.zig, work)
        verify_memory_resolution(build, work)
        verify_static_strings(build, work)
        verify_sync(build, work)

        obj = work / "scalar.o"
        exe = work / "caller.exe"
        subprocess.run([*build, "--freestanding", "-c", "-o", obj, RUNTIME / "scalar.run"],
                       check=True)
        core = work / "core.o"
        subprocess.run([*build, "--freestanding", "-c", "-o", core, RUNTIME / "core"],
                       check=True)
        calls = work / "calls.o"
        subprocess.run([*build, "--backend=native", "--freestanding", "-c", "-o", calls,
                        ROOT / "tests/native_codegen/freestanding.run"], check=True)
        words = work / "words.o"
        subprocess.run([*build, "--freestanding", "-c", "-o", words,
                        ROOT / "tests/runtime_policy/words.run"], check=True)
        # Deliberately link without librunrt, so even an implicit stack probe fails.
        subprocess.run([args.zig, "cc", "-I", C_RUNTIME, ROOT / "tests/runtime_policy/caller.c",
                        obj, core, calls, words, "-o", exe], check=True)
        subprocess.run([exe], check=True)

        if os.name == "posix":
            verify_installed(build, args.zig, work)
            for op in ("quotient", "remainder"):
                if subprocess.run([exe, op], cwd=work).returncode >= 0:
                    raise SystemExit(f"zero divisor did not trap in {op}")

        for target_name in ("arm-linux-androideabi", "x86-linux-android",
                            "x86_64-linux-gnu", "aarch64-linux-gnu",
                            "x86_64-windows-gnu", "aarch64-windows-gnu"):
            for source in (ROOT / "tests/runtime_policy/words.run", RUNTIME / "core"):
                subprocess.run([*build, "--freestanding", "-c", "--target", target_name,
                                "-o", work / f"{source.stem}-{target_name}.o", source], check=True)

        if shutil.which("node"):
            target = ["--target", "wasm32-freestanding"]
            for source in (ROOT / "tests/runtime_policy/words.run", RUNTIME / "core"):
                wasm = work / f"{source.stem}.wasm"
                wasm_obj = work / f"{source.stem}-wasm.o"
                subprocess.run([*build, "--freestanding", "-c", *target, "-o", wasm_obj,
                                source], check=True)
                subprocess.run([build[0], "link", *target, "-o", wasm, wasm_obj], check=True)
                subprocess.run(["node", Path(__file__).with_name(f"{source.stem}.cjs"), wasm],
                               check=True)

        original = obj.read_bytes()
        source = work / "requires_runtime.run"
        source.write_text("package main\npub fun managed(n int) int { items := alloc([]int, n)\n return len(items) }\n")
        for flags, expected in [
            ([], "--freestanding requires run build -c"),
            (["-c", "--freestanding"], "duplicate option --freestanding"),
            (["-c", "--emit-c", work / "bad.c"], "incompatible with C output"),
            (["-c"], "FreestandingExternalCall"),
        ]:
            reject = subprocess.run([*build, "--freestanding", *flags, "-o", obj, source],
                                    capture_output=True, text=True)
            if not reject.returncode or expected not in reject.stderr:
                raise SystemExit(f"expected {expected}, got {reject}")
            if obj.read_bytes() != original:
                raise SystemExit("failed compilation changed the previous object")
        invalid = {
            'unsafe.loadByte("text")': ("int", "string"),
            'unsafe.load32("text")': ("int", "string"),
            'unsafe.store32("text", 1)': ("int", "string"),
            'unsafe.trailingZeros("text")': ("int", "string"),
            'unsafe.leadingZeros("text")': ("int", "string"),
            'unsafe.shiftLeft("text", 2)': ("int", "string"),
            'unsafe.shiftRight(2, "text")': ("int", "string"),
            'unsafe.bitXor(3, "text")': ("int", "string"),
            'unsafe.bitAnd("text", 2)': ("int", "string"),
            'unsafe.bitOr(1, "text")': ("int", "string"),
            'unsafe.mulHigh(1, "text")': ("int", "string"),
            'unsafe.fillBlock16(0, "text")': ("int", "string"),
            'unsafe.fillBlock32("text", 1)': ("int", "string"),
            'unsafe.moveBlock32(1, "text")': ("int", "string"),
            'unsafe.moveBlock(1, "text")': ("int", "string"),
            'unsafe.streamBlock("text", 0)': ("int", "string"),
            'unsafe.fillBlock("text", 0)': ("int", "string"),
            'unsafe.streamFillBlock(0, "text")': ("int", "string"),
            'unsafe.equal16("text", 1)': ("int", "string"),
            'unsafe.equalBlock("text", 1)': ("int", "string"),
            'unsafe.firstDifferentWord(1, "text")': ("int", "string"),
            'unsafe.loadWord("text")': ("int", "string"),
            'unsafe.storeByte(1, "text")': ("int", "string"),
            'unsafe.storeWord(1, "text")': ("int", "string"),
            'unsafe.sliceData("text")': ("[]byte", "string"),
            'unsafe.sliceData(alloc([]int, 4))': ("[]byte", "[]int"),
            'unsafe.sliceData()': ("expects one argument",),
        }
        for expression, expected in invalid.items():
            source.write_text('package bad\nuse "unsafe"\npub fun test() { ' + expression + ' }\n')
            for command in ([build[0], "check"], [*build, "--freestanding", "-c", "-o", obj],
                            [*build, "-c", "--emit-c-only", work / "bad.c"]):
                reject = subprocess.run([*command, source], capture_output=True, text=True)
                if reject.returncode != 1 or any(part not in reject.stderr for part in expected):
                    raise SystemExit(f"invalid {expression} was not diagnosed: {reject}")
    print("Runtime snapshots and freestanding native ABI verified")


if __name__ == "__main__":
    main()
