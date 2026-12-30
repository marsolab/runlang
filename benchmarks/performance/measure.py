"""Per-process timing and peak RSS shared by the performance workloads."""
import hashlib
import os
import platform
import statistics
import subprocess
import tempfile
import time


def metadata(compiler, flags):
    cpu = platform.processor()
    if platform.system() == "Darwin":
        cpu = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
    return dict(compiler=hashlib.sha256(compiler.read_bytes()).hexdigest(),
                flags=flags, platform=platform.platform(), cpu=cpu, samples={})


def summary(values):
    mid = statistics.median(values)
    return dict(median=mid, mad=statistics.median(abs(v - mid) for v in values))


def measure(cmd, cwd, env):
    if not hasattr(os, "wait4"):
        start = time.perf_counter_ns()
        p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True)
        return p, (time.perf_counter_ns() - start) / 1e6, None
    # getrusage(RUSAGE_CHILDREN) returns a running high water mark. Reap
    # each process separately and use files so a full output pipe cannot stall it.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        start = time.perf_counter_ns()
        with subprocess.Popen(cmd, cwd=cwd, env=env, stdout=out, stderr=err) as child:
            _, status, stat = os.wait4(child.pid, 0)
            child.returncode = os.waitstatus_to_exitcode(status)
            ms = (time.perf_counter_ns() - start) / 1e6
        out.seek(0)
        err.seek(0)
        p = subprocess.CompletedProcess(cmd, child.returncode, out.read(), err.read())
    rss = stat.ru_maxrss * (1 if platform.system() == "Darwin" else 1024)
    return p, ms, rss
