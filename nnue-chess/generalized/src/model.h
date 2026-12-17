#pragma once
// RuleNNUE: ein NNUE, dessen Gewichtstabelle aus den Spielregeln ERZEUGT wird.
//
//   Typ-Beschreibung --TypNetz--> te (48)
//   [te, Feld]       --FigurNetz--> Zeile  (64 Merkmale + 1 Materialwert)
//   [te, Koenigsabstand] --KoenigsNetz--> Zeile (64 + 1)
//
//   acc[Seite] = Summe der Zeilen aller Figuren dieser Seite
//   Bewertung  = Kopf([crelu(acc[am Zug]), crelu(acc[Gegner]), Brett])
//                + Material[am Zug] - Material[Gegner]
//                (+ Handbewertung/400, wenn "residual")
//
// Fuer ein gegebenes Spiel lassen sich alle Zeilen einmal ausrechnen (wie die
// Feature-Transformer-Tabelle eines normalen NNUE); die Suche addiert danach
// nur noch Zeilen. Die Ausgabe ist ein Logit: Gewinnchance = sigmoid(x),
// Centibauern = 400 * x.

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <random>
#include <string>
#include <vector>

#include "encoding.h"

namespace gnn {

constexpr int kAcc = 64;
constexpr int kRow = kAcc + 1; // die letzte Zahl ist der Materialpfad
constexpr int kTypeHidden = 96, kTypeEmbed = 48, kPieceHidden = 96, kRelHidden = 48;
constexpr int kHead1 = 64, kHead2 = 32;
constexpr int kHeadIn = 2 * kAcc + kGlobalDim;
constexpr float kCentipawnsPerLogit = 400.0f;

template <class R>
struct Dense {
    int in = 0, out = 0;
    std::vector<R> w, b; // w[ausgang * in + eingang]

    void create(int inputs, int outputs, std::mt19937_64& rng, double scale) {
        in = inputs;
        out = outputs;
        w.resize(static_cast<std::size_t>(in * out));
        b.assign(static_cast<std::size_t>(out), R(0));
        std::normal_distribution<double> normal(0.0, scale / std::sqrt(static_cast<double>(in)));
        for (R& value : w) value = static_cast<R>(normal(rng));
    }

    void forward(const R* x, R* y) const {
        const R* row = w.data();
        for (int o = 0; o < out; ++o, row += in) {
            R sum = b[static_cast<std::size_t>(o)];
            for (int i = 0; i < in; ++i) sum += row[i] * x[i];
            y[o] = sum;
        }
    }

    // Addiert die Gradienten zu gw/gb und (falls dx) dx += W^T * dy.
    void backward(const R* x, const R* dy, R* gw, R* gb, R* dx) const {
        const R* row = w.data();
        for (int o = 0; o < out; ++o, row += in, gw += in) {
            const R d = dy[o];
            if (d == R(0)) continue;
            gb[o] += d;
            for (int i = 0; i < in; ++i) gw[i] += d * x[i];
            if (dx)
                for (int i = 0; i < in; ++i) dx[i] += d * row[i];
        }
    }
};

// Liest eine erste Schicht mit nur kTypeDimBase Eingaengen: die neuen
// bekommen Gewicht 0, das Netz rechnet also wie vorher.
template <class R>
inline bool read_widened(std::FILE* f, Dense<R>& layer) {
    std::vector<float> row(kTypeDimBase);
    std::fill(layer.w.begin(), layer.w.end(), R(0));
    for (int o = 0; o < layer.out; ++o) {
        if (std::fread(row.data(), sizeof(float), row.size(), f) != row.size()) return false;
        for (int i = 0; i < kTypeDimBase; ++i) layer.w[static_cast<std::size_t>(o * layer.in + i)] = row[static_cast<std::size_t>(i)];
    }
    return true;
}

template <class R>
inline void relu_inplace(R* x, int n) {
    for (int i = 0; i < n; ++i) x[i] = std::max(x[i], R(0));
}
template <class R>
inline R crelu(R x) {
    return std::min(std::max(x, R(0)), R(1));
}

template <class R>
struct Model {
    // Reihenfolge ist auch die der Parameterliste (Optimierer, Datei).
    Dense<R> type1, type2, piece1, piece2, rel1, rel2, head1, head2, head3;
    std::vector<R> acc_bias;
    bool residual = true;

