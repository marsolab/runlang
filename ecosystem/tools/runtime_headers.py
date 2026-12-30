"""Package the compiler's public prototypes under the existing C SDK names.

The compiler owns constants, layouts, signatures and their documentation.
Headers with target-specific definitions or macros include a generated fragment.
The rest are emitted in full with their direct SDK dependencies.
"""
import re
import subprocess

from specialize_simd import specialize


# Longest match after run_. The SDK predates the split into Run packages.
GROUPS = {
    "alloc": "alloc_ gen_ visit_run_gen_ref_t",
    "any": "any_ interface_",
    "atomic": "atomic_ native_atomic_",
    "chan": "chan_",
    "core": "rtcore__",
    "cpu_count": "",
    "debug_api": "debug_",
    "error": "",
    "exec": "exec_",
    "fmt": "fmt_ native_write_",
    "host_exec": "sort_entries host_prepare host_finish host_spawn host_wait host_pipe host_read host_close "
                 "host_executable host_find_executable host_process_close",
    "host_os": "host_dir_ host_stat host_entropy host_temp host_publish",
    "host_sched": "host_bind host_yield host_start_worker host_timer_ host_signal_ host_release_stack host_mask host_interrupt "
                  "handle_stack_fault m_thread_entry preempt_tick preemption_worker signal_dispatch "
                  "host_join_boot boot_thread",
    "host_trace": "trace_",
    "map": "map_ hash_ eq_",
    "memory": "mem native_mem",
    "native_channels": "native_chan_ native_task_ native_spawn",
    "native_globals": "native_globals_",
    "native_maps": "native_map_",
    "native_os": "native_os_ native_exec_ native_sys_",
    "native_simd": "native_simd_",
    "native_slice": "native_slice_",
    "native_string": "native_str_",
    "native_value": "native_cell_ native_dispatch_ native_dynamic_ native_float_ native_int_ "
                    "native_numa_ native_object_ native_ref_ native_require_ native_value_",
    "numa": "numa_",
    "os": "os_",
    "owner": "owner_ string_adopt",
    "platform": "pipe_open pipe_close",
    "platform_windows": "setenv thread_create timer_start timer_stop",
    "poller": "poll_ poller_",
    "runtime": "int_ uint_ require_present",
    "runtime_api": "runtime_ native_runtime_ native_div native_rem native_udiv native_urem",
    "scalar": "rtpolicy__",
    "scheduler": "compute current_ debug_dump_goroutines entersyscall exitsyscall g_ global_queue_ "
                 "local_queue_ loop_poll morestack numa_pin preemption_check preemption_start preemption_stop "
                 "runtime_metrics schedule stack_growth_init signal_preemption_ spawn stack_check stack_max_size wake_m yield",
    "signal": "signal_notify signal_ignore signal_reset signal_stop",
    "simd": "simd_width check_divisor",
    "slice": "slice_ visit_run_slice_t",
    "stacktrace": "stacktrace_",
    "string": "string_ owner_string_copy",
    "vmem": "vmem_",
    "xev": "xev_",
}
# The rest belong to private or target-dependent headers, assembly, or
# clients that supply their own declarations (notably shared entry points).
INTERNAL = set("""
    debug_run_dump_goroutines fmt_vformat fmt_vprint fmt_vstring
    stack_overflow stack_exception numa_parse_cpus timer_trampoline thread_trampoline start
    start_program trace_file_line wasi_safepoint runtime_policy_decode_utf8
""".split())

