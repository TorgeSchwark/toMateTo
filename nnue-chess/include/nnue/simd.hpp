#pragma once
// Low-level SIMD kernels used by the NNUE evaluator.
//
// Four tiers, selected at compile time by which macros the compiler defines:
//   - AVX512VNNI  (fastest: fused int8 dot product via _mm512_dpbusd_epi32)
//   - AVX2        (baseline: the classic maddubs+madd int8 dot-product trick)
//   - NEON        (64-bit ARM, e.g. Raspberry Pi; uses SDOT where the CPU has
//                  "dotprod" - Pi 5 yes, Pi 4 no)
//   - scalar      (portability / correctness reference, always available)
//
// Build with -mavx2 (baseline) and optionally -mavx512f -mavx512bw -mavx512vnni
// (or MSVC /arch:AVX2 / /arch:AVX512) to enable the fast paths. NEON is part of
// every 64-bit ARM CPU; -march=native additionally enables SDOT. Without any of
// those everything still compiles and runs via the scalar fallback.
// tests/test_simd.cpp compares every kernel with the scalar one
// (tests/run_simd_arm.sh does that for ARM under qemu).
//
// Define NNUE_FORCE_SCALAR before including this header to disable all
// intrinsics paths regardless of compiler flags (useful for correctness
// testing: compare the vectorized result against the scalar reference).

#include <cstdint>
#include <cstddef>

#if !defined(NNUE_FORCE_SCALAR)
  #if defined(__AVX512VNNI__)
    #include <immintrin.h>
    #define NNUE_HAVE_AVX512VNNI 1
  #endif
  #if defined(__AVX2__)
    #include <immintrin.h>
    #define NNUE_HAVE_AVX2 1
  #endif
  #if defined(__aarch64__) && defined(__ARM_NEON)
    #include <arm_neon.h>
    #define NNUE_HAVE_NEON 1
  #endif
#endif

namespace nnue::simd {

inline int32_t clamp_i32(int32_t v, int32_t lo, int32_t hi) {
    return v < lo ? lo : (v > hi ? hi : v);
}

#if defined(NNUE_HAVE_AVX2)
inline int32_t hsum_epi32(__m256i v) {
    __m128i lo = _mm256_castsi256_si128(v);
    __m128i hi = _mm256_extracti128_si256(v, 1);
    lo = _mm_add_epi32(lo, hi);
    lo = _mm_hadd_epi32(lo, lo);
    lo = _mm_hadd_epi32(lo, lo);
    return _mm_cvtsi128_si32(lo);
}
#endif

#if defined(NNUE_HAVE_NEON)
// acc[lane] += the four input*weight products of that lane. The inputs are
// <= 127, so they may be read as signed bytes, which is what SDOT needs.
// Without SDOT every product fits in int16 (|127 * -128| < 32768); vpadal adds
// neighbouring pairs into int32, so nothing can saturate.
inline int32x4_t dot4_neon(int32x4_t acc, int8x16_t in, int8x16_t w) {
#if defined(__ARM_FEATURE_DOTPROD)
    return vdotq_s32(acc, in, w);
#else
    acc = vpadalq_s16(acc, vmull_s8(vget_low_s8(in), vget_low_s8(w)));
    return vpadalq_s16(acc, vmull_high_s8(in, w));
#endif
}

// acc += the products of 16 inputs (widened to int16 in lo/hi) and 16 int16 weights
inline int32x4_t mla16_neon(int32x4_t acc, int16x8_t lo, int16x8_t hi, const int16_t* w) {
    const int16x8_t w0 = vld1q_s16(w), w1 = vld1q_s16(w + 8);
    acc = vmlal_s16(acc, vget_low_s16(lo), vget_low_s16(w0));
    acc = vmlal_high_s16(acc, lo, w0);
    acc = vmlal_s16(acc, vget_low_s16(hi), vget_low_s16(w1));
    return vmlal_high_s16(acc, hi, w1);
}
#endif

// sum_j input_u8[j] * weight_s8[j]  for j in [0, n)
// `input` must hold values in [0, 127] (guaranteed by ClippedReLU output),
// so it is safe to reinterpret as unsigned - that is what makes the AVX2
// maddubs_epi16 (unsigned x signed -> int16) trick applicable.
inline int32_t dot_i8(const uint8_t* input, const int8_t* weight, std::size_t n) {
#if defined(NNUE_HAVE_AVX512VNNI)
    __m512i acc = _mm512_setzero_si512();
    std::size_t i = 0;
    for (; i + 64 <= n; i += 64) {
        __m512i in = _mm512_loadu_si512(reinterpret_cast<const void*>(input + i));
        __m512i w  = _mm512_loadu_si512(reinterpret_cast<const void*>(weight + i));
        acc = _mm512_dpbusd_epi32(acc, in, w); // acc += sum(in * w) as 4-wide int8 dot per int32 lane
    }
    int32_t sum = _mm512_reduce_add_epi32(acc);
    for (; i < n; ++i) sum += int32_t(input[i]) * int32_t(weight[i]);
    return sum;
#elif defined(NNUE_HAVE_AVX2)
    __m256i acc = _mm256_setzero_si256();
    const __m256i ones16 = _mm256_set1_epi16(1);
    std::size_t i = 0;
    for (; i + 32 <= n; i += 32) {
        __m256i in = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(input + i));
        __m256i w  = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(weight + i));
        // unsigned(in) * signed(w), horizontally paired into 16 x int16
        __m256i prod16 = _mm256_maddubs_epi16(in, w);
        // widen the 16 pairs to int32 (madd with all-ones is a widening sum, not a second multiply)
        __m256i prod32 = _mm256_madd_epi16(prod16, ones16);
        acc = _mm256_add_epi32(acc, prod32);
    }
    int32_t sum = hsum_epi32(acc);
    for (; i < n; ++i) sum += int32_t(input[i]) * int32_t(weight[i]);
    return sum;
