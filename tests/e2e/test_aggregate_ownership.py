"""Build the Run fixture and measure allocator deltas after its main returns."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
PREFIX = Path(os.environ.get("RUN_RUNTIME_PREFIX", ROOT / "zig-out"))
COMPILER = Path(os.environ.get("RUN_COMPILER", PREFIX / "bin/run"))


class AggregateOwnership(unittest.TestCase):
    def test_balance(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            program = work / "fixture"
            generated = work / "fixture.c"
            fixture = ROOT / "tests/e2e/cases/aggregate_ownership.run"
            subprocess.run([COMPILER, "build", "--emit-c", generated,
                            "-o", program, fixture], check=True)
            probe = work / "probe.c"
            probe.write_text('''#include "run_alloc.h"
#include <inttypes.h>
#include <stdio.h>

void run_main__main(void);

int main(void) {
    for (int i = 0; i < 3; i++) {
        int64_t count = run_alloc_get_count();
        int64_t frees = run_alloc_get_free_count();
        int64_t bytes = run_alloc_get_bytes_allocated();
        int64_t released = run_alloc_get_bytes_freed();
        run_main__main();
        count = run_alloc_get_count() - count;
        frees = run_alloc_get_free_count() - frees;
        bytes = run_alloc_get_bytes_allocated() - bytes;
        released = run_alloc_get_bytes_freed() - released;
        fprintf(stderr, "%" PRId64 " allocations, %" PRId64 " frees, "
                "%" PRId64 " bytes allocated, %" PRId64 " freed\\n",
                count, frees, bytes, released);
        if (!count || count != frees || bytes != released)
            return 1;
    }
    return 0;
}
''')
            libs = [PREFIX / "lib/librunrt.a"]
            bridge = PREFIX / "lib/librunxev.a"
            if bridge.exists():
                libs.append(bridge)
            objects = []
            for source in (probe, generated):
                obj = source.with_suffix(".o")
                subprocess.run(["zig", "cc", "-I", PREFIX / "include/run", "-c", source,
                                "-o", obj], check=True)
                objects.append(obj)
            subprocess.run(["zig", "cc", *objects, *libs, "-lpthread", "-o", program], check=True)
            subprocess.run([program], check=True)


if __name__ == "__main__":
    unittest.main()
