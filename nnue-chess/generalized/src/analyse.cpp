#include "analyse.h"

#include <algorithm>
#include <cmath>
#include <cstdlib>

namespace gnn {

namespace {

bool is_mate(int score) { return std::abs(score) > kMate - 1000; }

} // namespace

Analysis analyse(Searcher& searcher, const VariantTables& tables, const vmg::Position& position,
                 const std::vector<uint64_t>& history, double seconds, int lines, int moves_per_line) {
    Analysis result;
    const int wanted = std::min<int>(lines, static_cast<int>(vmg::legal_moves(tables.v, position).size()));
    std::vector<vmg::Move> excluded;
    searcher.set_analysis(&excluded);
    int first_depth = 64;
    for (int k = 0; k < wanted; ++k) {
        Limits limits;
        limits.max_seconds = seconds * (k == 0 ? 0.45 : 0.4 / std::max(1, wanted - 1));
        limits.max_depth = first_depth;
        const SearchResult found = searcher.search(position, limits, history);
        result.nodes += found.nodes;
        if (!found.found) break;
        // Ein gefundenes Matt beendet die Suche frueh: dann rechnen die weiteren
        // Linien ganz normal auf Zeit, nicht nur bis zu dieser kleinen Tiefe
        if (k == 0) first_depth = is_mate(found.score) ? 64 : std::max(1, found.depth);
        result.lines.push_back({{found.best}, found.score, found.depth});
        excluded.push_back(found.best);
    }
    searcher.set_analysis(nullptr);
    std::stable_sort(result.lines.begin(), result.lines.end(),
                     [](const AnalysisLine& a, const AnalysisLine& b) { return a.score > b.score; });

    for (AnalysisLine& line : result.lines) {
        std::vector<uint64_t> seen = history;
        seen.push_back(position_hash(tables, position));
        vmg::Position at = vmg::apply_move(tables.v, position, line.moves.front());
        while (static_cast<int>(line.moves.size()) < moves_per_line) {
            Limits limits;
            limits.max_seconds = seconds * 0.15 / (2.0 * std::max(1, wanted));
            limits.max_depth = std::max(1, first_depth - static_cast<int>(line.moves.size()));
            const SearchResult reply = searcher.search(at, limits, seen);
            result.nodes += reply.nodes;
            if (!reply.found) break; // Partie dort zu Ende
            line.moves.push_back(reply.best);
            seen.push_back(position_hash(tables, at));
            at = vmg::apply_move(tables.v, at, reply.best);
        }
    }
    return result;
}

const AnalysisLine& pick_with_variety(const Analysis& analysis, int margin, std::mt19937_64& rng) {
    const AnalysisLine& best = analysis.lines.front();
    if (is_mate(best.score)) return best; // Matt spielen bzw. am laengsten wehren
    std::vector<double> weights;
    double sum = 0.0;
    for (const AnalysisLine& line : analysis.lines) {
        const int behind = best.score - line.score;
        const bool close = behind <= margin && !is_mate(line.score);
        weights.push_back(close ? std::exp(-behind / std::max(1.0, margin / 2.0)) : 0.0);
        sum += weights.back();
    }
    double pick = std::uniform_real_distribution<double>(0.0, sum)(rng);
    for (std::size_t i = 0; i < weights.size(); ++i) {
        pick -= weights[i];
        if (weights[i] > 0.0 && pick <= 0.0) return analysis.lines[i];
    }
    return best;
}

} // namespace gnn