#elif defined(NNUE_HAVE_NEON)
    int32x4_t acc = vdupq_n_s32(0);
    std::size_t i = 0;
    for (; i + 16 <= n; i += 16)
        acc = dot4_neon(acc, vreinterpretq_s8_u8(vld1q_u8(input + i)), vld1q_s8(weight + i));
    int32_t sum = vaddvq_s32(acc);
    for (; i < n; ++i) sum += int32_t(input[i]) * int32_t(weight[i]);
    return sum;
#else
    int32_t sum = 0;
    for (std::size_t i = 0; i < n; ++i) sum += int32_t(input[i]) * int32_t(weight[i]);
    return sum;
#endif
}

// acc[i] += row[i], row is int8 sign-extended to int16 before adding.
// Used for the sparse feature-transformer's incremental accumulator update.
inline void add_row_i8_to_i16(int16_t* acc, const int8_t* row, std::size_t n) {
#if defined(NNUE_HAVE_AVX2)
    std::size_t i = 0;
    for (; i + 16 <= n; i += 16) {
        __m128i r8  = _mm_loadu_si128(reinterpret_cast<const __m128i*>(row + i));
        __m256i r16 = _mm256_cvtepi8_epi16(r8); // sign-extend 16 x int8 -> 16 x int16
        __m256i a16 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(acc + i));
        a16 = _mm256_add_epi16(a16, r16);
        _mm256_storeu_si256(reinterpret_cast<__m256i*>(acc + i), a16);
    }
    for (; i < n; ++i) acc[i] = int16_t(acc[i] + int16_t(row[i]));
#elif defined(NNUE_HAVE_NEON)
    std::size_t i = 0;
    for (; i + 16 <= n; i += 16) {
        const int8x16_t r = vld1q_s8(row + i);
        vst1q_s16(acc + i, vaddw_s8(vld1q_s16(acc + i), vget_low_s8(r)));
        vst1q_s16(acc + i + 8, vaddw_high_s8(vld1q_s16(acc + i + 8), r));
    }
    for (; i < n; ++i) acc[i] = int16_t(acc[i] + int16_t(row[i]));
