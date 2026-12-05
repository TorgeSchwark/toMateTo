#pragma once
// Die besten Zuege einer Stellung mit Folgezuegen (Analyse auf der Website) und
// eine Zugwahl mit wenig Zufall (Engine-Duelle).

#include <cstdint>
#include <random>
#include <vector>

#include "search.h"

namespace gnn {

struct AnalysisLine {
    std::vector<vmg::Move> moves; // der Zug und seine Folgezuege
    int score = 0;                 // Seite am Zug; Matt: +-(kMate - Halbzuege)
    int depth = 0;
};

struct Analysis {
    std::vector<AnalysisLine> lines; // beste zuerst
    uint64_t nodes = 0;
};

// Die `lines` besten Zuege mit insgesamt bis zu `moves_per_line` Zuegen: erst
// der beste, dann ohne ihn der zweitbeste und so weiter (bis zur selben Tiefe),
// danach die Folgezuege. Rechnet etwa `seconds` lang auf einem Kern.
Analysis analyse(Searcher& searcher, const VariantTables& tables, const vmg::Position& position,
                 const std::vector<uint64_t>& history, double seconds, int lines, int moves_per_line = 3);

// Einer der Zuege, die hoechstens `margin` Centibauern schlechter sind als der
// beste - der beste am haeufigsten. Ein gefundenes Matt wird immer gespielt.
// `analysis` darf nicht leer sein.
const AnalysisLine& pick_with_variety(const Analysis& analysis, int margin, std::mt19937_64& rng);

} // namespace gnn
