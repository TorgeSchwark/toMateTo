#pragma once
// Minibatch-Rechnung fuer das Fokus-Netz: je Stellung Softmax ueber alle
// erlaubten Zuege, Fehler = -log(Wahrscheinlichkeit des Lehrerzugs).
// Wie im Training des Bewertungsnetzes wird jede Tabellenzeile (Typ, Feld)
// je Batch nur einmal berechnet und rueckwaerts durchgereicht.

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <unordered_map>
#include <vector>

#include "policy.h"
#include "policy_data.h"
#include "trainer.h"

namespace gnn {

struct PolicyBatchResult {
    double loss = 0;  // Summe der Kreuzentropie
    long top1 = 0, top3 = 0;
    double rank = 0;  // Summe der Plaetze des Lehrerzugs (1 = ganz vorn)
    long count = 0;
};

template <class R>
class PolicyRunner {
public:
    PolicyRunner(PolicyModel<R>& model, Pool& pool) : model_(model), pool_(pool) {}

    // gradient != nullptr: Gradient des MITTLEREN Fehlers wird dorthin geschrieben.
    PolicyBatchResult run(const PolicyDataset& data, const std::vector<uint32_t>& batch,
                          std::vector<std::vector<R>>* gradient) {
        compute_features(data, batch);
        assign_rows(data, batch);
        forward_rows(data);
        const int threads = pool_.size();
        if (gradient) {
            thread_grads_.resize(static_cast<std::size_t>(threads));
            auto parameters = model_.parameters();
            for (auto& g : thread_grads_) {
                g.resize(parameters.size());
                for (std::size_t i = 0; i < parameters.size(); ++i) g[i].assign(parameters[i]->size(), R(0));
            }
            row_grads_.assign(static_cast<std::size_t>(threads), std::vector<R>(rows_.size() * kPolicyHidden, R(0)));
        }
        std::vector<PolicyBatchResult> partial(static_cast<std::size_t>(threads));
        pool_.run(batch.size(), [&](int thread, std::size_t begin, std::size_t end) {
            std::vector<R> h, logit, probability;
            for (std::size_t n = begin; n < end; ++n)
                one_example(data, batch, n, gradient ? thread : -1, partial[static_cast<std::size_t>(thread)], h,
                            logit, probability);
        });
        PolicyBatchResult total;
        for (const PolicyBatchResult& r : partial) {
            total.loss += r.loss;
            total.top1 += r.top1;
            total.top3 += r.top3;
            total.rank += r.rank;
            total.count += r.count;
        }
        if (gradient) {
            backward_rows(data);
            auto parameters = model_.parameters();
            gradient->resize(parameters.size());
            for (std::size_t i = 0; i < parameters.size(); ++i) {
                (*gradient)[i].assign(parameters[i]->size(), R(0));
                for (const auto& g : thread_grads_)
                    for (std::size_t k = 0; k < g[i].size(); ++k) (*gradient)[i][k] += g[i][k];
            }
        }
        return total;
    }

private:
    // Reihenfolge wie PolicyModel::parameters()
    enum { kT1W, kT1B, kT2W, kT2B, kTo1W, kTo1B, kTo2W, kTo2B, kFr1W, kFr1B, kFr2W, kFr2B, kCapW, kCapB, kDynW, kDynB,
           kOutW, kOutB, kLinW, kLinB };
    enum { kRowTo = 0, kRowFrom = 1, kRowCapture = 2 };

    struct Row {
        uint32_t type_state;
        uint32_t variant;
        uint16_t square;
        uint8_t type, moved, kind;
    };
    struct TypeState {
        R hidden[kPolicyTypeHidden], embed[kPolicyEmbed];
    };
    struct RowState {
        R input[kPolicySquareIn], hidden[kPolicySquareHidden], value[kPolicyHidden];
    };
    struct MoveRows {
        int32_t to, from, capture; // capture -1 = kein Schlag
    };