#else
    for (std::size_t i = 0; i < n; ++i) acc[i] = int16_t(acc[i] + int16_t(row[i]));
#endif
}

// acc[i] -= row[i]
inline void sub_row_i8_from_i16(int16_t* acc, const int8_t* row, std::size_t n) {
#if defined(NNUE_HAVE_AVX2)
    std::size_t i = 0;
    for (; i + 16 <= n; i += 16) {
        __m128i r8  = _mm_loadu_si128(reinterpret_cast<const __m128i*>(row + i));
        __m256i r16 = _mm256_cvtepi8_epi16(r8);
        __m256i a16 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(acc + i));
        a16 = _mm256_sub_epi16(a16, r16);
        _mm256_storeu_si256(reinterpret_cast<__m256i*>(acc + i), a16);
    }
    for (; i < n; ++i) acc[i] = int16_t(acc[i] - int16_t(row[i]));
#elif defined(NNUE_HAVE_NEON)
    std::size_t i = 0;
    for (; i + 16 <= n; i += 16) {
        const int8x16_t r = vld1q_s8(row + i);
        vst1q_s16(acc + i, vsubw_s8(vld1q_s16(acc + i), vget_low_s8(r)));
        vst1q_s16(acc + i + 8, vsubw_high_s8(vld1q_s16(acc + i + 8), r));
    }
    for (; i < n; ++i) acc[i] = int16_t(acc[i] - int16_t(row[i]));
#else
    for (std::size_t i = 0; i < n; ++i) acc[i] = int16_t(acc[i] - int16_t(row[i]));
#endif
}

// acc[i] += row[i] / acc[i] -= row[i], both int16 (feature transformer with
// int16 weights - the accumulate is plain wrapping int16 addition, same as
// the int8 variants above once the row has been widened).
inline void add_row_i16_to_i16(int16_t* acc, const int16_t* row, std::size_t n) {
#if defined(NNUE_HAVE_AVX2)
    std::size_t i = 0;
    for (; i + 16 <= n; i += 16) {
        __m256i r16 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(row + i));
        __m256i a16 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(acc + i));
        _mm256_storeu_si256(reinterpret_cast<__m256i*>(acc + i), _mm256_add_epi16(a16, r16));
    }
    for (; i < n; ++i) acc[i] = int16_t(acc[i] + row[i]);
#elif defined(NNUE_HAVE_NEON)
    std::size_t i = 0;
    for (; i + 16 <= n; i += 16) {
        vst1q_s16(acc + i, vaddq_s16(vld1q_s16(acc + i), vld1q_s16(row + i)));
        vst1q_s16(acc + i + 8, vaddq_s16(vld1q_s16(acc + i + 8), vld1q_s16(row + i + 8)));
    }
    for (; i < n; ++i) acc[i] = int16_t(acc[i] + row[i]);
#else
    for (std::size_t i = 0; i < n; ++i) acc[i] = int16_t(acc[i] + row[i]);
#endif
}

inline void sub_row_i16_from_i16(int16_t* acc, const int16_t* row, std::size_t n) {
#if defined(NNUE_HAVE_AVX2)
    std::size_t i = 0;
    for (; i + 16 <= n; i += 16) {
        __m256i r16 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(row + i));
        __m256i a16 = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(acc + i));
        _mm256_storeu_si256(reinterpret_cast<__m256i*>(acc + i), _mm256_sub_epi16(a16, r16));
    }
    for (; i < n; ++i) acc[i] = int16_t(acc[i] - row[i]);
#elif defined(NNUE_HAVE_NEON)
    std::size_t i = 0;
    for (; i + 16 <= n; i += 16) {
        vst1q_s16(acc + i, vsubq_s16(vld1q_s16(acc + i), vld1q_s16(row + i)));
        vst1q_s16(acc + i + 8, vsubq_s16(vld1q_s16(acc + i + 8), vld1q_s16(row + i + 8)));
    }
    for (; i < n; ++i) acc[i] = int16_t(acc[i] - row[i]);
