// Das generalisierte NNUE auf ein beliebiges Spiel anwenden.
//
//   gnnue --net netz.gnn --game spiel.txt [--names "Koenig,Drache,..."]
//         [--movetime-ms 1000]
//   gnnue --net netz.gnn --standard
//
// spiel.txt ist das Format von vmg_cli / der Website (siehe
// export_site_games.py). Ausgabe: gelernte Figurenwerte (verglichen mit dem
// Handwert) und der beste Zug in der Startstellung.

#include <cstdio>
#include <fstream>
#include <map>
#include <sstream>

#include "games.h"
#include "model.h"
#include "standard.h"

using namespace gnn;

namespace {

std::string square_name(const VariantTables& t, int sq) {
    return std::string(1, static_cast<char>('a' + sq % t.width)) + std::to_string(sq / t.width + 1);
}

// Wie viel ist eine Figur dem Netz wert? In vielen Stellungen aus Zufalls-
// eroeffnungen wird je eine Figur dieses Typs entfernt und die Aenderung der
// Bewertung (aus Sicht ihres Besitzers) gemittelt.
std::vector<std::pair<double, int>> piece_values(const VariantTables& t, Evaluator& evaluator) {
    std::vector<std::pair<double, int>> sums(static_cast<std::size_t>(t.types), {0.0, 0});
    std::mt19937_64 rng(4242);
    for (int sample = 0; sample < 600; ++sample) {
        vmg::Position p;
        std::vector<uint64_t> history;
        if (!random_opening(t, 2 + static_cast<int>(rng() % 14), rng, p, history)) continue;
        if (vmg::in_check(t.v, p, p.side)) continue;
        const int before = evaluator.evaluate(p);
        for (int type = 0; type < t.types; ++type) {
            if (t.v.types[static_cast<std::size_t>(type)].royal) continue;
            std::vector<int> squares;
            for (int sq = 0; sq < t.squares; ++sq) {
                const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
                if (!c.empty() && c.type == type) squares.push_back(sq);
            }
            if (squares.empty()) continue;
            const int sq = squares[rng() % squares.size()];
            vmg::Position without = p;
            const bool own = without.cells[static_cast<std::size_t>(sq)].color == p.side;
            without.cells[static_cast<std::size_t>(sq)] = vmg::Cell{};
            const int after = evaluator.evaluate(without);
            sums[static_cast<std::size_t>(type)].first += own ? before - after : after - before;
            ++sums[static_cast<std::size_t>(type)].second;
        }
    }
    return sums;
}

} // namespace

int main(int argc, char** argv) {
    std::string net_path, game_file, names_text;
    int movetime_ms = 1000;
    bool standard = false;
    for (int i = 1; i < argc; ++i) {
        const std::string a = argv[i];
        if (a == "--standard") { standard = true; continue; }
        if (i + 1 >= argc) { std::fprintf(stderr, "value missing for %s\n", a.c_str()); return 1; }
        const std::string v = argv[++i];
        if (a == "--net") net_path = v;
        else if (a == "--game") game_file = v;
        else if (a == "--names") names_text = v;
        else if (a == "--movetime-ms") movetime_ms = std::stoi(v);
        else { std::fprintf(stderr, "unknown option %s\n", a.c_str()); return 1; }
    }
    vmg::Variant variant;
    std::string error;
    if (standard) {
        variant = vmg::standard_chess();
        names_text = "Koenig,Dame,Turm,Laeufer,Springer,Bauer";
    } else {
        std::ifstream in(game_file);
        if (!in) { std::fprintf(stderr, "cannot open game file '%s'\n", game_file.c_str()); return 1; }
        std::stringstream text;
        text << in.rdbuf();
        if (!variant_from_text(text.str(), variant, error)) { std::fprintf(stderr, "%s\n", error.c_str()); return 1; }
    }
    Model<float> model;
    if (!model.load(net_path)) { std::fprintf(stderr, "cannot load net '%s'\n", net_path.c_str()); return 1; }

    std::vector<std::string> names;
    std::stringstream split(names_text);
    for (std::string name; std::getline(split, name, ',');) names.push_back(name);

    const VariantTables tables(variant);
    const auto begin = std::chrono::steady_clock::now();
    const NetTables net_tables(tables, model);
    const double build_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - begin).count();
    NetEvaluator net(net_tables);
    HandEvaluator hand(tables);
    std::printf("board %dx%d, %d piece types - NNUE tables built from the rules in %.0f ms\n", tables.width,
                tables.height, tables.types, build_ms);

    const auto learned = piece_values(tables, net);
    std::printf("piece values in centipawns (average effect of removing the piece)\n");
    std::printf("  %-16s %8s %8s\n", "piece", "NNUE", "by rules");
    for (int type = 0; type < tables.types; ++type) {
        if (tables.v.types[static_cast<std::size_t>(type)].royal) continue;
        const std::string name = static_cast<std::size_t>(type) < names.size() ? names[static_cast<std::size_t>(type)]
                                                                             : "type " + std::to_string(type);
        const auto& [sum, count] = learned[static_cast<std::size_t>(type)];
        std::printf("  %-16s %8.0f %8d\n", name.c_str(), count ? sum / count : 0.0,
                    tables.value[static_cast<std::size_t>(type)]);
    }

    const vmg::Position start = vmg::start_position(tables.v);
    Searcher searcher(tables, net, 18);
    Limits limits;
    limits.max_seconds = movetime_ms / 1000.0;
    const SearchResult r = searcher.search(start, limits, {});
    std::printf("start position: static %+d cp, search %+d cp, depth %d, %llu nodes, best move %s-%s\n",
                net.evaluate(start), r.score, r.depth, static_cast<unsigned long long>(r.nodes),
                square_name(tables, r.best.from).c_str(), square_name(tables, r.best.to).c_str());
}