    void create(uint64_t seed) {
        std::mt19937_64 rng(seed);
        type1.create(kTypeDim, kTypeHidden, rng, 1.4);
        type2.create(kTypeHidden, kTypeEmbed, rng, 1.4);
        piece1.create(kTypeEmbed + kSquareDim, kPieceHidden, rng, 1.4);
        piece2.create(kPieceHidden, kRow, rng, 0.25);
        rel1.create(kTypeEmbed + kRelDim, kRelHidden, rng, 1.4);
        rel2.create(kRelHidden, kRow, rng, 0.12);
        head1.create(kHeadIn, kHead1, rng, 1.2);
        head2.create(kHead1, kHead2, rng, 1.4);
        head3.create(kHead2, 1, rng, 0.2); // Start nahe 0
        acc_bias.assign(kAcc, R(0.4));     // Akkumulator im linearen Bereich
    }

    std::vector<std::vector<R>*> parameters() {
        std::vector<std::vector<R>*> list;
        for (Dense<R>* d : {&type1, &type2, &piece1, &piece2, &rel1, &rel2, &head1, &head2, &head3}) {
            list.push_back(&d->w);
            list.push_back(&d->b);
        }
        list.push_back(&acc_bias);
        return list;
    }

    // ---- Kodierer: aus Regeln werden Tabellenzeilen ----
    struct TypeState {
        R hidden[kTypeHidden];
        R embed[kTypeEmbed];
    };
    void type_forward(const float* description, TypeState& s) const {
        R x[kTypeDim];
        for (int i = 0; i < kTypeDim; ++i) x[i] = static_cast<R>(description[i]);
        type1.forward(x, s.hidden);
        relu_inplace(s.hidden, kTypeHidden);
        type2.forward(s.hidden, s.embed);
        relu_inplace(s.embed, kTypeEmbed);
    }

    // Eingabe eines Zeilen-Netzes: [te, Zusatzmerkmale]
    static void row_input(const R* embed, const float* extra, int extra_count, R* x) {
        for (int i = 0; i < kTypeEmbed; ++i) x[i] = embed[i];
        for (int i = 0; i < extra_count; ++i) x[kTypeEmbed + i] = static_cast<R>(extra[i]);
    }
    static void row_forward(const Dense<R>& first, const Dense<R>& second, const R* x, R* hidden, R* row) {
        first.forward(x, hidden);
        relu_inplace(hidden, first.out);
        second.forward(hidden, row);
    }

    // ---- Kopf: von den Akkumulatoren zur Bewertung ----
    struct HeadState {
        R x[kHeadIn];
        R pre1[kHead1], act1[kHead1];
        R pre2[kHead2], act2[kHead2];
        R out;
    };
    // acc[0], acc[1]: Summen der Zeilen (Seite am Zug, Gegner), je kRow Werte
    R head_forward(const R* acc_us, const R* acc_them, const float* globals, R prior, HeadState& s) const {
        for (int i = 0; i < kAcc; ++i) {
            s.x[i] = crelu(acc_us[i] + acc_bias[static_cast<std::size_t>(i)]);
            s.x[kAcc + i] = crelu(acc_them[i] + acc_bias[static_cast<std::size_t>(i)]);
        }
        for (int i = 0; i < kGlobalDim; ++i) s.x[2 * kAcc + i] = static_cast<R>(globals[i]);
        head1.forward(s.x, s.pre1);
        for (int i = 0; i < kHead1; ++i) s.act1[i] = crelu(s.pre1[i]);
        head2.forward(s.act1, s.pre2);
        for (int i = 0; i < kHead2; ++i) s.act2[i] = std::max(s.pre2[i], R(0));
        head3.forward(s.act2, &s.out);
        s.out += acc_us[kAcc] - acc_them[kAcc] + prior;
        return s.out;
    }

    bool save(const std::string& path) {
        const std::string temporary = path + ".tmp";
        std::FILE* f = std::fopen(temporary.c_str(), "wb");
        if (!f) return false;
        const uint32_t header[6] = {0x314E4E47u /* "GNN1" */, kTypeDim, kSquareDim, kRelDim, kAcc, residual ? 1u : 0u};
        bool ok = std::fwrite(header, sizeof(header), 1, f) == 1;
        for (std::vector<R>* p : parameters()) {
            std::vector<float> values(p->begin(), p->end());
            ok = ok && std::fwrite(values.data(), sizeof(float), values.size(), f) == values.size();
        }
        ok = std::fclose(f) == 0 && ok;
        return ok && std::rename(temporary.c_str(), path.c_str()) == 0;
    }