#else
    for (std::size_t i = 0; i < n; ++i) acc[i] = int16_t(acc[i] - row[i]);
#endif
}

// dst = src + adds[0..NA-1] - subs[0..NS-1] in one pass (all int16 rows of
// length n, wrapping like the single-row kernels; dst may be src). A chess move
// changes at most one feature "on" and two "off" per perspective, so the whole
// update of a child position is one such call instead of copy + add + subtract.
template <int NA, int NS>
inline void combine_rows_i16(int16_t* dst, const int16_t* src, const int16_t* const* adds,
                             const int16_t* const* subs, std::size_t n) {
    std::size_t i = 0;
#if defined(NNUE_HAVE_AVX2)
    for (; i + 16 <= n; i += 16) {
        __m256i v = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(src + i));
        for (int k = 0; k < NA; ++k)
            v = _mm256_add_epi16(v, _mm256_loadu_si256(reinterpret_cast<const __m256i*>(adds[k] + i)));
        for (int k = 0; k < NS; ++k)
            v = _mm256_sub_epi16(v, _mm256_loadu_si256(reinterpret_cast<const __m256i*>(subs[k] + i)));
        _mm256_storeu_si256(reinterpret_cast<__m256i*>(dst + i), v);
    }
#elif defined(NNUE_HAVE_NEON)
    for (; i + 16 <= n; i += 16) {
        int16x8_t low = vld1q_s16(src + i), high = vld1q_s16(src + i + 8);
        for (int k = 0; k < NA; ++k) {
            low = vaddq_s16(low, vld1q_s16(adds[k] + i));
            high = vaddq_s16(high, vld1q_s16(adds[k] + i + 8));
        }
        for (int k = 0; k < NS; ++k) {
            low = vsubq_s16(low, vld1q_s16(subs[k] + i));
            high = vsubq_s16(high, vld1q_s16(subs[k] + i + 8));
        }
        vst1q_s16(dst + i, low);
        vst1q_s16(dst + i + 8, high);
    }
#endif
    for (; i < n; ++i) {
        int16_t v = src[i];
        for (int k = 0; k < NA; ++k) v = int16_t(v + adds[k][i]);
        for (int k = 0; k < NS; ++k) v = int16_t(v - subs[k][i]);
        dst[i] = v;
    }
}

// sum_j input_u8[j] * weight_s16[j]  (input in [0,127]); used by the small
// int16 layers at the end of the network, where n is tiny (<= a few dozen).
inline int32_t dot_u8_i16(const uint8_t* input, const int16_t* weight, std::size_t n) {
    int32_t sum = 0;
    std::size_t i = 0;
#if defined(NNUE_HAVE_AVX2)
    __m256i acc = _mm256_setzero_si256();
    for (; i + 16 <= n; i += 16) {
        const __m256i in = _mm256_cvtepu8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(input + i)));
        const __m256i w = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(weight + i));
        acc = _mm256_add_epi32(acc, _mm256_madd_epi16(in, w));  // pair sums <= 2*127*32768, no overflow
    }
    sum = hsum_epi32(acc);
#elif defined(NNUE_HAVE_NEON)
    int32x4_t acc = vdupq_n_s32(0);
    for (; i + 16 <= n; i += 16) {
        const uint8x16_t in = vld1q_u8(input + i);
        acc = mla16_neon(acc, vreinterpretq_s16_u16(vmovl_u8(vget_low_u8(in))),
                         vreinterpretq_s16_u16(vmovl_high_u8(in)), weight + i);
    }
    sum = vaddvq_s32(acc);
#endif
    for (; i < n; ++i) sum += int32_t(input[i]) * int32_t(weight[i]);
    return sum;
}

// ---- four output neurons at once ------------------------------------------
// out[k] = bias[k] + sum_j input[j] * weights[k * n + j]   for k = 0..3
// Same integer result as four dot products, but the input is loaded once for
// all four and the four horizontal sums are done together, which is where most
// of the time went for these layer sizes.

