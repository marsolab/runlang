"""Compare an old C SDK with the current runtime, including foreign target ABIs.

Pass the source root created by benchmarks/runtime/baselines/restore.py as
--reference. The optional --prefix links and runs the old test clients against
the new installed libraries on the host. Cross-target checks never execute code.
"""

import argparse
from pathlib import Path
import platform
import re
import shlex
import subprocess
import sys
import tempfile

RUNTIME = Path(__file__).resolve().parents[2] / "stage0/runtime"
TARGETS = ("aarch64-macos", "x86_64-macos", "aarch64-linux-gnu", "x86_64-linux-gnu",
           "arm-linux-gnueabihf", "x86-linux-gnu", "x86_64-windows-gnu", "aarch64-windows-gnu",
           "wasm32-wasi")

HEADERS = """
#include "run_owner.h"
#include "run_poller.h"
#include "run_stacktrace.h"
#include "run_native_value.h"
#include "run_native_slice.h"
#include "run_native_channels.h"
#include "run_native_globals.h"
#include "run_native_maps.h"
#include "run_native_os.h"
#include "run_native_simd.h"
#include "run_native_string.h"
#include "run_xev.h"
#include <stddef.h>
"""

# Public record and member names from the original SDK. Keep these independent
# of header generation so a removed field or changed layout fails the check.
MEMBERS = """
run_gen_ref_t ptr generation owner ownership read_only
run_move_target_t value is_slice destination
run_dynamic_type_t name copy claim
run_interface_table_t type_id mutates
run_interface_t data methods read_only by_value
run_any_payload_t i u f s b object
run_any_t tag bits val
run_stack_frame_t function file line
run_error_t is_error context
run_exec_state_t pid exitCode success
run_exec_process_state_t pid exit_code success
run_err_int64_t is_error error_msg value
run_map_iter_t map index
run_native_cell_t kind word
run_numa_node_t node_id cpu_ids cpu_count memory_bytes
run_numa_topology_t node_count nodes distances cpu_to_node total_cpus initialized
run_allocator_t alloc_fn free_fn ctx
run_err_void is_error error_msg
run_err_run_string_t is_error error_msg value
run_err_run_slice_t is_error error_msg value
run_owner_root_t head previous slot visit depth temporary
run_owner_map_t map key_visit value_visit has_unique_children
run_poll_desc_t fd events read_g write_g closing
run_caller_info_t file line ok
run_mem_stats_t alloc_count free_count bytes_allocated bytes_freed generation_checks generation_failures
run_g_t id status stack_base stack_lo stack_size stack_committed stack_watermark context entry_fn entry_arg sched_next last_p preferred_node preempt chan_data_ptr chan_panic in_syscall
run_g_queue_t head tail len
run_local_queue_t head tail buf
run_m_t id thread current_g current_p g0 interrupted has_interrupted preempt_requested in_compute preempt_registered park_mutex park_cond parked all_next idle_next
run_p_t id status local_queue bound_m numa_node
run_metrics_t spawn_count complete_count steal_count context_switches park_count unpark_count poll_count global_queue_len local_queue_len live_g_count poll_waiter_count
run_slice_t ptr generation len cap elem_size elem_alignment owns_storage backing read_only borrowed
run_stack_entry_t ip function file line
run_string_t ptr len managed
run_thread_t
run_mutex_t
run_cond_t
run_thread_fn
run_timer_fn
run_visit_fn
run_hash_fn
run_eq_fn
run_task_fn
run_xev_ready_cb
run_g_status_t
run_p_status_t
run_poll_event_t
run_any_tag_t
run_ref_ownership_t
run_exec_handle_t
run_pipe_t read_fd write_fd
"""
CONSTANTS = """
RUN_GEN_FREED RUN_REF_BORROWED RUN_REF_ROOT_ALIAS RUN_REF_OWNED
RUN_ANY_NULL RUN_ANY_INT RUN_ANY_FLOAT RUN_ANY_STRING RUN_ANY_BOOL RUN_ANY_UINT RUN_ANY_INTERFACE
RUN_NATIVE_WORD RUN_NATIVE_STRING RUN_NATIVE_SLICE RUN_NATIVE_OBJECT RUN_NATIVE_REF RUN_NATIVE_CHANNEL
RUN_NATIVE_SLICE_WORD RUN_NATIVE_SLICE_STRING RUN_NATIVE_SLICE_BYTE RUN_NATIVE_SLICE_OBJECT
RUN_NATIVE_SLICE_REF RUN_NATIVE_SLICE_SLICE RUN_NATIVE_SLICE_CHANNEL
G_IDLE G_RUNNABLE G_RUNNING G_WAITING G_DEAD G_PARKED G_YIELDING G_PREEMPTED
P_IDLE P_RUNNING P_SYSCALL RUN_MAX_P_COUNT RUN_LOCAL_QUEUE_SIZE RUN_POLL_READ RUN_POLL_WRITE
RUN_MAP_KEY_BYTES RUN_MAP_KEY_STRING RUN_MAP_KEY_ANY RUN_NUMA_MAX_NODES RUN_NUMA_MAX_CPUS
RUN_NUMA_POLICY_LOCAL RUN_NUMA_POLICY_BIND RUN_NUMA_POLICY_INTERLEAVE RUN_NUMA_POLICY_PREFERRED
RUN_VMEM_NONE RUN_VMEM_READ RUN_VMEM_READWRITE
RUN_SIG_INTERRUPT RUN_SIG_TERMINATE RUN_SIG_HANGUP RUN_SIG_USR1 RUN_SIG_USR2 RUN_SIG_PIPE
RUN_SIG_ALARM RUN_SIG_CHILD RUN_SIG_CONT RUN_SIG_STOP RUN_SIG_QUIT RUN_SIG_COUNT
run_is_x86_64() run_is_aarch64() run_is_riscv64() run_is_wasm32()
"""