    bool load(const std::string& path) {
        create(0); // legt alle Groessen fest
        std::FILE* f = std::fopen(path.c_str(), "rb");
        if (!f) return false;
        uint32_t header[6];
        bool ok = std::fread(header, sizeof(header), 1, f) == 1 && header[0] == 0x314E4E47u &&
                  (header[1] == kTypeDim || header[1] == kTypeDimBase) && header[2] == kSquareDim &&
                  header[3] == kRelDim && header[4] == kAcc;
        if (ok) residual = header[5] != 0;
        const bool older = ok && header[1] == kTypeDimBase; // ohne die Eingaben fuer erweiterte Regeln
        for (std::vector<R>* p : parameters()) {
            if (older && p == &type1.w) {
                ok = ok && read_widened(f, type1);
                continue;
            }
            std::vector<float> values(p->size());
            ok = ok && std::fread(values.data(), sizeof(float), values.size(), f) == values.size();
            if (ok) std::copy(values.begin(), values.end(), p->begin());
        }
        std::fclose(f);
        return ok;
    }
};

// Acht Zahlen auf einmal (AVX2 auf dem PC, zweimal NEON auf dem Pi) - die
// Vektorschreibweise des Compilers laeuft ueberall.
typedef float Float8 __attribute__((vector_size(32)));
constexpr int kLanes = 8;
constexpr int kRowStride = (kRow + kLanes - 1) / kLanes * kLanes; // Zeilen auf 8 aufgefuellt
static_assert(kHead1 % kLanes == 0 && kHead2 % kLanes == 0 && 2 * kAcc % kLanes == 0);

inline Float8 load8(const float* from) {
    Float8 v;
    std::memcpy(&v, from, sizeof(v));
    return v;
}
inline void store8(float* to, Float8 v) { std::memcpy(to, &v, sizeof(v)); }

// Die fuer EIN Spiel ausgerechneten Tabellenzeilen und die schnelle Bewertung.
class NetTables {
public:
    NetTables(const VariantTables& tables, const Model<float>& model) : t_(tables), model_(model) {
        const std::size_t piece_count = static_cast<std::size_t>(t_.types * t_.squares * 2);
        const std::size_t rel_count = static_cast<std::size_t>(t_.types * t_.offsets * 2);
        piece_rows_.assign(piece_count * kRowStride, 0.0f);
        rel_rows_.assign(rel_count * kRowStride, 0.0f);
        // Der Kopf spaltenweise: y += x[i] * Spalte i - ohne Quersummen, und
        // abgeschnittene Nullen (crelu) kosten nichts
        head1_columns_ = by_columns(model_.head1);
        head2_columns_ = by_columns(model_.head2);
        float x[kTypeEmbed + kSquareDim + kRelDim], hidden[kPieceHidden], extra[kSquareDim + kRelDim];
        for (int type = 0; type < t_.types; ++type) {
            Model<float>::TypeState state;
            model_.type_forward(t_.type_desc[static_cast<std::size_t>(type)].data(), state);
            for (int square = 0; square < t_.squares; ++square) {
                for (int moved = 0; moved < 2; ++moved) {
                    t_.square_features(type, square, moved != 0, extra);
                    Model<float>::row_input(state.embed, extra, kSquareDim, x);
                    Model<float>::row_forward(model_.piece1, model_.piece2, x, hidden,
                                              &piece_rows_[piece_index(type, square, moved) * kRowStride]);
                }
            }
            for (int dy = -(t_.height - 1); dy < t_.height; ++dy) {
                for (int dx = -(t_.width - 1); dx < t_.width; ++dx) {
                    for (int relation = 0; relation < 2; ++relation) {
                        t_.relation_features(type, dx, dy, relation, extra);
                        Model<float>::row_input(state.embed, extra, kRelDim, x);
                        Model<float>::row_forward(
                            model_.rel1, model_.rel2, x, hidden,
                            &rel_rows_[rel_index(type, t_.offset_index(dx, dy), relation) * kRowStride]);
                    }
                }
            }
        }
    }

    // Logit aus Sicht der Seite am Zug. `prior` = Handbewertung / 400 oder 0.
    float forward(const std::vector<PieceFeature>& pieces, const float* globals, float prior) const {
        // Erst die Zeilen aller Figuren einsammeln, dann spaltenweise addieren:
        // so bleibt jede Teilsumme in einem Register
        const float* rows[2][3 * vmg::kMaxSquares];
        int count[2] = {0, 0};
        for (const PieceFeature& f : pieces) {
            const float** list = rows[f.side];
            int& n = count[f.side];
            list[n++] = &piece_rows_[piece_index(f.type, f.square, f.moved) * kRowStride];
            if (f.enemy_king >= 0)
                list[n++] = &rel_rows_[rel_index(f.type, f.enemy_king, kEnemyKing) * kRowStride];
            if (f.own_king >= 0) list[n++] = &rel_rows_[rel_index(f.type, f.own_king, kOwnKing) * kRowStride];
        }
        float acc[2][kRowStride];
        for (int side = 0; side < 2; ++side)
            for (int at = 0; at < kRowStride; at += kLanes) {
                Float8 sum = {};
                for (int r = 0; r < count[side]; ++r) sum += load8(rows[side][r] + at);
                store8(&acc[side][at], sum);
            }
        return head(acc[0], acc[1], globals, prior);
    }