#if defined(NNUE_HAVE_AVX2)
// acc[lane] += the four u8*s8 products of that lane
inline __m256i dpbusd_256(__m256i acc, __m256i in, __m256i w) {
#if defined(__AVXVNNI__)
    return _mm256_dpbusd_avx_epi32(acc, in, w);
#elif defined(__AVX512VNNI__) && defined(__AVX512VL__)
    return _mm256_dpbusd_epi32(acc, in, w);
#else
    // maddubs cannot saturate here: inputs are <= 127, so |pair sum| <= 2*127*128 < 32767
    return _mm256_add_epi32(acc, _mm256_madd_epi16(_mm256_maddubs_epi16(in, w), _mm256_set1_epi16(1)));
#endif
}

// {sum of a's lanes, of b's, of c's, of d's}
inline __m128i hsum4_epi32(__m256i a, __m256i b, __m256i c, __m256i d) {
    const __m256i abcd = _mm256_hadd_epi32(_mm256_hadd_epi32(a, b), _mm256_hadd_epi32(c, d));
    return _mm_add_epi32(_mm256_castsi256_si128(abcd), _mm256_extracti128_si256(abcd, 1));
}

inline void store_biased4(__m128i sums, const int32_t* bias, int32_t* out) {
    _mm_storeu_si128(reinterpret_cast<__m128i*>(out),
                     _mm_add_epi32(sums, _mm_loadu_si128(reinterpret_cast<const __m128i*>(bias))));
}
#endif

// n must be a multiple of 32; input values in [0, 127]
inline void affine4_i8(const uint8_t* input, const int8_t* weights, const int32_t* bias, int32_t* out,
                       std::size_t n) {
#if defined(NNUE_HAVE_AVX2)
    __m256i a0 = _mm256_setzero_si256(), a1 = a0, a2 = a0, a3 = a0;
    for (std::size_t i = 0; i < n; i += 32) {
        const __m256i in = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(input + i));
        a0 = dpbusd_256(a0, in, _mm256_loadu_si256(reinterpret_cast<const __m256i*>(weights + i)));
        a1 = dpbusd_256(a1, in, _mm256_loadu_si256(reinterpret_cast<const __m256i*>(weights + n + i)));
        a2 = dpbusd_256(a2, in, _mm256_loadu_si256(reinterpret_cast<const __m256i*>(weights + 2 * n + i)));
        a3 = dpbusd_256(a3, in, _mm256_loadu_si256(reinterpret_cast<const __m256i*>(weights + 3 * n + i)));
    }
    store_biased4(hsum4_epi32(a0, a1, a2, a3), bias, out);
#elif defined(NNUE_HAVE_NEON)
    int32x4_t a0 = vdupq_n_s32(0), a1 = a0, a2 = a0, a3 = a0;
    for (std::size_t i = 0; i < n; i += 16) {
        const int8x16_t in = vreinterpretq_s8_u8(vld1q_u8(input + i));
        a0 = dot4_neon(a0, in, vld1q_s8(weights + i));
        a1 = dot4_neon(a1, in, vld1q_s8(weights + n + i));
        a2 = dot4_neon(a2, in, vld1q_s8(weights + 2 * n + i));
        a3 = dot4_neon(a3, in, vld1q_s8(weights + 3 * n + i));
    }
    // {sum of a0's lanes, of a1's, of a2's, of a3's} + bias
    vst1q_s32(out, vaddq_s32(vpaddq_s32(vpaddq_s32(a0, a1), vpaddq_s32(a2, a3)), vld1q_s32(bias)));
#else
    for (std::size_t k = 0; k < 4; ++k) out[k] = bias[k] + dot_i8(input, weights + k * n, n);
#endif
}

