
#include <stddef.h>
#include <stdint.h>

void memory_pass(void *ptr, size_t count)
{
    volatile uint64_t *p = ptr;

    for (size_t i = 0; i < count; i++) {
        p[i] += 1;
    }
}