# Records can precede the functions that use them in a different unit.
# Keep the SDK name-to-header mapping explicit, with no field definitions.
TYPES = {
    "alloc": "ref_ownership_t gen_ref_t move_target_t visit_fn gen_checks_enabled RUN_GEN_FREED",
    "any": "any_tag_t dynamic_type_t interface_table_t interface_t any_payload_t any_t",
    "chan": "chan_t",
    "core": "RUN_SLICE_OVERFLOW",
    "debug_api": "stack_frame_t",
    "error": "error_t RUN_OK RUN_ERR",
    "exec": "exec_handle_t exec_cmd_t exec_state_t exec_process_state_t err_int64_t",
    "host_exec": "host_launch_t entry_compare_t",
    "host_os": "host_info_t host_dir_t file_mode_t",
    "host_trace": "symbol_t",
    "map": "map_t hash_fn eq_fn map_iter_t",
    "native_slice": "RUN_NATIVE_SLICE_WORD",
    "native_value": "RUN_NATIVE_WORD native_cell_t",
    "numa": "numa_node_t numa_topology_t allocator_t",
    "os": "err_void err_run_slice_t err_run_string_t",
    "owner": "owner_root_t slice_clone_fn owner_map_t",
    "platform": "pipe_t",
    "platform_windows": "thread_start_t platform_timer_t",
    "poller": "poll_event_t poll_desc_t",
    "runtime_api": "caller_info_t mem_stats_t is_x86_64 is_aarch64 is_riscv64 is_wasm32",
    "scheduler": "g_status_t p_status_t task_fn g_t g_queue_t local_queue_t m_t p_t metrics_t "
                 "RUN_LOCAL_QUEUE_SIZE RUN_MAX_P_COUNT",
    "slice": "slice_t",
    "stacktrace": "stack_entry_t",
    "string": "string_t",
    "xev": "xev_ready_cb",
}

LAYOUT_GROUPS = {"RUN_NUMA_": "numa", "RUN_MAP_KEY_": "map", "RUN_SIG_": "signal",
                 "RUN_VMEM_": "vmem", "simd_v": "simd"}

# These headers need incomplete types before the full definitions are visible.
FORWARD = {"any": ("owner_root_t",), "scheduler": ("g_t", "m_t", "p_t")}

STANDALONE = {
    "alloc": ('<stdatomic.h>', '<stdbool.h>', '<stddef.h>', '<stdint.h>'),
    "any": ('"run_alloc.h"', '"run_string.h"', '<stdbool.h>', '<stdint.h>', '<stdio.h>', '<stdlib.h>'),
    "atomic": ('"run_alloc.h"', '<stdbool.h>', '<stdint.h>'),
    "chan": ('<stdbool.h>', '<stddef.h>'),
    "core": ('<stdint.h>',),
    "cpu_count": (),
    "error": ('<stdbool.h>', '<stddef.h>'),
    "exec": ('"run_error.h"', '"run_os.h"', '"run_slice.h"', '"run_string.h"', '<stdbool.h>', '<stddef.h>',
             '<stdint.h>'),
    "fmt": ('"run_any.h"', '"run_string.h"', '<stdbool.h>', '<stddef.h>', '<stdint.h>'),
    "map": ('"run_alloc.h"', '<stdbool.h>', '<stddef.h>', '<stdint.h>'),
    "memory": ('<stddef.h>', '<stdint.h>', '<string.h>'),
    "native_channels": ('<stdint.h>',),
    "native_globals": ('<stdint.h>',),
    "native_maps": ('<stdint.h>',),
    "native_os": ('<stdint.h>',),
    "native_simd": ('<stdint.h>',),
    "native_slice": ('"run_slice.h"', '<stdint.h>'),
    "native_string": ('<stddef.h>', '<stdint.h>'),
    "native_value": ('"run_alloc.h"', '<stdint.h>'),
    "numa": ('<stdbool.h>', '<stddef.h>', '<stdint.h>'),
    "scalar": ('<stdint.h>',),
    "debug_api": ('"run_any.h"', '"run_slice.h"', '"run_string.h"', '<stdbool.h>', '<stdint.h>'),
    "host_exec": (),
    "host_os": (),
    "host_sched": ('"run_scheduler.h"',),
    "host_trace": ('"run_runtime.h"', '"run_stacktrace.h"', '<stdbool.h>'),
    "os": ('"run_slice.h"', '"run_string.h"'),
    "owner": ('"run_runtime.h"', '<limits.h>', '<stdlib.h>', '<string.h>'),
    "platform": (),
    "poller": ('"run_scheduler.h"', '<stdbool.h>', '<stdint.h>'),
    "runtime": tuple(f'"run_{name}.h"' for name in (
        "alloc any atomic chan debug_api error exec fmt map memory numa os runtime_api scheduler "
        "signal simd slice string vmem").split()) + ('<stdbool.h>', '<stddef.h>', '<stdint.h>', '<stdio.h>', '<stdlib.h>'),
    "runtime_api": ('"run_any.h"', '"run_chan.h"', '"run_slice.h"', '"run_string.h"', '<stdbool.h>', '<stdint.h>'),
    "scheduler": ('"run_platform.h"', '<stdatomic.h>', '<stdbool.h>', '<stddef.h>', '<stdint.h>'),
    "signal": ('"run_chan.h"', '<stddef.h>', '<stdint.h>'),
    "simd": ('"run_alloc.h"', '"run_memory.h"', '<math.h>', '<stdbool.h>', '<stdint.h>', '<stdio.h>', '<stdlib.h>'),
    "slice": ('"run_alloc.h"', '<stdbool.h>', '<stddef.h>', '<stdint.h>'),
    "stacktrace": ('<stddef.h>', '<stdint.h>'),
    "string": ('"run_slice.h"', '<stdbool.h>', '<stddef.h>', '<stdint.h>'),
    "vmem": ('<stddef.h>', '<stdint.h>'),
    "xev": ('<stdbool.h>', '<stdint.h>'),
}


