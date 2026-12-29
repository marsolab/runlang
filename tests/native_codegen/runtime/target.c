#include "run_os.h"

#include <stdio.h>
#include <string.h>

int main(void) {
    run_string_t target = run_os_host_target();
    if (target.len < 12 || memcmp(target.ptr + target.len - 12, "-windows-gnu", 12)) return 1;
    puts("host ok");
    return 0;
}