    const VariantTables& tables() const { return t_; }
    bool residual() const { return model_.residual; }

    // Zum Nachfuehren (search.h, NetEvaluator): die Zeilen einer Figur zu einem
    // Akkumulator addieren (sign +1) oder abziehen (-1), und der Rest des Netzes
    void add_piece(float* acc, const PieceFeature& f, float sign) const {
        const float* rows[3];
        int n = 0;
        rows[n++] = &piece_rows_[piece_index(f.type, f.square, f.moved) * kRowStride];
        if (f.enemy_king >= 0) rows[n++] = &rel_rows_[rel_index(f.type, f.enemy_king, kEnemyKing) * kRowStride];
        if (f.own_king >= 0) rows[n++] = &rel_rows_[rel_index(f.type, f.own_king, kOwnKing) * kRowStride];
        for (int at = 0; at < kRowStride; at += kLanes) {
            Float8 sum = load8(acc + at);
            for (int r = 0; r < n; ++r) sum += sign * load8(rows[r] + at);
            store8(acc + at, sum);
        }
    }
    float evaluate_accumulators(const float* us, const float* them, const float* globals, float prior) const {
        return head(us, them, globals, prior);
    }

private:
    std::size_t piece_index(int type, int square, int moved) const {
        return static_cast<std::size_t>((type * t_.squares + square) * 2 + moved);
    }
    std::size_t rel_index(int type, int offset, int relation) const {
        return static_cast<std::size_t>((type * t_.offsets + offset) * 2 + relation);
    }
    static std::vector<float> by_columns(const Dense<float>& layer) {
        std::vector<float> columns(layer.w.size());
        for (int o = 0; o < layer.out; ++o)
            for (int i = 0; i < layer.in; ++i)
                columns[static_cast<std::size_t>(i * layer.out + o)] = layer.w[static_cast<std::size_t>(o * layer.in + i)];
        return columns;
    }

    // y = b + W x; N Ausgaenge, W spaltenweise
    template <int N>
    static void columns_forward(const float* columns, const float* bias, const float* x, int inputs, float* y) {
        Float8 sum[N / kLanes];
        for (int o = 0; o < N / kLanes; ++o) sum[o] = load8(bias + o * kLanes);
        for (int i = 0; i < inputs; ++i) {
            if (x[i] == 0.0f) continue;
            const float* column = columns + i * N;
            for (int o = 0; o < N / kLanes; ++o) sum[o] += x[i] * load8(column + o * kLanes);
        }
        for (int o = 0; o < N / kLanes; ++o) store8(y + o * kLanes, sum[o]);
    }

    // Dasselbe wie Model::head_forward, nur schnell
    float head(const float* acc_us, const float* acc_them, const float* globals, float prior) const {
        float x[kHeadIn], first[kHead1], second[kHead2];
        for (int i = 0; i < kAcc; ++i) {
            x[i] = crelu(acc_us[i] + model_.acc_bias[static_cast<std::size_t>(i)]);
            x[kAcc + i] = crelu(acc_them[i] + model_.acc_bias[static_cast<std::size_t>(i)]);
        }
        for (int i = 0; i < kGlobalDim; ++i) x[2 * kAcc + i] = globals[i];
        columns_forward<kHead1>(head1_columns_.data(), model_.head1.b.data(), x, kHeadIn, first);
        for (float& value : first) value = crelu(value);
        columns_forward<kHead2>(head2_columns_.data(), model_.head2.b.data(), first, kHead1, second);
        float out = model_.head3.b[0];
        for (int i = 0; i < kHead2; ++i) out += model_.head3.w[static_cast<std::size_t>(i)] * std::max(second[i], 0.0f);
        return out + acc_us[kAcc] - acc_them[kAcc] + prior;
    }

    const VariantTables& t_;
    const Model<float>& model_;
    std::vector<float> piece_rows_, rel_rows_;
    std::vector<float> head1_columns_, head2_columns_;
};

} // namespace gnn