def platform_members(target):
    if target == "native":
        target = f"{platform.machine().lower()}-{sys.platform}"
    windows = "windows" in target or "win32" in target
    if windows:
        yield "run_thread_start_t fn arg"
        yield "run_platform_timer_t handle fn arg"
    else:
        yield "run_platform_timer_t unused"
    if "wasi" in target:
        yield "run_context_t unused"
    elif target.startswith(("aarch64-", "arm64-")):
        yield "run_context_t sp lr x19 x20 x21 x22 x23 x24 x25 x26 x27 x28 fp reserved d8 d9 d10 d11 d12 d13 d14 d15"
    elif target.startswith("arm"):
        yield "run_context_t sp lr r4_r11 d8_d15 fpscr"
    elif target.startswith(("x86-", "i386-", "i686-")):
        yield "run_context_t esp eip ebx ebp esi edi mxcsr x87_control"
    elif windows:
        yield "run_context_t rsp rip rbx rbp rdi rsi r12 r13 r14 r15 xmm6 xmm7 xmm8 xmm9 xmm10 xmm11 xmm12 xmm13 xmm14 xmm15"
    else:
        yield "run_context_t rsp rip rbx rbp r12 r13 r14 r15"


def measurements(target):
    for line in [*MEMBERS.strip().splitlines(), *platform_members(target)]:
        name, *members = line.split()
        if name == "run_any_payload_t":  # anonymous in the C implementation
            name = "__typeof__(((run_any_t *)0)->val)"
        yield f"sizeof({name})"
        yield f"__alignof__({name})"
        for field in members:
            yield f"offsetof({name}, {field})"
            yield f"sizeof((({name} *)0)->{field})"
            yield f"__alignof__((({name} *)0)->{field})"
    for vector in ("v2bool v4bool v8bool v16bool v32bool v4f32 v2f64 v4i32 v8i16 v16i8 "
                   "v8f32 v4f64 v8i32 v16i16 v32i8").split():
        yield f"sizeof(run_simd_{vector}_t)"
        yield f"__alignof__(run_simd_{vector}_t)"
    yield from CONSTANTS.split()