    void compute_features(const PolicyDataset& data, const std::vector<uint32_t>& batch) {
        start_.assign(1, 0);
        for (uint32_t index : batch) start_.push_back(start_.back() + data.examples[index].moves);
        features_.resize(start_.back());
        pool_.run(batch.size(), [&](int, std::size_t begin, std::size_t end) {
            MoveContext context;
            for (std::size_t n = begin; n < end; ++n) {
                const PolicyExample& e = data.examples[batch[n]];
                const VariantTables& t = *data.tables[e.variant];
                const vmg::Position p = data.position(e);
                context.build(t, p);
                for (uint32_t k = 0; k < e.moves; ++k)
                    move_features(t, p, context, data.moves[e.first_move + k].move(), features_[start_[n] + k]);
            }
        });
    }

    void assign_rows(const PolicyDataset& data, const std::vector<uint32_t>& batch) {
        rows_.clear();
        type_keys_.clear();
        move_rows_.resize(features_.size());
        std::unordered_map<uint64_t, int32_t> found;
        std::unordered_map<uint64_t, uint32_t> types;
        auto row = [&](uint32_t variant, int type, int square, int moved, int kind) {
            const uint64_t key = (static_cast<uint64_t>(variant) << 32) | (static_cast<uint64_t>(type) << 16) |
                                 (static_cast<uint64_t>(square) << 3) | (static_cast<uint64_t>(moved) << 2) |
                                 static_cast<uint64_t>(kind);
            auto it = found.find(key);
            if (it != found.end()) return it->second;
            const uint64_t type_key = (static_cast<uint64_t>(variant) << 8) | static_cast<uint64_t>(type);
            auto state = types.find(type_key);
            if (state == types.end()) {
                state = types.emplace(type_key, static_cast<uint32_t>(type_keys_.size())).first;
                type_keys_.push_back({variant, type});
            }
            const int32_t index = static_cast<int32_t>(rows_.size());
            rows_.push_back({state->second, variant, static_cast<uint16_t>(square), static_cast<uint8_t>(type),
                             static_cast<uint8_t>(moved), static_cast<uint8_t>(kind)});
            found.emplace(key, index);
            return index;
        };
        for (std::size_t n = 0; n < batch.size(); ++n) {
            const uint32_t variant = data.examples[batch[n]].variant;
            for (std::size_t m = start_[n]; m < start_[n + 1]; ++m) {
                const MoveFeatures& f = features_[m];
                move_rows_[m].to = row(variant, f.type, f.to_view, f.moved, kRowTo);
                move_rows_[m].from = row(variant, f.type, f.from_view, f.moved, kRowFrom);
                move_rows_[m].capture = f.victim >= 0 ? row(variant, f.victim, 0, 0, kRowCapture) : -1;
            }
        }
    }

    void forward_rows(const PolicyDataset& data) {
        type_states_.resize(type_keys_.size());
        pool_.run(type_keys_.size(), [&](int, std::size_t begin, std::size_t end) {
            for (std::size_t i = begin; i < end; ++i)
                model_.type_embedding(
                    data.tables[type_keys_[i].first]->type_desc[static_cast<std::size_t>(type_keys_[i].second)].data(),
                    type_states_[i].hidden, type_states_[i].embed);
        });
        row_states_.resize(rows_.size());
        pool_.run(rows_.size(), [&](int, std::size_t begin, std::size_t end) {
            float extra[kSquareDim];
            for (std::size_t r = begin; r < end; ++r) {
                const Row& key = rows_[r];
                RowState& s = row_states_[r];
                const R* embed = type_states_[key.type_state].embed;
                if (key.kind == kRowCapture) {
                    model_.capture_table.forward(embed, s.value);
                    continue;
                }
                data.tables[key.variant]->square_features(key.type, key.square, key.moved != 0, extra);
                for (int i = 0; i < kPolicyEmbed; ++i) s.input[i] = embed[i];
                for (int i = 0; i < kSquareDim; ++i) s.input[kPolicyEmbed + i] = static_cast<R>(extra[i]);
                PolicyModel<R>::square_row_forward(key.kind == kRowTo ? model_.to1 : model_.from1,
                                                   key.kind == kRowTo ? model_.to2 : model_.from2, s.input, s.hidden,
                                                   s.value);
            }
        });
    }

