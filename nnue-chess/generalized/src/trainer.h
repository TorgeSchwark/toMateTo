#pragma once
// Minibatch-Rechnung fuer RuleNNUE: vorwaerts, rueckwaerts, Datensatz.
//
// Der Trick, der das Training bezahlbar macht: jede Tabellenzeile (Variante,
// Typ, Feld bzw. Koenigsabstand), die in einem Batch vorkommt, wird nur
// EINMAL berechnet. Die Gradienten aller Stellungen werden je Zeile
// gesammelt und dann einmal durch die Kodierer zurueckgereicht. Deshalb
// bestehen die Batches aus wenigen Varianten mit vielen Stellungen.

#include <algorithm>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

#include "encoding.h"
#include "model.h"

namespace gnn {

struct Sample {
    uint32_t variant = 0;    // Index in Dataset::tables
    int16_t score = 0;       // Suchwert (cp), Seite am Zug
    uint8_t result = 1;      // 0 verloren, 1 remis, 2 gewonnen (Seite am Zug)
    float hand_logit = 0.0f; // Handbewertung / 400
    float globals[kGlobalDim] = {};
    uint64_t first = 0;      // erste Figur in Dataset::features
    uint16_t count = 0;
};

struct Dataset {
    std::vector<std::unique_ptr<VariantTables>> tables;
    std::vector<uint64_t> seeds; // je Variante
    std::vector<PieceFeature> features;
    std::vector<Sample> samples;

    void add(uint32_t variant, const vmg::Position& p, int score, int result);
};

inline void Dataset::add(uint32_t variant, const vmg::Position& p, int score, int result) {
    const VariantTables& t = *tables[variant];
    std::vector<PieceFeature> pieces;
    Sample s;
    extract_features(t, p, pieces, s.globals);
    s.variant = variant;
    s.score = static_cast<int16_t>(std::clamp(score, -30000, 30000));
    s.result = static_cast<uint8_t>(result);
    s.hand_logit = handcrafted_eval(t, p) / kCentipawnsPerLogit;
    s.first = features.size();
    s.count = static_cast<uint16_t>(pieces.size());
    features.insert(features.end(), pieces.begin(), pieces.end());
    samples.push_back(s);
}

// Einfacher dauerhafter Thread-Pool.
class Pool {
public:
    explicit Pool(int threads) : count_(std::max(1, threads)) {
        for (int i = 1; i < count_; ++i) workers_.emplace_back([this, i] { loop(i); });
    }
    ~Pool() {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            quit_ = true;
        }
        wake_.notify_all();
        for (auto& w : workers_) w.join();
    }
    int size() const { return count_; }
    // work(thread, begin, end) ueber [0, items) verteilt
    void run(std::size_t items, const std::function<void(int, std::size_t, std::size_t)>& work) {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            work_ = &work;
            items_ = items;
            pending_ = count_ - 1;
            ++generation_;
        }
        wake_.notify_all();
        part(0, work, items);
        std::unique_lock<std::mutex> lock(mutex_);
        done_.wait(lock, [this] { return pending_ == 0; });
    }

private:
    void part(int thread, const std::function<void(int, std::size_t, std::size_t)>& work, std::size_t items) {
        const std::size_t begin = items * static_cast<std::size_t>(thread) / static_cast<std::size_t>(count_);
        const std::size_t end = items * static_cast<std::size_t>(thread + 1) / static_cast<std::size_t>(count_);
        if (begin < end) work(thread, begin, end);
    }
    void loop(int thread) {
        uint64_t seen = 0;
        for (;;) {
            const std::function<void(int, std::size_t, std::size_t)>* work;
            std::size_t items;
            {
                std::unique_lock<std::mutex> lock(mutex_);
                wake_.wait(lock, [&] { return quit_ || generation_ != seen; });
                if (quit_) return;
                seen = generation_;
                work = work_;
                items = items_;
            }
            part(thread, *work, items);
            std::lock_guard<std::mutex> lock(mutex_);
            if (--pending_ == 0) done_.notify_one();
        }
    }

    int count_;
    std::vector<std::thread> workers_;
    std::mutex mutex_;
    std::condition_variable wake_, done_;
    const std::function<void(int, std::size_t, std::size_t)>* work_ = nullptr;
    std::size_t items_ = 0;
    int pending_ = 0;
    uint64_t generation_ = 0;
    bool quit_ = false;
};