def signatures(command, ref, source, work):
    # Ask Zig for the matching Clang frontend, sysroot and target features.
    # Invoke the frontend directly as an AST dump produces no object file.
    driver = subprocess.run([*command, "-I", ref, "-###", "-c", source, "-o", work / "probe.o"],
                            text=True, capture_output=True, check=True)
    line = next(s for s in driver.stderr.splitlines() if '"-cc1"' in s)
    args = shlex.split(line)
    args[args.index("-emit-obj")] = "-ast-dump"
    ast = subprocess.check_output([*args, "-ast-dump-filter", "run_"], text=True)
    for name, signature in re.findall(r"^FunctionDecl .*?\b(run_\w+) '([^']+)'", ast, re.M):
        # Private Win32 implementation callbacks, never declared to SDK clients.
        if name in ("run_timer_trampoline", "run_thread_trampoline"):
            continue
        yield (f'_Static_assert(__builtin_types_compatible_p(__typeof__({name}), '
               f'{signature}), "{name}");')


def verify(zig, target, ref, current, work):
    command = [zig, "cc", "-target", target, "-std=gnu11", "-D_GNU_SOURCE",
               "-Wall", "-Werror", "-Wno-unused-command-line-argument"]
    source = work / "probe.c"
    headers = HEADERS
    probes = list(measurements(target))
    if (ref / "run_core.h").is_file():
        headers += '#include "run_core.h"\n'
        probes += ["RUN_SLICE_OVERFLOW", "RUN_SLICE_READ_ONLY", "RUN_SLICE_BORROWED"]
    source.write_text(headers)
    assertions = sorted(set(signatures(command, ref, source, work)))
    if not assertions:
        raise SystemExit(f"{target} missing SDK function declarations")
    # Compile the old SDK into integer constants so foreign targets can be
    # compared on the build machine, including padding and atomic alignment.
    source.write_text(headers + "const uint64_t abi[] = {\n" + ",\n".join(probes) + "\n};\n")
    ir = work / "abi.ll"
    subprocess.run([*command, "-I", ref, "-S", "-emit-llvm", "-g0", source, "-o", ir], check=True)
    row = next(line for line in ir.read_text().splitlines() if line.startswith("@abi ="))
    values = re.findall(r"i64 (-?\d+)", row)
    if len(values) != len(probes):
        raise SystemExit(f"{target} expected {len(probes)} ABI constants, found {len(values)}")
    checks = [f'_Static_assert((uint64_t)({expr}) == UINT64_C({int(value) % 2**64}), "{expr}");'
              for expr, value in zip(probes, values)]
    source.write_text(headers + "\n".join([*checks, *assertions]) + "\n")
    subprocess.run([*command, "-I", current, "-c", source, "-o", work / "abi.o"], check=True)
    print(f"{target} passed {len(checks)} layout and value checks, {len(assertions)} signatures", flush=True)


def exports(prefix):
    libraries = [prefix / "lib" / f"librun{name}.a" for name in ("rt", "xev")]
    flags = ["-gjU"] if sys.platform == "darwin" else ["-g", "--defined-only", "-j"]
    output = subprocess.check_output(["nm", *flags, *libraries], text=True)
    return set(re.findall(r"^_?(run_\w+)$", output, re.M))


def old_clients(zig, reference, prefix, work):
    old = exports(reference / "zig-out")
    missing = old - exports(prefix)
    if not old or missing:
        raise SystemExit(f"invalid baseline or missing exports {sorted(missing)}")
    print(f"preserved {len(old)} historical exports", flush=True)
    ref = reference / "src/runtime"
    sources = sorted((ref / "tests").glob("test_*.c"))
    app = work / "old-tests"
    flags = ["-rdynamic", "-lunwind"] if sys.platform == "linux" else []
    subprocess.run([zig, "cc", "-O2", "-g", "-D_GNU_SOURCE", "-I", ref, *sources,
                    prefix / "lib/librunrt.a", prefix / "lib/librunxev.a", "-lpthread", *flags,
                    "-o", app], check=True)
    if sys.platform == "darwin":
        subprocess.run(["dsymutil", app], check=True)
    subprocess.run([app], check=True, timeout=180)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--prefix", type=Path, help="also link old clients to this installed runtime")
    parser.add_argument("--target", action="append", help="repeat to select a subset of the nine targets")
    parser.add_argument("--zig", default="zig")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        for target in args.target or TARGETS:
            verify(args.zig, target, args.reference / "src/runtime", RUNTIME, Path(directory))
        if args.prefix:
            old_clients(args.zig, args.reference, args.prefix, Path(directory))


if __name__ == "__main__":
    main()