    void one_example(const PolicyDataset& data, const std::vector<uint32_t>& batch, std::size_t n, int thread,
                     PolicyBatchResult& total, std::vector<R>& h, std::vector<R>& logit, std::vector<R>& probability) {
        const PolicyExample& e = data.examples[batch[n]];
        const std::size_t first = start_[n], count = start_[n + 1] - first;
        h.assign(count * kPolicyHidden, R(0));
        logit.assign(count, R(0));
        for (std::size_t k = 0; k < count; ++k) {
            const MoveFeatures& f = features_[first + k];
            const MoveRows& r = move_rows_[first + k];
            R* hk = &h[k * kPolicyHidden];
            R x[kMoveDim];
            for (int i = 0; i < kMoveDim; ++i) x[i] = static_cast<R>(f.m[i]);
            model_.dynamic.forward(x, hk);
            for (int j = 0; j < kPolicyHidden; ++j) {
                hk[j] += row_states_[static_cast<std::size_t>(r.to)].value[j] +
                         row_states_[static_cast<std::size_t>(r.from)].value[j];
                if (r.capture >= 0) hk[j] += row_states_[static_cast<std::size_t>(r.capture)].value[j];
            }
            R out = model_.output.b[0] + model_.linear.b[0];
            for (int j = 0; j < kPolicyHidden; ++j)
                out += model_.output.w[static_cast<std::size_t>(j)] * std::max(hk[j], R(0));
            for (int i = 0; i < kMoveDim; ++i) out += model_.linear.w[static_cast<std::size_t>(i)] * x[i];
            logit[k] = out;
        }
        const R highest = *std::max_element(logit.begin(), logit.end());
        double sum = 0;
        probability.resize(count);
        for (std::size_t k = 0; k < count; ++k) {
            probability[k] = std::exp(logit[k] - highest);
            sum += probability[k];
        }
        for (std::size_t k = 0; k < count; ++k) probability[k] = static_cast<R>(probability[k] / sum);
        total.loss += -(static_cast<double>(logit[e.best] - highest) - std::log(sum));
        long rank = 1;
        for (std::size_t k = 0; k < count; ++k) rank += logit[k] > logit[e.best];
        total.top1 += rank == 1;
        total.top3 += rank <= 3;
        total.rank += static_cast<double>(rank);
        ++total.count;
        if (thread < 0) return;

        auto& g = thread_grads_[static_cast<std::size_t>(thread)];
        R* row_grad = row_grads_[static_cast<std::size_t>(thread)].data();
        const R scale = R(1) / static_cast<R>(batch.size());
        for (std::size_t k = 0; k < count; ++k) {
            const R d = (probability[k] - (k == e.best ? R(1) : R(0))) * scale;
            const MoveFeatures& f = features_[first + k];
            const MoveRows& r = move_rows_[first + k];
            const R* hk = &h[k * kPolicyHidden];
            g[kOutB][0] += d;
            g[kLinB][0] += d;
            R dh[kPolicyHidden];
            for (int j = 0; j < kPolicyHidden; ++j) {
                const bool on = hk[j] > R(0);
                if (on) g[kOutW][static_cast<std::size_t>(j)] += d * hk[j];
                dh[j] = on ? d * model_.output.w[static_cast<std::size_t>(j)] : R(0);
                g[kDynB][static_cast<std::size_t>(j)] += dh[j];
            }
            for (int i = 0; i < kMoveDim; ++i) {
                const R x = static_cast<R>(f.m[i]);
                if (x == R(0)) continue;
                g[kLinW][static_cast<std::size_t>(i)] += d * x;
                for (int j = 0; j < kPolicyHidden; ++j)
                    g[kDynW][static_cast<std::size_t>(j * kMoveDim + i)] += dh[j] * x;
            }
            R* to = &row_grad[static_cast<std::size_t>(r.to) * kPolicyHidden];
            R* from = &row_grad[static_cast<std::size_t>(r.from) * kPolicyHidden];
            for (int j = 0; j < kPolicyHidden; ++j) {
                to[j] += dh[j];
                from[j] += dh[j];
            }
            if (r.capture >= 0) {
                R* capture = &row_grad[static_cast<std::size_t>(r.capture) * kPolicyHidden];
                for (int j = 0; j < kPolicyHidden; ++j) capture[j] += dh[j];
            }
        }
    }