// Parameter-Reihenfolge wie Model::parameters()
enum ParameterIndex {
    kType1W, kType1B, kType2W, kType2B, kPiece1W, kPiece1B, kPiece2W, kPiece2B,
    kRel1W, kRel1B, kRel2W, kRel2B, kHead1W, kHead1B, kHead2W, kHead2B, kHead3W, kHead3B, kAccBiasP,
    kParameterTensors
};

template <class R>
using Gradients = std::vector<std::vector<R>>;

template <class R>
Gradients<R> zero_gradients(Model<R>& model) {
    Gradients<R> g;
    for (std::vector<R>* p : model.parameters()) g.emplace_back(p->size(), R(0));
    return g;
}

struct BatchResult {
    double loss = 0;        // Summe (p - Ziel)^2
    double result_loss = 0; // Summe (p - Partieergebnis)^2
};

template <class R>
class BatchRunner {
public:
    BatchRunner(Model<R>& model, Pool& pool) : model_(model), pool_(pool) {}

    // lambda: Anteil des Suchwerts im Ziel (Rest: Partieergebnis).
    // gradient != nullptr: Gradient des MITTLEREN Fehlers wird dorthin geschrieben.
    // outputs != nullptr: Ausgabe-Logit je Stellung.
    BatchResult run(const Dataset& data, const std::vector<uint32_t>& batch, double lambda, Gradients<R>* gradient,
                    std::vector<R>* outputs = nullptr) {
        collect(data, batch);
        forward_types(data);
        forward_rows(data);

        const int threads = pool_.size();
        if (gradient) {
            if (static_cast<int>(thread_grads_.size()) != threads)
                thread_grads_.assign(static_cast<std::size_t>(threads), zero_gradients(model_));
            for (auto& g : thread_grads_)
                for (auto& tensor : g) std::fill(tensor.begin(), tensor.end(), R(0));
            thread_row_grads_.resize(static_cast<std::size_t>(threads));
            for (auto& r : thread_row_grads_) r.assign(rows_.size() * kRow, R(0));
        }
        if (outputs) outputs->assign(batch.size(), R(0));
        std::vector<BatchResult> partial(static_cast<std::size_t>(threads));

        pool_.run(batch.size(), [&](int thread, std::size_t begin, std::size_t end) {
            typename Model<R>::HeadState state;
            for (std::size_t n = begin; n < end; ++n) {
                const Sample& s = data.samples[batch[n]];
                R acc[2][kRow] = {};
                const uint32_t* index = &sample_rows_[sample_start_[n]];
                const uint32_t* const index_end = &sample_rows_[sample_start_[n + 1]];
                for (const uint32_t* i = index; i != index_end; ++i) {
                    const R* row = &row_values_[(*i >> 1) * kRow];
                    R* target = acc[*i & 1];
                    for (int k = 0; k < kRow; ++k) target[k] += row[k];
                }
                const R prior = model_.residual ? static_cast<R>(s.hand_logit) : R(0);
                const R out = model_.head_forward(acc[0], acc[1], s.globals, prior, state);
                if (outputs) (*outputs)[n] = out;

                const double p = 1.0 / (1.0 + std::exp(-static_cast<double>(out)));
                const double result = s.result / 2.0;
                const double searched = 1.0 / (1.0 + std::exp(-s.score / static_cast<double>(kCentipawnsPerLogit)));
                const double target = lambda * searched + (1.0 - lambda) * result;
                partial[static_cast<std::size_t>(thread)].loss += (p - target) * (p - target);
                partial[static_cast<std::size_t>(thread)].result_loss += (p - result) * (p - result);
                if (!gradient) continue;

                Gradients<R>& g = thread_grads_[static_cast<std::size_t>(thread)];
                const R d_out = static_cast<R>(2.0 * (p - target) * p * (1.0 - p) / static_cast<double>(batch.size()));
                R d_act2[kHead2] = {}, d_pre2[kHead2], d_act1[kHead1] = {}, d_pre1[kHead1], d_x[kHeadIn] = {};
                model_.head3.backward(state.act2, &d_out, g[kHead3W].data(), g[kHead3B].data(), d_act2);
                for (int i = 0; i < kHead2; ++i) d_pre2[i] = state.pre2[i] > 0 ? d_act2[i] : R(0);
                model_.head2.backward(state.act1, d_pre2, g[kHead2W].data(), g[kHead2B].data(), d_act1);
                for (int i = 0; i < kHead1; ++i)
                    d_pre1[i] = (state.pre1[i] > 0 && state.pre1[i] < 1) ? d_act1[i] : R(0);
                model_.head1.backward(state.x, d_pre1, g[kHead1W].data(), g[kHead1B].data(), d_x);

                R d_acc[2][kRow];
                for (int side = 0; side < 2; ++side) {
                    for (int i = 0; i < kAcc; ++i) {
                        const R shifted = acc[side][i] + model_.acc_bias[static_cast<std::size_t>(i)];
                        const R d = (shifted > 0 && shifted < 1) ? d_x[side * kAcc + i] : R(0);
                        d_acc[side][i] = d;
                        g[kAccBiasP][static_cast<std::size_t>(i)] += d;
                    }
                    d_acc[side][kAcc] = side == 0 ? d_out : -d_out;
                }
                R* row_grads = thread_row_grads_[static_cast<std::size_t>(thread)].data();
                for (const uint32_t* i = index; i != index_end; ++i) {
                    R* target_row = &row_grads[(*i >> 1) * kRow];
                    const R* d = d_acc[*i & 1];
                    for (int k = 0; k < kRow; ++k) target_row[k] += d[k];
                }
            }
        });

        BatchResult total;
        for (const BatchResult& r : partial) {
            total.loss += r.loss;
            total.result_loss += r.result_loss;
        }
        if (gradient) {
            backward_encoders(data);
            for (auto& tensor : *gradient) std::fill(tensor.begin(), tensor.end(), R(0));
            for (const auto& g : thread_grads_)
                for (std::size_t t = 0; t < g.size(); ++t)
                    for (std::size_t i = 0; i < g[t].size(); ++i) (*gradient)[t][i] += g[t][i];
        }
        return total;
    }

private:
    struct RowKey {
        uint32_t type_state;
        uint32_t variant;
        uint16_t position; // Feld oder Abstand
        uint8_t type;
        uint8_t kind;      // 0/1: Feldzeile (moved), 2/3: Koenigszeile (Beziehung)
    };
    struct Slot {
        uint32_t variant;
        uint32_t first_type_state;
        std::vector<int32_t> piece, relation;
    };

