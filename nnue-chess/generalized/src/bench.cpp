// Messwerkzeug fuer Beschleunigungen: rechnet viele Stellungen vieler Spiele
// immer gleich weit. Eine reine Beschleunigung darf die Pruefsummen NICHT
// aendern (dieselben Zuege, Werte und Knotenzahlen) - nur die Zeit.
//
//   bench [--net hand|datei.gnn] [--policy fokus.pol] [--nodes 60000]
//         [--variants 24] [--search standard] [--verbose 1]
//         [--games runs/A/game.txt,runs/B/game.txt]   statt der Zufallsspiele
//
// "Regeln": erlaubte Zuege (mit Reihenfolge), jedes bedrohte Feld und perft.
// "Suche":  bester Zug, Wert und Knotenzahl jeder Stellung.

#include <cstdio>
#include <fstream>
#include <memory>
#include <random>
#include <sstream>
#include <string>
#include <vector>

#include "games.h"
#include "model.h"
#include "movegen.h"
#include "standard.h"

using namespace gnn;

namespace {

struct Checksum {
    uint64_t value = 1469598103934665603ULL;
    void add(uint64_t x) {
        for (int i = 0; i < 8; ++i) {
            value ^= (x >> (8 * i)) & 255;
            value *= 1099511628211ULL;
        }
    }
};

std::vector<std::pair<std::string, vmg::Variant>> bench_games(int count) {
    std::vector<std::pair<std::string, vmg::Variant>> games;
    vmg::Variant standard;
    std::string error;
    variant_from_text("standard", standard, error);
    games.push_back({"standard", standard});
    for (int i = 0; i < count; ++i)
        games.push_back({"random" + std::to_string(i), random_variant(5000000000ULL + static_cast<uint64_t>(i))});
    for (int i = 0, made = 0; made < count / 2 && i < 10 * count; ++i) {
        vmg::Variant v = random_variant(6000000000ULL + static_cast<uint64_t>(i));
        std::mt19937_64 rng(static_cast<uint64_t>(i) + 1);
        if (!extend_variant(v, rng)) continue;
        games.push_back({"extended" + std::to_string(i), v});
        ++made;
    }
    return games;
}

// Spiele aus Dateien im Format von vmg_cli (wie runs/<Spiel>/game.txt)
bool file_games(const std::string& list, std::vector<std::pair<std::string, vmg::Variant>>& games) {
    std::stringstream paths(list);
    std::string path;
    while (std::getline(paths, path, ',')) {
        std::ifstream in(path);
        std::stringstream text;
        text << in.rdbuf();
        vmg::Variant v;
        std::string error = "cannot read";
        if (!in || !variant_from_text(text.str(), v, error)) {
            std::fprintf(stderr, "%s: %s\n", path.c_str(), error.c_str());
            return false;
        }
        games.push_back({path, v});
    }
    return !games.empty();
}

} // namespace

