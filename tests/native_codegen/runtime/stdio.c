#include <stdio.h>

int main(void) {
    if (fprintf(stderr, "stdio %s %d\n", "error", 42) != 15) return 1;
    if (printf("%s %d %d %d %d %d %d %d %d %.1f\n", "args", 1, 2, 3, 4, 5, 6, 7, 8, 9.5) != 25)
        return 2;
    return 0;
}
