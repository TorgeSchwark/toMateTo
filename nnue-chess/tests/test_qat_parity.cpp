// Quantization-aware-training parity test: the float training network's
// forward pass (which fake-quantizes weights and activations to the deployed
// integer grids) must reproduce what the exported integer network computes.
// If this holds, training-time loss IS the deployed network's loss - there is
// no hidden "and then it gets quantized" gap left to guess at.
//
// Random (untrained) weights on purpose: parity is a property of the two
// forward implementations, not of any particular trained net. Compares
//   float:   400 * TrainNetwork::forward().out_pre   (== centipawns)
//   integer: NNUE::evaluate_cp() on an accumulator built from the same features
// over many random feature sets, and additionally checks that a legacy-format
// (int8) file loads and evaluates identically to the same net saved in the
// current format.

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>
#include <fstream>
#include <memory>
#include <random>
#include <vector>

#include "train_network.hpp"

#ifndef NNUE_ACC_SIZE
#define NNUE_ACC_SIZE 256
#endif
#ifndef NNUE_H1
#define NNUE_H1 128
#endif
#ifndef NNUE_H2
#define NNUE_H2 32
#endif
#ifndef NNUE_H3
#define NNUE_H3 32
#endif

using namespace nnue;
using namespace nnue::train;

int main() {
    using Train = TrainNetwork<NNUE_ACC_SIZE, NNUE_H1, NNUE_H2, NNUE_H3>;
    using Inf = NNUE<NNUE_ACC_SIZE, NNUE_H1, NNUE_H2, NNUE_H3>;

    auto train = std::make_unique<Train>(1e-4f);
    std::mt19937 rng(12345);
    std::uniform_real_distribution<float> w(-0.05f, 0.05f);
    std::uniform_real_distribution<float> hw(-0.4f, 0.4f);
    for (std::size_t f = 0; f < NUM_FEATURES; ++f) {
        float* row = train->ft_weight_opt.row(f);
        for (std::size_t d = 0; d < NNUE_ACC_SIZE; ++d) row[d] = w(rng);
    }
    // Wider hidden weights than the training init so activations spread across
    // the whole 0..127 range instead of clustering; also exercises int16 layers.
    for (float& x : train->layer2.weight) x = hw(rng) * 0.5f;
    for (float& x : train->layer3.weight) x = hw(rng);
    for (float& x : train->output.weight) x = hw(rng);
    for (float& x : train->output.bias) x = 0.13f;
    train->requantize_all();

    auto inf = Inf::make();
    train->quantize_into(*inf);

    std::uniform_int_distribution<int> feat(0, int(NUM_FEATURES) - 1);
    std::uniform_int_distribution<int> nfeat(2, 30);
    double max_diff = 0.0, sum_diff = 0.0;
    int n = 20000, active_samples = 0;
    for (int i = 0; i < n; ++i) {
        TrainingSample s;
        const int nw = nfeat(rng), nb = nfeat(rng);
        for (int k = 0; k < nw; ++k) s.white_features.push_back(feat(rng));
        for (int k = 0; k < nb; ++k) s.black_features.push_back(feat(rng));
        s.side_to_move = (i & 1) ? BLACK : WHITE;
        s.target_wdl = 0.5f;

        Train::Cache cache;
        train->forward(s, cache);
        const double float_cp = 400.0 * double(cache.out_pre);

        Accumulator<NNUE_ACC_SIZE> acc;
        acc.refresh(inf->feature_transformer, WHITE, s.white_features);
        acc.refresh(inf->feature_transformer, BLACK, s.black_features);
        const double int_cp = double(inf->evaluate_cp(acc, s.side_to_move));

        const double d = std::fabs(float_cp - int_cp);
        max_diff = std::max(max_diff, d);
        sum_diff += d;
        if (std::fabs(int_cp) > 1.0) ++active_samples;
    }
    std::printf("float(QAT) vs integer network over %d random positions: max |diff| = %.5f cp, mean = %.6f cp"
                " (%d/%d samples with |eval| > 1cp)\n", n, max_diff, sum_diff / n, active_samples, n);
    bool ok = max_diff < 0.05 && active_samples > n / 2;

    // Factorized features: the shared (piece, square) rows must coalesce into
    // the exported weights exactly (forward pass == integer network again).
    {
        train->set_factorized(true);
        for (std::size_t r = 0; r < Train::NUM_FACTOR_ROWS; ++r) {
            float* row = train->factor_opt.row(r);
            for (std::size_t d = 0; d < NNUE_ACC_SIZE; ++d) row[d] = w(rng);
        }
        auto inf2 = Inf::make();
        train->quantize_into(*inf2);
        double fmax = 0.0;
        for (int i = 0; i < 5000; ++i) {
            TrainingSample s;
            const int nw = nfeat(rng), nb = nfeat(rng);
            for (int k = 0; k < nw; ++k) s.white_features.push_back(feat(rng));
            for (int k = 0; k < nb; ++k) s.black_features.push_back(feat(rng));
            s.side_to_move = (i & 1) ? BLACK : WHITE;
            s.target_wdl = 0.5f;
            Train::Cache cache;
            train->forward(s, cache);
            Accumulator<NNUE_ACC_SIZE> acc;
            acc.refresh(inf2->feature_transformer, WHITE, s.white_features);
            acc.refresh(inf2->feature_transformer, BLACK, s.black_features);
            fmax = std::max(fmax, std::fabs(400.0 * double(cache.out_pre) - double(inf2->evaluate_cp(acc, s.side_to_move))));
        }
        std::printf("factorized float(QAT) vs integer network: max |diff| = %.5f cp\n", fmax);
        ok = ok && fmax < 0.05;
        train->set_factorized(false);
    }

    // Current-format save/load round trip must be lossless.
    {
        const std::string path = "qat_parity_roundtrip.nnue";
        if (!inf->save(path)) { std::printf("FAIL: could not save\n"); return 1; }
        auto again = Inf::make();
        if (!again->load(path)) { std::printf("FAIL: could not reload current-format file\n"); return 1; }
        double rt_max = 0.0;
        for (int i = 0; i < 500; ++i) {
            std::vector<int> wf, bf;
            const int nw = nfeat(rng);
            for (int k = 0; k < nw; ++k) { wf.push_back(feat(rng)); bf.push_back(feat(rng)); }
            Accumulator<NNUE_ACC_SIZE> a1, a2;
            a1.refresh(inf->feature_transformer, WHITE, wf); a1.refresh(inf->feature_transformer, BLACK, bf);
            a2.refresh(again->feature_transformer, WHITE, wf); a2.refresh(again->feature_transformer, BLACK, bf);
            rt_max = std::max(rt_max, std::fabs(double(inf->evaluate_cp(a1, WHITE)) - double(again->evaluate_cp(a2, WHITE))));
        }
        std::printf("save/load round trip: max |diff| = %.6f\n", rt_max);
        ok = ok && rt_max == 0.0;
        std::remove(path.c_str());
    }

    // Legacy format: write the same weights in the OLD layout (int8 FT/int8
    // last layers, ft_shift 0, hidden_shift 6), load through the converter,
    // and it must evaluate exactly like the current-format net.
    {
        // Build a legacy file by hand from small int8 values.
        const std::string path = "qat_parity_legacy.nnue";
        {
            std::ofstream f(path, std::ios::binary);
            uint32_t header[7] = {0x4E4E5545u, NNUE_ACC_SIZE, NNUE_H1, NNUE_H2, NNUE_H3, 0, 6};
            f.write(reinterpret_cast<const char*>(header), sizeof(header));
            float scale = 127.0f * 64.0f;
            f.write(reinterpret_cast<const char*>(&scale), sizeof(scale));
            std::uniform_int_distribution<int> i8(-6, 6);
            auto ftw = std::make_unique<std::array<std::array<int8_t, NNUE_ACC_SIZE>, NUM_FEATURES>>();
            for (auto& row : *ftw) for (auto& v : row) v = int8_t(i8(rng));
            std::array<int16_t, NNUE_ACC_SIZE> ftb{};
            for (auto& v : ftb) v = int16_t(40 + i8(rng));
            AffineLayer<2 * NNUE_ACC_SIZE, NNUE_H1> l1; AffineLayer<NNUE_H1, NNUE_H2> l2;
            AffineLayer<NNUE_H2, NNUE_H3> l3; AffineLayer<NNUE_H3, 1> out;
            for (auto& r : l1.weights) for (auto& v : r) v = int8_t(i8(rng));
            for (auto& v : l1.biases) v = 2000 + i8(rng) * 10;
            for (auto& r : l2.weights) for (auto& v : r) v = int8_t(i8(rng));
            for (auto& v : l2.biases) v = 2000 + i8(rng) * 10;
            for (auto& r : l3.weights) for (auto& v : r) v = int8_t(i8(rng));
            for (auto& v : l3.biases) v = 2000 + i8(rng) * 10;
            for (auto& r : out.weights) for (auto& v : r) v = int8_t(i8(rng));
            out.biases[0] = 123;
            f.write(reinterpret_cast<const char*>(ftw.get()), sizeof(*ftw));
            f.write(reinterpret_cast<const char*>(&ftb), sizeof(ftb));
            f.write(reinterpret_cast<const char*>(&l1.weights), sizeof(l1.weights));
            f.write(reinterpret_cast<const char*>(&l1.biases), sizeof(l1.biases));
            f.write(reinterpret_cast<const char*>(&l2.weights), sizeof(l2.weights));
            f.write(reinterpret_cast<const char*>(&l2.biases), sizeof(l2.biases));
            f.write(reinterpret_cast<const char*>(&l3.weights), sizeof(l3.weights));
            f.write(reinterpret_cast<const char*>(&l3.biases), sizeof(l3.biases));
            f.write(reinterpret_cast<const char*>(&out.weights), sizeof(out.weights));
            f.write(reinterpret_cast<const char*>(&out.biases), sizeof(out.biases));

            // Reference: evaluate the SAME legacy weights with the old int8
            // pipeline, written out here directly.
            f.close();
            auto loaded = Inf::make();
            if (!loaded->load(path)) { std::printf("FAIL: legacy file did not load\n"); return 1; }
            double legacy_max = 0.0;
            for (int i = 0; i < 2000; ++i) {
                std::vector<int> wf, bf;
                const int nw = nfeat(rng);
                for (int k = 0; k < nw; ++k) { wf.push_back(feat(rng)); bf.push_back(feat(rng)); }
                const Color stm = (i & 1) ? BLACK : WHITE;
                // old pipeline
                int16_t accw[NNUE_ACC_SIZE], accb[NNUE_ACC_SIZE];
                for (std::size_t d = 0; d < NNUE_ACC_SIZE; ++d) accw[d] = accb[d] = ftb[d];
                for (int fi : wf) for (std::size_t d = 0; d < NNUE_ACC_SIZE; ++d) accw[d] += (*ftw)[std::size_t(fi)][d];
                for (int fi : bf) for (std::size_t d = 0; d < NNUE_ACC_SIZE; ++d) accb[d] += (*ftw)[std::size_t(fi)][d];
                uint8_t in[2 * NNUE_ACC_SIZE];
                const int16_t* first = stm == WHITE ? accw : accb;
                const int16_t* second = stm == WHITE ? accb : accw;
                for (std::size_t d = 0; d < NNUE_ACC_SIZE; ++d) {
                    in[d] = uint8_t(std::min(127, std::max(0, int(first[d]))));
                    in[NNUE_ACC_SIZE + d] = uint8_t(std::min(127, std::max(0, int(second[d]))));
                }
                auto layer = [](const auto& L, const uint8_t* x, std::size_t inn, std::size_t outn, bool relu, int32_t* raw_out, uint8_t* o) {
                    for (std::size_t j = 0; j < outn; ++j) {
                        int32_t s = L.biases[j];
                        for (std::size_t k = 0; k < inn; ++k) s += int32_t(x[k]) * int32_t(L.weights[j][k]);
                        if (relu) o[j] = uint8_t(std::min(127, std::max(0, s >> 6)));
                        else raw_out[j] = s;
                    }
                };
                uint8_t a1[NNUE_H1], a2[NNUE_H2], a3[NNUE_H3];
                layer(l1, in, 2 * NNUE_ACC_SIZE, NNUE_H1, true, nullptr, a1);
                layer(l2, a1, NNUE_H1, NNUE_H2, true, nullptr, a2);
                layer(l3, a2, NNUE_H2, NNUE_H3, true, nullptr, a3);
                int32_t raw = 0;
                layer(out, a3, NNUE_H3, 1, false, &raw, nullptr);
                const double old_cp = double(raw) / (127.0 * 64.0);

                Accumulator<NNUE_ACC_SIZE> acc;
                acc.refresh(loaded->feature_transformer, WHITE, wf);
                acc.refresh(loaded->feature_transformer, BLACK, bf);
                const double new_cp = double(loaded->evaluate_cp(acc, stm));
                legacy_max = std::max(legacy_max, std::fabs(old_cp - new_cp));
            }
            std::printf("legacy int8 file loaded through the converter vs old int8 pipeline: max |diff| = %.6f\n", legacy_max);
            ok = ok && legacy_max < 1e-4;
        }
        std::remove(path.c_str());
    }

    std::printf(ok ? "PASS\n" : "FAIL\n");
    return ok ? 0 : 1;
}
