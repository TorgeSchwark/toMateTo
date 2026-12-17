#include "levels.h"

#include <algorithm>
#include <chrono>
#include <cmath>

namespace gnn {

namespace {

struct Style {
    int depth;       // so weit wird jeder einzelne Zug angesehen
    double warmth;   // Zufall in Centibauern (Softmax)
    int margin;      // Zuege, die mehr als so viel schlechter sind, kommen nicht in Frage
    uint64_t nodes;  // Deckel fuer die gesamte Wahl
};

// An den Massstaeben in README.md geeicht
constexpr Style kBeginner{1, 120.0, 250, 60'000};
constexpr Style kIntermediate{3, 25.0, 60, 150'000};
// Die Stufen dazwischen: flach und zufaellig bis tief und fast ohne Zufall
constexpr Style kRung1{1, 300.0, 600, 30'000};
constexpr Style kRung3{2, 60.0, 150, 100'000};
constexpr Style kRung5{4, 12.0, 40, 300'000};
constexpr Style kRung6{6, 3.0, 12, 800'000};
constexpr uint64_t kRung7Nodes = 150'000;     // l7: volle Suche, aber nur so viele Knoten
constexpr Style kVariety{2, 12.0, 20, 40'000}; // Eroeffnung der starken Stufe
constexpr int kVarietyPlies = 6;
constexpr int kVarietyMaxDepth = 24;
constexpr uint64_t kNoCap = ~uint64_t{0};

// false, wenn das Budget nicht einmal fuer alle Zuege reichte
bool soft_choice(Searcher& searcher, const VariantTables& tables, const vmg::Position& position,
                 const std::vector<uint64_t>& history, const Style& style, const Limits& limits,
                 std::mt19937_64& rng, SearchResult& result) {
    Limits capped = limits;
    capped.max_nodes = limits.max_nodes ? std::min(limits.max_nodes, style.nodes) : style.nodes;
    const std::size_t total = vmg::legal_moves(tables.v, position).size();
    const auto scored = searcher.score_moves(position, style.depth, history, capped);
    if (scored.empty() || scored.size() < total) return false;
    int best = scored.front().second;
    for (const auto& entry : scored) best = std::max(best, entry.second);
    std::vector<double> weight(scored.size(), 0.0);
    double sum = 0.0;
    for (std::size_t i = 0; i < scored.size(); ++i) {
        const int behind = best - scored[i].second;
        // ein sicheres Matt laesst keine Stufe aus
        const bool allowed = best > kMate - 1000 ? scored[i].second == best : behind <= style.margin;
        if (!allowed) continue;
        weight[i] = std::exp(-behind / style.warmth);
        sum += weight[i];
    }
    double pick = std::uniform_real_distribution<double>(0.0, sum)(rng);
    std::size_t chosen = 0;
    for (std::size_t i = 0; i < scored.size(); ++i) {
        if (weight[i] <= 0.0) continue;
        chosen = i;
        pick -= weight[i];
        if (pick <= 0.0) break;
    }
    result = {};
    result.found = true;
    result.best = scored[chosen].first;
    result.score = scored[chosen].second;
    result.depth = style.depth;
    result.nodes = searcher.searched_nodes();
    return true;
}

// Eroeffnung der starken Stufe: Abwechslung zwischen fast gleich guten Zuegen,
// aber so tief, wie die Bedenkzeit erlaubt (frueher fest Tiefe 2).
bool varied_opening(Searcher& searcher, const VariantTables& tables, const vmg::Position& position,
                    const std::vector<uint64_t>& history, const Limits& limits, std::mt19937_64& rng,
                    SearchResult& result) {
    const auto started = std::chrono::steady_clock::now();
    const auto elapsed = [&] {
        return std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
    };
    uint64_t used = 0;
    bool found = false;
    for (int depth = kVariety.depth; depth <= kVarietyMaxDepth; ++depth) {
        Limits rest = limits;
        if (limits.max_seconds > 0) rest.max_seconds = std::max(0.01, limits.max_seconds - elapsed());
        if (limits.max_nodes) {
            if (used >= limits.max_nodes) break;
            rest.max_nodes = limits.max_nodes - used;
        }
        const Style style{depth, kVariety.warmth, kVariety.margin, kNoCap};
        SearchResult deeper;
        if (!soft_choice(searcher, tables, position, history, style, rest, rng, deeper)) break;
        used += deeper.nodes;
        result = deeper;
        found = true;
        if (std::abs(result.score) > kMate - 1000) break;
        // die naechste Tiefe braucht ein Mehrfaches der Zeit
        if (limits.max_seconds > 0 ? elapsed() > limits.max_seconds * 0.3
                                   : used > (limits.max_nodes ? limits.max_nodes / 4 : kVariety.nodes))
            break;
    }
    if (found) result.nodes = used;
    return found && std::abs(result.score) < kMate - 1000;
}

} // namespace

bool parse_level(const std::string& text, Level& out) {
    if (text == "anfaenger") out = Level::Beginner;
    else if (text == "mittel") out = Level::Intermediate;
    else if (text == "stark" || text == "l8") out = Level::Strong;
    else if (text == "l1") out = Level::L1;
    else if (text == "l2") out = Level::Beginner;
    else if (text == "l3") out = Level::L3;
    else if (text == "l4") out = Level::Intermediate;
    else if (text == "l5") out = Level::L5;
    else if (text == "l6") out = Level::L6;
    else if (text == "l7") out = Level::L7;
    else return false;
    return true;
}

const char* level_name(Level level) {
    switch (level) {
        case Level::Beginner: return "anfaenger";
        case Level::Intermediate: return "mittel";
        case Level::L1: return "l1";
        case Level::L3: return "l3";
        case Level::L5: return "l5";
        case Level::L6: return "l6";
        case Level::L7: return "l7";
        default: return "stark";
    }
}

SearchResult choose_move(Searcher& searcher, const VariantTables& tables, const vmg::Position& position,
                         const std::vector<uint64_t>& history, Level level, const Limits& limits,
                         std::mt19937_64& rng) {
    SearchResult result;
    Limits limited = limits;
    if (level == Level::L7) {
        limited.max_nodes = limits.max_nodes ? std::min(limits.max_nodes, kRung7Nodes) : kRung7Nodes;
        level = Level::Strong;
    }
    if (level != Level::Strong) {
        const Style& style = level == Level::L1 ? kRung1 : level == Level::Beginner ? kBeginner
                           : level == Level::L3 ? kRung3 : level == Level::Intermediate ? kIntermediate
                           : level == Level::L5 ? kRung5 : kRung6;
        if (soft_choice(searcher, tables, position, history, style, limits, rng, result)) return result;
        // Riesige Stellungen: wenigstens eine normale Suche im selben Budget
        Limits capped = limits;
        capped.max_nodes = limits.max_nodes ? std::min(limits.max_nodes, style.nodes) : style.nodes;
        return searcher.search(position, capped, history);
    }
    if (static_cast<int>(history.size()) < kVarietyPlies &&
        varied_opening(searcher, tables, position, history, limited, rng, result))
        return result;
    return searcher.search(position, limited, history);
}

} // namespace gnn
