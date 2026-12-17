#pragma once
// Das Fokus-Netz (Policy-Netz): Welche Zuege lohnt es sich zuerst - oder
// ueberhaupt - anzusehen? Die Suche sortiert damit und kuerzt gezielter. Bei
// Spielen mit ueber hundert moeglichen Zuegen bleibt sie sonst sehr flach.
//
// Wie beim Bewertungsnetz kommen die Gewichte aus den REGELN, deshalb
// funktioniert es auch in Spielen, die es nie gesehen hat:
//
//   Typ-Beschreibung --TypNetz--> te (12)
//   [te, Zielfeld]   --ZielNetz-->  Tabelle H_nach[Typ][Feld]  (kHidden)
//   [te, Startfeld]  --StartNetz--> Tabelle H_von[Typ][Feld]   (kHidden)
//   te(geschlagen)   --> Tabelle H_schlag[Typ]        (kHidden)
//
//   Wert eines Zuges = aus . relu(H_nach + H_von + H_schlag + W * m + b) + l . m
//
// m sind Merkmale des Zuges in dieser Stellung (Schlag, Zielfeld bedroht oder
// gedeckt, Schachgebot, Drohung, Flucht ...). Pro Spiel werden die Tabellen
// einmal berechnet; je Zug bleiben ein paar Vektoradditionen.

#include <cstdint>
#include <string>
#include <vector>

#include "encoding.h"
#include "model.h"
#include "tactics.h"

namespace gnn {

constexpr int kMoveDim = 28;                    // Merkmale m je Zug
constexpr int kPolicyEmbed = 12, kPolicyTypeHidden = 32, kPolicyHidden = 16;
constexpr int kPolicySquareIn = kPolicyEmbed + kSquareDim;
constexpr int kPolicySquareHidden = 24;

struct MoveFeatures {
    int type = 0;        // Typ der ziehenden Figur
    int from_view = 0;   // Startfeld aus Sicht des Besitzers
    int to_view = 0;     // Zielfeld aus Sicht des Besitzers
    int moved = 0;       // hatte sie schon gezogen (nur wenn es Regeln aendert)
    int victim = -1;     // geschlagener Typ oder -1
    float m[kMoveDim] = {};
};

// Alles, was fuer alle Zuege einer Stellung gleich ist.
struct MoveContext {
    PieceList pieces;
    AttackMap attacks;
    int own_king = -1, enemy_king = -1; // ein Koenigsfeld je Seite (fuer Abstaende)
    float enemy_share = 0;              // wie viele gegnerische Figuren noch da sind
    // pieces_ready: `pieces` gehoert schon zu dieser Stellung
    void build(const VariantTables& t, const vmg::Position& p, bool pieces_ready = false);
};

void move_features(const VariantTables& t, const vmg::Position& p, const MoveContext& context, const vmg::Move& move,
                   MoveFeatures& out);

template <class R>
struct PolicyModel {
    Dense<R> type1, type2, to1, to2, from1, from2, capture_table, dynamic, output;
    Dense<R> linear; // Merkmale direkt in den Wert (lernt die Faustregeln sofort)

    void create(uint64_t seed) {
        std::mt19937_64 rng(seed);
        type1.create(kTypeDim, kPolicyTypeHidden, rng, 1.4);
        type2.create(kPolicyTypeHidden, kPolicyEmbed, rng, 1.4);
        to1.create(kPolicySquareIn, kPolicySquareHidden, rng, 1.4);
        to2.create(kPolicySquareHidden, kPolicyHidden, rng, 0.4);
        from1.create(kPolicySquareIn, kPolicySquareHidden, rng, 1.4);
        from2.create(kPolicySquareHidden, kPolicyHidden, rng, 0.4);
        capture_table.create(kPolicyEmbed, kPolicyHidden, rng, 0.6);
        dynamic.create(kMoveDim, kPolicyHidden, rng, 1.0);
        output.create(kPolicyHidden, 1, rng, 0.5);
        linear.create(kMoveDim, 1, rng, 0.05);
        for (R& value : dynamic.b) value = R(0.1);
    }
    std::vector<std::vector<R>*> parameters() {
        std::vector<std::vector<R>*> list;
        for (Dense<R>* d : {&type1, &type2, &to1, &to2, &from1, &from2, &capture_table, &dynamic, &output, &linear}) {
            list.push_back(&d->w);
            list.push_back(&d->b);
        }
        return list;
    }
    void type_embedding(const float* description, R* hidden, R* embed) const {
        R x[kTypeDim];
        for (int i = 0; i < kTypeDim; ++i) x[i] = static_cast<R>(description[i]);
        type1.forward(x, hidden);
        relu_inplace(hidden, kPolicyTypeHidden);
        type2.forward(hidden, embed);
        relu_inplace(embed, kPolicyEmbed);
    }
    // Zeile einer Feldtabelle (erste Schicht mit ReLU, zweite linear)
    static void square_row_forward(const Dense<R>& first, const Dense<R>& second, const R* x, R* hidden, R* row) {
        first.forward(x, hidden);
        relu_inplace(hidden, kPolicySquareHidden);
        second.forward(hidden, row);
    }
    bool save(const std::string& path);
    bool load(const std::string& path);
};

// Die fuer EIN Spiel ausgerechneten Tabellen.
class PolicyTables {
public:
    PolicyTables(const VariantTables& tables, const PolicyModel<float>& model);
    // Wert (Logit) jedes Zuges; `out` hat Platz fuer `count` Zahlen.
    void score(const vmg::Position& p, const MoveContext& context, const vmg::Move* moves, int count,
               float* out) const;
    float score_features(const MoveFeatures& f) const;
    const VariantTables& tables() const { return t_; }

private:
    std::size_t square_row(int type, int view_square, int moved) const {
        return static_cast<std::size_t>(((type * t_.squares + view_square) * 2 + moved) * kPolicyHidden);
    }
    const VariantTables& t_;
    const PolicyModel<float>& model_;
    std::vector<float> to_rows_, from_rows_, capture_rows_; // capture_rows_[types] = "kein Schlag" (Nullen)
    std::vector<float> columns_;                            // dynamic.w spaltenweise
};

} // namespace gnn