    void collect(const Dataset& data, const std::vector<uint32_t>& batch) {
        rows_.clear();
        sample_rows_.clear();
        sample_start_.assign(1, 0);
        slot_of_.clear();
        slot_count_ = 0;
        type_keys_.clear();
        for (uint32_t index : batch) {
            const Sample& s = data.samples[index];
            const VariantTables& t = *data.tables[s.variant];
            auto found = slot_of_.find(s.variant);
            if (found == slot_of_.end()) {
                if (slot_count_ == slots_.size()) slots_.emplace_back();
                Slot& slot = slots_[slot_count_];
                slot.variant = s.variant;
                slot.first_type_state = static_cast<uint32_t>(type_keys_.size());
                slot.piece.assign(static_cast<std::size_t>(t.types * t.squares * 2), -1);
                slot.relation.assign(static_cast<std::size_t>(t.types * t.offsets * 2), -1);
                for (int type = 0; type < t.types; ++type) type_keys_.push_back({s.variant, type});
                found = slot_of_.emplace(s.variant, slot_count_++).first;
            }
            Slot& slot = slots_[found->second];
            auto use = [&](std::vector<int32_t>& table, std::size_t at, int type, int position, int kind, int side) {
                if (table[at] < 0) {
                    table[at] = static_cast<int32_t>(rows_.size());
                    rows_.push_back({slot.first_type_state + static_cast<uint32_t>(type), s.variant,
                                     static_cast<uint16_t>(position), static_cast<uint8_t>(type),
                                     static_cast<uint8_t>(kind)});
                }
                sample_rows_.push_back(static_cast<uint32_t>(table[at]) * 2 + static_cast<uint32_t>(side));
            };
            for (uint64_t f = s.first; f < s.first + s.count; ++f) {
                const PieceFeature& p = data.features[f];
                use(slot.piece, static_cast<std::size_t>((p.type * t.squares + p.square) * 2 + p.moved), p.type,
                    p.square, p.moved, p.side);
                if (p.enemy_king >= 0)
                    use(slot.relation, static_cast<std::size_t>((p.type * t.offsets + p.enemy_king) * 2 + kEnemyKing),
                        p.type, p.enemy_king, 2 + kEnemyKing, p.side);
                if (p.own_king >= 0)
                    use(slot.relation, static_cast<std::size_t>((p.type * t.offsets + p.own_king) * 2 + kOwnKing),
                        p.type, p.own_king, 2 + kOwnKing, p.side);
            }
            sample_start_.push_back(sample_rows_.size());
        }
    }

