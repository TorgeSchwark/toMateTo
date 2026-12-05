// Correctness self-test: compares the AVX2/AVX512 kernels in simd.hpp
// (linked from simd_fast.cpp, compiled with vector-extension flags) against
// the scalar reference (linked from simd_scalar.cpp, compiled without them)
// on randomized inputs.
//
// Deliberately uses only <cstdio>/<cstdint>/<cstddef> (no <vector>/<random>/
// <algorithm>) plus a tiny hand-rolled LCG, to stay independent of the
// C++ standard library implementation.
#include <cstdio>
#include <cstdint>
#include <cstddef>
#include "simd_wrappers.hpp"

namespace {

uint32_t g_rng_state = 0xC0FFEEu;
uint32_t next_rand() {
    g_rng_state = g_rng_state * 1664525u + 1013904223u;
    return g_rng_state;
}
int randint(int lo, int hi) { // inclusive
    uint32_t span = uint32_t(hi - lo + 1);
    return lo + int(next_rand() % span);
}

constexpr std::size_t MAXN = 512;
int g_failures = 0;

void check(const char* name, bool ok) {
    if (!ok) { std::printf("FAIL: %s\n", name); ++g_failures; }
}

} // namespace

int main() {
    // dot_i8
    for (int trial = 0; trial < 200; ++trial) {
        std::size_t n = 32 + (trial % 5) * 32 + (trial % 7);
        uint8_t in[MAXN]; int8_t w[MAXN];
        for (std::size_t i = 0; i < n; ++i) { in[i] = uint8_t(randint(0, 127)); w[i] = int8_t(randint(-128, 127)); }
        int32_t a = dot_i8_FAST(in, w, n);
        int32_t b = dot_i8_SCALAR(in, w, n);
        check("dot_i8", a == b);
    }

    // add_row_i8_to_i16 / sub_row_i8_from_i16
    for (int trial = 0; trial < 200; ++trial) {
        std::size_t n = 16 + (trial % 5) * 16 + (trial % 3);
        int16_t acc1[MAXN], acc2[MAXN]; int8_t row[MAXN];
        for (std::size_t i = 0; i < n; ++i) {
            acc1[i] = int16_t(randint(-20000, 20000));
            acc2[i] = acc1[i];
            row[i] = int8_t(randint(-128, 127));
        }
        add_row_i8_to_i16_FAST(acc1, row, n);
        add_row_i8_to_i16_SCALAR(acc2, row, n);
        bool ok = true;
        for (std::size_t i = 0; i < n; ++i) if (acc1[i] != acc2[i]) ok = false;
        check("add_row_i8_to_i16", ok);

        sub_row_i8_from_i16_FAST(acc1, row, n);
        sub_row_i8_from_i16_SCALAR(acc2, row, n);
        ok = true;
        for (std::size_t i = 0; i < n; ++i) if (acc1[i] != acc2[i]) ok = false;
        check("sub_row_i8_from_i16", ok);
    }

    // the int16 kernels of the feature transformer. Values over the whole
    // int16 range: the additions have to wrap exactly like the scalar code.
    for (int trial = 0; trial < 600; ++trial) {
        const std::size_t n = 16 * (1 + trial % 8) + std::size_t(trial % 11);
        static int16_t src[MAXN], rows[4][MAXN], fast[MAXN], slow[MAXN];
        for (std::size_t i = 0; i < n; ++i) {
            src[i] = int16_t(randint(-32768, 32767));
            for (auto& row : rows) row[i] = int16_t(randint(-32768, 32767));
        }
        for (std::size_t i = 0; i < n; ++i) fast[i] = slow[i] = src[i];
        add_row_i16_to_i16_FAST(fast, rows[0], n);
        add_row_i16_to_i16_SCALAR(slow, rows[0], n);
        bool ok = true;
        for (std::size_t i = 0; i < n; ++i) ok = ok && fast[i] == slow[i] && slow[i] == int16_t(src[i] + rows[0][i]);
        check("add_row_i16_to_i16", ok);
        sub_row_i16_from_i16_FAST(fast, rows[1], n);
        sub_row_i16_from_i16_SCALAR(slow, rows[1], n);
        ok = true;
        for (std::size_t i = 0; i < n; ++i) ok = ok && fast[i] == slow[i];
        check("sub_row_i16_from_i16", ok);

        const int16_t* adds[1] = {rows[0]};
        const int16_t* subs[2] = {rows[2], rows[3]};
        const int variant = trial % 3;
        for (std::size_t i = 0; i < n; ++i) fast[i] = slow[i] = int16_t(~src[i]);
        combine_rows_i16_FAST(variant, fast, src, adds, subs, n);
        combine_rows_i16_SCALAR(variant, slow, src, adds, subs, n);
        ok = true;
        for (std::size_t i = 0; i < n; ++i) ok = ok && fast[i] == slow[i];
        check("combine_rows_i16", ok);
        // in place (dst == src), as the engine does it
        for (std::size_t i = 0; i < n; ++i) fast[i] = slow[i] = src[i];
        combine_rows_i16_FAST(variant, fast, fast, adds, subs, n);
        combine_rows_i16_SCALAR(variant, slow, slow, adds, subs, n);
        ok = true;
        for (std::size_t i = 0; i < n; ++i) ok = ok && fast[i] == slow[i];
        check("combine_rows_i16 in place", ok);
    }

    // crelu_i16_to_u8 over the whole int16 range and every shift
    for (int trial = 0; trial < 600; ++trial) {
        std::size_t n = 32 + (trial % 4) * 32 + (trial % 17);
        int shift = trial % 16;
        int16_t in[MAXN]; uint8_t a[MAXN], b[MAXN];
        for (std::size_t i = 0; i < n; ++i) in[i] = int16_t(randint(-32768, 32767));
        crelu_i16_to_u8_FAST(in, a, n, shift);
        crelu_i16_to_u8_SCALAR(in, b, n, shift);
        bool ok = true;
        for (std::size_t i = 0; i < n; ++i) if (a[i] != b[i]) ok = false;
        check("crelu_i16_to_u8 full range", ok);
    }

    // crelu_i16_to_u8
    for (int trial = 0; trial < 200; ++trial) {
        std::size_t n = 32 + (trial % 4) * 32 + (trial % 5);
        int shift = trial % 7;
        int16_t in[MAXN]; uint8_t a[MAXN], b[MAXN];
        for (std::size_t i = 0; i < n; ++i) in[i] = int16_t(randint(-20000, 20000));
        crelu_i16_to_u8_FAST(in, a, n, shift);
        crelu_i16_to_u8_SCALAR(in, b, n, shift);
        bool ok = true;
        for (std::size_t i = 0; i < n; ++i) if (a[i] != b[i]) ok = false;
        check("crelu_i16_to_u8", ok);
    }

    // crelu_i32_to_u8
    for (int trial = 0; trial < 200; ++trial) {
        std::size_t n = 32 + (trial % 4) * 32 + (trial % 5);
        int shift = trial % 9;
        int32_t in[MAXN]; uint8_t a[MAXN], b[MAXN];
        for (std::size_t i = 0; i < n; ++i) in[i] = randint(-2000000, 2000000);
        crelu_i32_to_u8_FAST(in, a, n, shift);
        crelu_i32_to_u8_SCALAR(in, b, n, shift);
        bool ok = true;
        for (std::size_t i = 0; i < n; ++i) if (a[i] != b[i]) ok = false;
        if (!ok) {
            std::printf("  n=%zu shift=%d\n", n, shift);
            for (std::size_t i = 0; i < n; ++i)
                if (a[i] != b[i]) std::printf("   i=%zu fast=%d slow=%d in=%d\n", i, a[i], b[i], in[i]);
        }
        check("crelu_i32_to_u8", ok);
    }

    // the four-neurons-at-once kernels and the int16 dot product. Every third
    // trial uses the extreme values, where a saturating step would show.
    for (int trial = 0; trial < 600; ++trial) {
        const bool extreme = trial % 3 == 0;
        const std::size_t n = 32 * (1 + trial % 4);
        static uint8_t in[1024];
        static int8_t w8[4 * 1024];
        static int16_t w16[4 * 1024];
        int32_t bias[4], fast[4], slow[4];
        for (std::size_t i = 0; i < n; ++i) in[i] = uint8_t(extreme ? 127 : randint(0, 127));
        for (std::size_t i = 0; i < 4 * n; ++i) {
            w8[i] = int8_t(extreme ? (randint(0, 1) ? 127 : -128) : randint(-128, 127));
            w16[i] = int16_t(extreme ? (randint(0, 1) ? 32767 : -32768) : randint(-32768, 32767));
        }
        for (int k = 0; k < 4; ++k) bias[k] = randint(-1000000, 1000000);

        affine4_i8_FAST(in, w8, bias, fast, n);
        affine4_i8_SCALAR(in, w8, bias, slow, n);
        for (int k = 0; k < 4; ++k) {
            check("affine4_i8", fast[k] == slow[k]);
            check("affine4_i8 against single dot", fast[k] == bias[k] + dot_i8_SCALAR(in, w8 + k * n, n));
        }
        affine4_u8_i16_FAST(in, w16, bias, fast, n);
        affine4_u8_i16_SCALAR(in, w16, bias, slow, n);
        for (int k = 0; k < 4; ++k) {
            check("affine4_u8_i16", fast[k] == slow[k]);
            check("affine4_u8_i16 against single dot", fast[k] == bias[k] + dot_u8_i16_SCALAR(in, w16 + k * n, n));
        }
        const std::size_t odd = n - std::size_t(trial % 9);
        check("dot_u8_i16", dot_u8_i16_FAST(in, w16, odd) == dot_u8_i16_SCALAR(in, w16, odd));
    }

    std::printf("%s (%d failures)\n", g_failures == 0 ? "ALL PASS" : "FAILURES PRESENT", g_failures);
    return g_failures == 0 ? 0 : 1;
}