int main(int argc, char** argv) {
    std::string net_path = "hand", policy_path, game_list;
    SearchOptions chosen = SearchOptions::standard();
    uint64_t node_limit = 60000;
    int count = 24;
    bool verbose = false;
    for (int i = 1; i + 1 < argc; i += 2) {
        const std::string a = argv[i], value = argv[i + 1];
        if (a == "--net") net_path = value;
        else if (a == "--policy") policy_path = value;
        else if (a == "--nodes") node_limit = std::stoull(value);
        else if (a == "--variants") count = std::stoi(value);
        else if (a == "--games") game_list = value;
        else if (a == "--verbose") verbose = value == "1";
        else if (a == "--search" && SearchOptions::parse(value, chosen)) continue;
        else { std::fprintf(stderr, "unknown option %s\n", a.c_str()); return 1; }
    }
    Model<float> model;
    if (net_path != "hand" && !model.load(net_path)) { std::fprintf(stderr, "cannot load net\n"); return 1; }
    PolicyModel<float> policy;
    if (!policy_path.empty() && !policy.load(policy_path)) { std::fprintf(stderr, "cannot load policy\n"); return 1; }

    Checksum rules, search;
    uint64_t total_nodes = 0, standard_nodes = 0;
    double total_seconds = 0, standard_seconds = 0, rules_seconds = 0;
    std::vector<std::pair<std::string, vmg::Variant>> games;
    if (game_list.empty()) games = bench_games(count);
    else if (!file_games(game_list, games)) return 1;
    for (const auto& [name, variant] : games) {
        // Als Text geschrieben und wieder gelesen muss dasselbe Spiel herauskommen
        {
            vmg::Variant again;
            std::string problem;
            const std::string text = variant_to_text(variant);
            if (!variant_from_text(text, again, problem) || variant_to_text(again) != text) {
                std::fprintf(stderr, "%s: the rules text does not round-trip (%s)\n", name.c_str(), problem.c_str());
                return 1;
            }
        }
        const VariantTables tables(variant);
        std::unique_ptr<NetTables> net_tables;
        std::unique_ptr<Evaluator> evaluator;
        if (net_path == "hand") evaluator = std::make_unique<HandEvaluator>(tables);
        else {
            net_tables = std::make_unique<NetTables>(tables, model);
            evaluator = std::make_unique<NetEvaluator>(*net_tables);
        }
        SearchOptions options = chosen;
        std::unique_ptr<PolicyTables> policy_tables;
        if (!policy_path.empty()) {
            policy_tables = std::make_unique<PolicyTables>(tables, policy);
            options.policy = policy_tables.get();
        }
        Checksum game_rules, game_search;
        uint64_t game_nodes = 0;
        double game_seconds = 0;
        std::mt19937_64 rng(12345);
        for (int plies : {0, 5, 11, 18, 27, 40}) {
            vmg::Position position;
            std::vector<uint64_t> history;
            bool ok = false;
            for (int attempt = 0; attempt < 20 && !ok; ++attempt)
                ok = random_opening(tables, plies, rng, position, history);
            if (!ok) continue;
            const double rules_start = thread_cpu_seconds();
            for (const vmg::Move& m : vmg::legal_moves(tables.v, position)) {
                game_rules.add(static_cast<uint64_t>(m.from) * 1000000 + static_cast<uint64_t>(m.to) * 1000 +
                               static_cast<uint64_t>(m.promo + 1) * 10 + static_cast<uint64_t>(m.kind));
                const vmg::Position next = vmg::apply_move(tables.v, position, m);
                for (int sq = 0; sq < tables.squares; ++sq)
                    game_rules.add(static_cast<uint64_t>(vmg::is_attacked(tables.v, next, sq, vmg::WHITE)) * 2 +
                                   static_cast<uint64_t>(vmg::is_attacked(tables.v, next, sq, vmg::BLACK)));
                game_rules.add(static_cast<uint64_t>(vmg::in_check(tables.v, next, vmg::WHITE)) * 2 +
                               static_cast<uint64_t>(vmg::in_check(tables.v, next, vmg::BLACK)));
            }
            game_rules.add(vmg::perft(tables.v, position, tables.squares <= 100 ? 2 : 1));
            rules_seconds += thread_cpu_seconds() - rules_start;

            Searcher searcher(tables, *evaluator, 16, options);
            Limits limits;
            limits.max_nodes = node_limit;
            const double start = thread_cpu_seconds();
            const SearchResult r = searcher.search(position, limits, history);
            game_seconds += thread_cpu_seconds() - start;
            game_nodes += searcher.searched_nodes();
            game_search.add(static_cast<uint64_t>(r.best.from) * 1000000 + static_cast<uint64_t>(r.best.to) * 1000 +
                            static_cast<uint64_t>(r.best.promo + 1) * 10 + static_cast<uint64_t>(r.best.kind));
            game_search.add(static_cast<uint64_t>(static_cast<int64_t>(r.score)));
            game_search.add(static_cast<uint64_t>(r.depth));
            game_search.add(searcher.searched_nodes());
        }
        rules.add(game_rules.value);
        search.add(game_search.value);
        total_nodes += game_nodes;
        total_seconds += game_seconds;
        if (name == "standard") {
            standard_nodes = game_nodes;
            standard_seconds = game_seconds;
        }
        if (verbose)
            std::printf("%-12s %2dx%-2d rules %016llx search %016llx  %6.0f knodes/s\n", name.c_str(), tables.width,
                        tables.height, static_cast<unsigned long long>(game_rules.value),
                        static_cast<unsigned long long>(game_search.value),
                        game_seconds > 0 ? game_nodes / game_seconds / 1000 : 0.0);
    }
    std::printf("rules  %016llx  (%.2f s)\nsearch %016llx  %llu nodes\nspeed  all games %.0f knodes/s, standard %.0f knodes/s\n",
                static_cast<unsigned long long>(rules.value), rules_seconds,
                static_cast<unsigned long long>(search.value), static_cast<unsigned long long>(total_nodes),
                total_seconds > 0 ? total_nodes / total_seconds / 1000 : 0.0,
                standard_seconds > 0 ? standard_nodes / standard_seconds / 1000 : 0.0);
    return 0;
}