    void forward_types(const Dataset& data) {
        type_states_.resize(type_keys_.size());
        pool_.run(type_keys_.size(), [&](int, std::size_t begin, std::size_t end) {
            for (std::size_t i = begin; i < end; ++i)
                model_.type_forward(
                    data.tables[type_keys_[i].first]->type_desc[static_cast<std::size_t>(type_keys_[i].second)].data(),
                    type_states_[i]);
        });
    }

    static constexpr int kMaxInput = kTypeEmbed + (kSquareDim > kRelDim ? kSquareDim : kRelDim);
    static constexpr int kMaxHidden = kPieceHidden > kRelHidden ? kPieceHidden : kRelHidden;

    void forward_rows(const Dataset& data) {
        row_inputs_.resize(rows_.size() * kMaxInput);
        row_hidden_.resize(rows_.size() * kMaxHidden);
        row_values_.resize(rows_.size() * kRow);
        pool_.run(rows_.size(), [&](int, std::size_t begin, std::size_t end) {
            float extra[kMaxInput];
            for (std::size_t r = begin; r < end; ++r) {
                const RowKey& key = rows_[r];
                const VariantTables& t = *data.tables[key.variant];
                R* x = &row_inputs_[r * kMaxInput];
                const bool piece = key.kind < 2;
                if (piece) {
                    t.square_features(key.type, key.position, key.kind != 0, extra);
                } else {
                    const int columns = 2 * t.width - 1;
                    t.relation_features(key.type, key.position % columns - (t.width - 1),
                                        key.position / columns - (t.height - 1), key.kind - 2, extra);
                }
                Model<R>::row_input(type_states_[key.type_state].embed, extra, piece ? kSquareDim : kRelDim, x);
                Model<R>::row_forward(piece ? model_.piece1 : model_.rel1, piece ? model_.piece2 : model_.rel2, x,
                                      &row_hidden_[r * kMaxHidden], &row_values_[r * kRow]);
            }
        });
    }