// the same for int16 weights; n must be a multiple of 16
inline void affine4_u8_i16(const uint8_t* input, const int16_t* weights, const int32_t* bias, int32_t* out,
                           std::size_t n) {
#if defined(NNUE_HAVE_AVX2)
    __m256i a0 = _mm256_setzero_si256(), a1 = a0, a2 = a0, a3 = a0;
    for (std::size_t i = 0; i < n; i += 16) {
        const __m256i in = _mm256_cvtepu8_epi16(_mm_loadu_si128(reinterpret_cast<const __m128i*>(input + i)));
        const auto row = [&](std::size_t k) {
            return _mm256_loadu_si256(reinterpret_cast<const __m256i*>(weights + k * n + i));
        };
        a0 = _mm256_add_epi32(a0, _mm256_madd_epi16(in, row(0)));
        a1 = _mm256_add_epi32(a1, _mm256_madd_epi16(in, row(1)));
        a2 = _mm256_add_epi32(a2, _mm256_madd_epi16(in, row(2)));
        a3 = _mm256_add_epi32(a3, _mm256_madd_epi16(in, row(3)));
    }
    store_biased4(hsum4_epi32(a0, a1, a2, a3), bias, out);
#elif defined(NNUE_HAVE_NEON)
    int32x4_t a0 = vdupq_n_s32(0), a1 = a0, a2 = a0, a3 = a0;
    for (std::size_t i = 0; i < n; i += 16) {
        const uint8x16_t in = vld1q_u8(input + i);
        const int16x8_t lo = vreinterpretq_s16_u16(vmovl_u8(vget_low_u8(in)));
        const int16x8_t hi = vreinterpretq_s16_u16(vmovl_high_u8(in));
        a0 = mla16_neon(a0, lo, hi, weights + i);
        a1 = mla16_neon(a1, lo, hi, weights + n + i);
        a2 = mla16_neon(a2, lo, hi, weights + 2 * n + i);
        a3 = mla16_neon(a3, lo, hi, weights + 3 * n + i);
    }
    vst1q_s32(out, vaddq_s32(vpaddq_s32(vpaddq_s32(a0, a1), vpaddq_s32(a2, a3)), vld1q_s32(bias)));
#else
    for (std::size_t k = 0; k < 4; ++k) out[k] = bias[k] + dot_u8_i16(input, weights + k * n, n);
#endif
}

// ClippedReLU + requantization: int16 accumulator -> uint8, clamp(x >> shift, 0, 127).
// Feeds the feature-transformer output into the first int8 affine layer.
inline void crelu_i16_to_u8(const int16_t* in, uint8_t* out, std::size_t n, int shift) {
#if defined(NNUE_HAVE_AVX2)
    std::size_t i = 0;
    const __m256i zero = _mm256_setzero_si256();
    for (; i + 32 <= n; i += 32) {
        __m256i a = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(in + i));
        __m256i b = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(in + i + 16));
        a = _mm256_srai_epi16(a, shift);
        b = _mm256_srai_epi16(b, shift);
        __m256i packed = _mm256_packs_epi16(a, b);          // saturating int16 -> int8, lane-interleaved
        packed = _mm256_permute4x64_epi64(packed, 0xD8);    // undo AVX2's 128-bit lane interleave
        packed = _mm256_max_epi8(packed, zero);              // clamp lower bound to 0
        _mm256_storeu_si256(reinterpret_cast<__m256i*>(out + i), packed);
    }
    // what is left over (written from n so the compiler sees how short it is)
    for (std::size_t rest = n - n % 32; rest < n; ++rest) {
        int32_t v = int32_t(in[rest]) >> shift;
        out[rest] = uint8_t(clamp_i32(v, 0, 127));
    }
