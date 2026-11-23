/* Tiny program used to build the native symbolication fixtures (see generate.sh). */
#include <stddef.h>

int compute_checksum(const int *values, int count) {
    int total = 0;
    for (int i = 0; i < count; i++) {
        total += values[i] * (i + 1);
    }
    return total;
}

void trigger_crash(int *pointer) {
    *pointer = compute_checksum(pointer, 4);
}

int main(void) {
    trigger_crash(NULL);
    return 0;
}