def declarations(build, source, output, mode):
    subprocess.run([*build, "-c", mode, "--emit-c-prototypes", output, source], check=True)
    docs = []
    lines = iter(output.read_text().splitlines())
    for line in lines:
        if line.lstrip().startswith("///"):
            docs.append(line.lstrip())
            continue
        if line.startswith("//") or not line:
            continue
        layout = line.startswith(("typedef ", "enum ", "#define ", "extern "))
        if line.startswith("#if "):
            parts = [line, *(next(lines, "") for _ in range(4))]
            match = re.fullmatch(r"#define run_(\w+)\(\) true", parts[1])
            if not match or parts[2:] != ["#else", f"#define run_{match[1]}() false", "#endif"]:
                raise ValueError(f"{source}: malformed feature {parts!r}")
            line = "\n".join(parts)
            layout = True
        elif layout and line.endswith("{"):
            parts = [line]
            for member in lines:
                parts.append(member)
                if member.startswith("}"):
                    break
            if line == "enum {" and parts[-1] == "};":
                match = re.search(r"^    (RUN_\w+) = ", "\n".join(parts), re.M)
            else:
                match = re.fullmatch(r"} run_(\w+);", parts[-1])
            line = "\n".join(parts)
        elif line.startswith("#define "):
            match = re.fullmatch(r"#define (RUN_\w+)(?:\(\w+\))? .+", line)
        elif line.startswith("extern ") or re.fullmatch(r"typedef [\w ]+ run_\w+;", line):
            match = re.fullmatch(r"[\w ()*]+ run_(\w+);", line)
        elif layout:
            match = re.fullmatch(r"typedef [\w *]+? \(\*run_(\w+)\)\(.*\);", line)
        else:
            match = re.fullmatch(r"[\w *]+? run_(\w+)\(.*\);", line)
        if not match:
            raise ValueError(f"{source}: malformed public declaration {line!r}")
        yield match[1], layout, "\n".join([*docs, line])
        docs = []