    void backward_encoders(const Dataset& data) {
        const int threads = pool_.size();
        std::vector<std::vector<R>> embed_grads(static_cast<std::size_t>(threads),
                                                std::vector<R>(type_keys_.size() * kTypeEmbed, R(0)));
        pool_.run(rows_.size(), [&](int thread, std::size_t begin, std::size_t end) {
            Gradients<R>& g = thread_grads_[static_cast<std::size_t>(thread)];
            for (std::size_t r = begin; r < end; ++r) {
                R d_row[kRow];
                bool any = false;
                for (int k = 0; k < kRow; ++k) {
                    R sum = 0;
                    for (int n = 0; n < threads; ++n)
                        sum += thread_row_grads_[static_cast<std::size_t>(n)][r * kRow + k];
                    d_row[k] = sum;
                    any = any || sum != R(0);
                }
                if (!any) continue;
                const RowKey& key = rows_[r];
                const bool piece = key.kind < 2;
                const Dense<R>& first = piece ? model_.piece1 : model_.rel1;
                const Dense<R>& second = piece ? model_.piece2 : model_.rel2;
                const R* hidden = &row_hidden_[r * kMaxHidden];
                R d_hidden[kMaxHidden] = {}, d_pre[kMaxHidden], d_x[kMaxInput] = {};
                second.backward(hidden, d_row, g[piece ? kPiece2W : kRel2W].data(),
                                g[piece ? kPiece2B : kRel2B].data(), d_hidden);
                for (int i = 0; i < first.out; ++i) d_pre[i] = hidden[i] > 0 ? d_hidden[i] : R(0);
                first.backward(&row_inputs_[r * kMaxInput], d_pre, g[piece ? kPiece1W : kRel1W].data(),
                               g[piece ? kPiece1B : kRel1B].data(), d_x);
                R* target = &embed_grads[static_cast<std::size_t>(thread)][key.type_state * kTypeEmbed];
                for (int i = 0; i < kTypeEmbed; ++i) target[i] += d_x[i];
            }
        });
        pool_.run(type_keys_.size(), [&](int thread, std::size_t begin, std::size_t end) {
            Gradients<R>& g = thread_grads_[static_cast<std::size_t>(thread)];
            for (std::size_t i = begin; i < end; ++i) {
                const typename Model<R>::TypeState& s = type_states_[i];
                R d_embed[kTypeEmbed], d_hidden[kTypeHidden] = {}, d_pre[kTypeHidden];
                for (int k = 0; k < kTypeEmbed; ++k) {
                    R sum = 0;
                    for (int n = 0; n < threads; ++n) sum += embed_grads[static_cast<std::size_t>(n)][i * kTypeEmbed + k];
                    d_embed[k] = s.embed[k] > 0 ? sum : R(0);
                }
                model_.type2.backward(s.hidden, d_embed, g[kType2W].data(), g[kType2B].data(), d_hidden);
                for (int k = 0; k < kTypeHidden; ++k) d_pre[k] = s.hidden[k] > 0 ? d_hidden[k] : R(0);
                const auto& description =
                    data.tables[type_keys_[i].first]->type_desc[static_cast<std::size_t>(type_keys_[i].second)];
                R x[kTypeDim];
                for (int k = 0; k < kTypeDim; ++k) x[k] = static_cast<R>(description[static_cast<std::size_t>(k)]);
                model_.type1.backward(x, d_pre, g[kType1W].data(), g[kType1B].data(), nullptr);
            }
        });
    }

    Model<R>& model_;
    Pool& pool_;
    std::vector<RowKey> rows_;
    std::vector<uint32_t> sample_rows_;  // Zeile * 2 + Seite
    std::vector<std::size_t> sample_start_;
    std::unordered_map<uint32_t, std::size_t> slot_of_;
    std::vector<Slot> slots_;
    std::size_t slot_count_ = 0;
    std::vector<std::pair<uint32_t, int>> type_keys_;
    std::vector<typename Model<R>::TypeState> type_states_;
    std::vector<R> row_inputs_, row_hidden_, row_values_;
    std::vector<Gradients<R>> thread_grads_;
    std::vector<std::vector<R>> thread_row_grads_;
};

} // namespace gnn
