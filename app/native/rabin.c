/* Native twin of app/services/rabin.py::find_boundary_py (same polynomial, tables and cut rule).
 * tests/test_rabin.py asserts that both implementations return identical boundaries. */
#include <stddef.h>
#include <stdint.h>

#define WINDOW 48
#define SHIFT 45
#define LOW ((1ULL << SHIFT) - 1)

size_t cv_find_boundary(const uint8_t *d, size_t n, size_t min_size, size_t max_size, int bits,
                        const uint64_t *out, const uint64_t *mod) {
    if (n <= min_size) return n;
    const uint64_t mask = (1ULL << bits) - 1;
    const size_t limit = n < max_size ? n : max_size;
    uint64_t fp = 0;
    for (size_t i = min_size - WINDOW; i < min_size; i++)
        fp = (((fp & LOW) << 8) | d[i]) ^ mod[fp >> SHIFT];
    if (!(fp & mask)) return min_size;
    for (size_t pos = min_size; pos < limit; pos++) {
        const uint64_t t = fp ^ out[d[pos - WINDOW]];
        fp = (((t & LOW) << 8) | d[pos]) ^ mod[t >> SHIFT];
        if (!(fp & mask)) return pos + 1;
    }
    return limit;
}
