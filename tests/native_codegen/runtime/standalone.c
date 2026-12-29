#include "run_xev.h"
#include <stdlib.h>

int main(void) {
    if (run_xev_init(NULL) != 0 || run_xev_has_waiters()) abort();
    run_xev_close();
    return 0;
}