    void backward_rows(const PolicyDataset& data) {
        const int threads = pool_.size();
        std::vector<std::vector<R>> embed_grads(static_cast<std::size_t>(threads),
                                                std::vector<R>(type_keys_.size() * kPolicyEmbed, R(0)));
        pool_.run(rows_.size(), [&](int thread, std::size_t begin, std::size_t end) {
            auto& g = thread_grads_[static_cast<std::size_t>(thread)];
            for (std::size_t r = begin; r < end; ++r) {
                R d_value[kPolicyHidden];
                for (int j = 0; j < kPolicyHidden; ++j) {
                    R sum = 0;
                    for (int n = 0; n < threads; ++n) sum += row_grads_[static_cast<std::size_t>(n)][r * kPolicyHidden + j];
                    d_value[j] = sum;
                }
                const Row& key = rows_[r];
                const RowState& s = row_states_[r];
                R* embed_grad = &embed_grads[static_cast<std::size_t>(thread)][key.type_state * kPolicyEmbed];
                if (key.kind == kRowCapture) {
                    model_.capture_table.backward(type_states_[key.type_state].embed, d_value, g[kCapW].data(),
                                                  g[kCapB].data(), embed_grad);
                    continue;
                }
                const bool to = key.kind == kRowTo;
                R d_hidden[kPolicySquareHidden] = {}, d_input[kPolicySquareIn] = {};
                (to ? model_.to2 : model_.from2)
                    .backward(s.hidden, d_value, g[to ? kTo2W : kFr2W].data(), g[to ? kTo2B : kFr2B].data(), d_hidden);
                for (int i = 0; i < kPolicySquareHidden; ++i)
                    if (!(s.hidden[i] > R(0))) d_hidden[i] = R(0);
                (to ? model_.to1 : model_.from1)
                    .backward(s.input, d_hidden, g[to ? kTo1W : kFr1W].data(), g[to ? kTo1B : kFr1B].data(), d_input);
                for (int i = 0; i < kPolicyEmbed; ++i) embed_grad[i] += d_input[i];
            }
        });
        pool_.run(type_keys_.size(), [&](int thread, std::size_t begin, std::size_t end) {
            auto& g = thread_grads_[static_cast<std::size_t>(thread)];
            for (std::size_t i = begin; i < end; ++i) {
                const TypeState& s = type_states_[i];
                R d_embed[kPolicyEmbed], d_hidden[kPolicyTypeHidden] = {};
                for (int k = 0; k < kPolicyEmbed; ++k) {
                    R sum = 0;
                    for (int n = 0; n < threads; ++n)
                        sum += embed_grads[static_cast<std::size_t>(n)][i * kPolicyEmbed + k];
                    d_embed[k] = s.embed[k] > R(0) ? sum : R(0);
                }
                model_.type2.backward(s.hidden, d_embed, g[kT2W].data(), g[kT2B].data(), d_hidden);
                for (int k = 0; k < kPolicyTypeHidden; ++k)
                    if (!(s.hidden[k] > R(0))) d_hidden[k] = R(0);
                const auto& description =
                    data.tables[type_keys_[i].first]->type_desc[static_cast<std::size_t>(type_keys_[i].second)];
                R x[kTypeDim];
                for (int k = 0; k < kTypeDim; ++k) x[k] = static_cast<R>(description[static_cast<std::size_t>(k)]);
                model_.type1.backward(x, d_hidden, g[kT1W].data(), g[kT1B].data(), nullptr);
            }
        });
    }

    PolicyModel<R>& model_;
    Pool& pool_;
    std::vector<std::size_t> start_;
    std::vector<MoveFeatures> features_;
    std::vector<MoveRows> move_rows_;
    std::vector<Row> rows_;
    std::vector<std::pair<uint32_t, int>> type_keys_;
    std::vector<TypeState> type_states_;
    std::vector<RowState> row_states_;
    std::vector<std::vector<std::vector<R>>> thread_grads_;
    std::vector<std::vector<R>> row_grads_;
};

} // namespace gnn