#elif defined(NNUE_HAVE_NEON)
    const int16x8_t down = vdupq_n_s16(int16_t(-shift));   // shifting left by -shift = arithmetic right shift
    const uint8x16_t top = vdupq_n_u8(127);
    std::size_t i = 0;
    for (; i + 16 <= n; i += 16) {
        const int16x8_t a = vshlq_s16(vld1q_s16(in + i), down);
        const int16x8_t b = vshlq_s16(vld1q_s16(in + i + 8), down);
        // vqmovun saturates to [0, 255], so only the upper bound is left
        vst1q_u8(out + i, vminq_u8(vcombine_u8(vqmovun_s16(a), vqmovun_s16(b)), top));
    }
    // what is left over (written from n so the compiler sees how short it is)
    for (std::size_t rest = n - n % 16; rest < n; ++rest) {
        int32_t v = int32_t(in[rest]) >> shift;
        out[rest] = uint8_t(clamp_i32(v, 0, 127));
    }
#else
    for (std::size_t i = 0; i < n; ++i) {
        int32_t v = int32_t(in[i]) >> shift;
        out[i] = uint8_t(clamp_i32(v, 0, 127));
    }
#endif
}

// ClippedReLU + requantization: int32 layer output -> uint8, clamp(x >> shift, 0, 127).
// Feeds one hidden affine layer's output into the next.
inline void crelu_i32_to_u8(const int32_t* in, uint8_t* out, std::size_t n, int shift) {
#if defined(NNUE_HAVE_AVX2)
    std::size_t i = 0;
    const __m256i zero = _mm256_setzero_si256();
    const __m256i fixlanes = _mm256_setr_epi32(0, 4, 1, 5, 2, 6, 3, 7);
    for (; i + 32 <= n; i += 32) {
        __m256i a = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(in + i));
        __m256i b = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(in + i + 8));
        __m256i c = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(in + i + 16));
        __m256i d = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(in + i + 24));
        a = _mm256_srai_epi32(a, shift);
        b = _mm256_srai_epi32(b, shift);
        c = _mm256_srai_epi32(c, shift);
        d = _mm256_srai_epi32(d, shift);
        __m256i ab16 = _mm256_packs_epi32(a, b);   // saturating int32 -> int16
        __m256i cd16 = _mm256_packs_epi32(c, d);
        __m256i packed = _mm256_packs_epi16(ab16, cd16); // saturating int16 -> int8
        // two pack stages leave the 32 bytes permuted as 8 dword-groups in
        // {0,2,4,6 (from ab16/cd16 low halves), 1,3,5,7 (high halves)} order;
        // fixlanes restores the original element order.
        packed = _mm256_permutevar8x32_epi32(packed, fixlanes);
        packed = _mm256_max_epi8(packed, zero);
        _mm256_storeu_si256(reinterpret_cast<__m256i*>(out + i), packed);
    }
    for (; i < n; ++i) {
        int32_t v = in[i] >> shift;
        out[i] = uint8_t(clamp_i32(v, 0, 127));
    }
#elif defined(NNUE_HAVE_NEON)
    const int32x4_t down = vdupq_n_s32(-shift);
    const uint8x16_t top = vdupq_n_u8(127);
    std::size_t i = 0;
    for (; i + 16 <= n; i += 16) {
        const int32x4_t a = vshlq_s32(vld1q_s32(in + i), down), b = vshlq_s32(vld1q_s32(in + i + 4), down);
        const int32x4_t c = vshlq_s32(vld1q_s32(in + i + 8), down), d = vshlq_s32(vld1q_s32(in + i + 12), down);
        const int16x8_t ab = vcombine_s16(vqmovn_s32(a), vqmovn_s32(b));   // saturating int32 -> int16
        const int16x8_t cd = vcombine_s16(vqmovn_s32(c), vqmovn_s32(d));
        vst1q_u8(out + i, vminq_u8(vcombine_u8(vqmovun_s16(ab), vqmovun_s16(cd)), top));
    }
    for (std::size_t rest = n - n % 16; rest < n; ++rest) {
        int32_t v = in[rest] >> shift;
        out[rest] = uint8_t(clamp_i32(v, 0, 127));
    }
#else
    for (std::size_t i = 0; i < n; ++i) {
        int32_t v = in[i] >> shift;
        out[i] = uint8_t(clamp_i32(v, 0, 127));
    }
#endif
}

} // namespace nnue::simd
