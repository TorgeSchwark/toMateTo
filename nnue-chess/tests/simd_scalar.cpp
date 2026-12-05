// Compiled WITHOUT vector-extension flags (plain -O2), so simd.hpp falls
// back to its scalar reference implementation. Also forces it explicitly.
#define NNUE_FORCE_SCALAR
#include "../include/nnue/simd.hpp"
#include "simd_wrappers.hpp"

int32_t dot_u8_i16_SCALAR(const uint8_t* input, const int16_t* weight, std::size_t n) {
    return nnue::simd::dot_u8_i16(input, weight, n);
}
void affine4_i8_SCALAR(const uint8_t* input, const int8_t* weights, const int32_t* bias, int32_t* out, std::size_t n) {
    nnue::simd::affine4_i8(input, weights, bias, out, n);
}
void affine4_u8_i16_SCALAR(const uint8_t* input, const int16_t* weights, const int32_t* bias, int32_t* out, std::size_t n) {
    nnue::simd::affine4_u8_i16(input, weights, bias, out, n);
}
int32_t dot_i8_SCALAR(const uint8_t* input, const int8_t* weight, std::size_t n) {
    return nnue::simd::dot_i8(input, weight, n);
}
void add_row_i8_to_i16_SCALAR(int16_t* acc, const int8_t* row, std::size_t n) {
    nnue::simd::add_row_i8_to_i16(acc, row, n);
}
void sub_row_i8_from_i16_SCALAR(int16_t* acc, const int8_t* row, std::size_t n) {
    nnue::simd::sub_row_i8_from_i16(acc, row, n);
}
void crelu_i16_to_u8_SCALAR(const int16_t* in, uint8_t* out, std::size_t n, int shift) {
    nnue::simd::crelu_i16_to_u8(in, out, n, shift);
}
void crelu_i32_to_u8_SCALAR(const int32_t* in, uint8_t* out, std::size_t n, int shift) {
    nnue::simd::crelu_i32_to_u8(in, out, n, shift);
}
void add_row_i16_to_i16_SCALAR(int16_t* acc, const int16_t* row, std::size_t n) {
    nnue::simd::add_row_i16_to_i16(acc, row, n);
}
void sub_row_i16_from_i16_SCALAR(int16_t* acc, const int16_t* row, std::size_t n) {
    nnue::simd::sub_row_i16_from_i16(acc, row, n);
}
// variant: which of the three instantiations the engine uses
void combine_rows_i16_SCALAR(int variant, int16_t* dst, const int16_t* src, const int16_t* const* adds,
                            const int16_t* const* subs, std::size_t n) {
    if (variant == 0) nnue::simd::combine_rows_i16<1, 1>(dst, src, adds, subs, n);
    else if (variant == 1) nnue::simd::combine_rows_i16<1, 2>(dst, src, adds, subs, n);
    else nnue::simd::combine_rows_i16<0, 1>(dst, src, adds, subs, n);
}