def generate(build, runtime, work, output_dir):
    groups = {key: [] for key in GROUPS}
    layouts = {key: [] for key in GROUPS}
    types = {name: key for key, names in TYPES.items() for name in names.split()}
    paths = sorted(((prefix, key) for key, prefixes in GROUPS.items() for prefix in prefixes.split()),
                   key=lambda item: -len(item[0]))
    seen = {}
    forward = {}
    for unit in ("core", "scalar", "system", "events", "current", "policy", "posix", "simd", "trace", "wasi",
                 "unix", "windows", "winthreads", "spawn", "winexec"):
        source = runtime / (unit if unit in ("core", "system") else unit + ".run")
        if unit == "simd":
            source = work / "simd.run"
            specialize(runtime / "simd", source)
        mode = "--freestanding" if unit in ("core", "scalar") else "--unsafe-c-abi"
        for name, layout, declaration in declarations(build, source, work / (unit + ".proto"), mode):
            # Alternative implementations share the exact same host API.
            # Parameter names and their doc comments may differ by platform.
            signature = re.sub(r"\bp_\w+\b", "", declaration.splitlines()[-1])
            if name in seen:
                previous, original = seen[name]
                if not layout and (previous, unit) in {("wasi", "unix"), ("wasi", "winthreads"),
                                                      ("posix", "windows"), ("spawn", "winexec")}:
                    if original != signature:
                        raise ValueError(f"conflicting signatures for run_{name} in {previous} and {unit}")
                    continue
                raise ValueError(f"duplicate public symbol run_{name} in {previous} and {unit}")
            seen[name] = unit, signature
            if layout:
                key = types.pop(name, None) or next(
                    (key for prefix, key in LAYOUT_GROUPS.items() if name.startswith(prefix)), None)
                if not key:
                    raise ValueError(f"missing SDK header for declaration {name}")
                layouts[key].append(declaration)
                tagged = re.search(r"^typedef struct (\w+) \{", declaration, re.M)
                if tagged:
                    forward[name] = f"typedef struct {tagged[1]} run_{name};"
                continue
            if name in INTERNAL:
                continue
            key = next((key for prefix, key in paths if name.startswith(prefix)), None)
            if not key:
                raise ValueError(f"missing SDK header for run_{name}")
            groups[key].append(declaration)

    if types:
        raise ValueError(f"missing SDK declarations for {sorted(types)}")
    results = {}
    for key, functions in groups.items():
        declarations_for_key = [*layouts[key], *functions]
        prelude = runtime / "headers" / f"{key}.run"
        if not declarations_for_key and not prelude.is_file():
            raise ValueError(f"empty SDK header for {key}")
        stem = "run_" + key + ("" if key in STANDALONE else "_decls")
        guard = stem.upper() + "_H"
        output = work / (stem + ".h")
        lines = ["// Generated by Run --emit-c-prototypes and ecosystem/tools/runtime_headers.py.",
                 f"#ifndef {guard}", f"#define {guard}", ""]
        if STANDALONE.get(key):
            lines.extend(f"#include {dep}" for dep in STANDALONE[key])
            lines.append("")
        if prelude.is_file():
            body = work / f"{key}.inline"
            subprocess.run([*build, "-c", "--unsafe-c-abi", "--emit-c-only", body, prelude], check=True)
            lines.extend([body.read_text().rstrip(), ""])
        if key == "xev":
            lines.extend(["#ifdef __cplusplus", 'extern "C" {', "#endif", ""])
        if key in FORWARD:
            lines.extend(forward[name] for name in FORWARD[key])
            lines.append("")
        for declaration in declarations_for_key:
            if lines[-1] and (declaration.startswith(("///", "typedef ")) or lines[-1].startswith("typedef ")):
                lines.append("")
            lines.append(declaration)
        if key == "xev":
            lines.extend(["", "#ifdef __cplusplus", "}", "#endif"])
        if key == "simd":
            lines.extend(["", "#ifdef RUN_BUILD_RUNTIME", "#include <run_simd_live.h>", "#else",
                          '#include "run_simd_snapshot.h"', "#endif"])
        output.write_text("\n".join([*lines, "", "#endif", ""]))
        results[output_dir / output.name] = output
    return results
