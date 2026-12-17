// Vergleich zweier Bewertungen mit derselben Suche, ueber viele Varianten, die
// im Training NIE vorkamen (Seeds ab 1 000 000 000, Training liegt darunter).
//
//   match --net netz.gnn [--against hand | anderes.gnn]
//         [--variants 60] [--pairs 2] [--movetime-ms 50 | --nodes 4000]
//         [--threads 2] [--game datei.txt]    (nur dieses eine Spiel)
//         [--search standard] [--search-other standard]   (Suchverfahren, siehe search.h)
//         [--policy fokus.pol] [--policy-other fokus.pol]  (Fokus-Netz je Seite)
//         [--decide 0.52] [--sigmas 3] [--min-games 60]
//           aufhoeren, sobald die Punktzahl um mehr als `sigmas` Standardfehler
//           ueber oder unter `decide` liegt (nach mindestens `min-games`
//           Partien): Die Entscheidung stuende auch nach allen Partien fest.
//
// Jede Eroeffnung wird zweimal gespielt, mit vertauschten Farben. Zufaellige
// Eroeffnungszuege sorgen dafuer, dass die Partien verschieden sind. Nach 200
// Halbzuegen ist es Remis; es wird nichts nach Bewertung abgeschaetzt, weil
// das eine der beiden Seiten bevorzugen wuerde.

#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <fstream>
#include <mutex>
#include <sstream>
#include <thread>

#include "games.h"
#include "model.h"

using namespace gnn;

namespace {

struct Score {
    long wins = 0, draws = 0, losses = 0;
    long games() const { return wins + draws + losses; }
    double rate() const { return games() ? (wins + 0.5 * draws) / games() : 0.5; }
};

double elo_from(double rate) {
    const double r = std::min(std::max(rate, 1e-3), 1.0 - 1e-3);
    return -400.0 * std::log10(1.0 / r - 1.0);
}

void report(const char* title, const Score& s) {
    const double n = static_cast<double>(s.games());
    if (n == 0) return;
    const double p = s.rate();
    const double variance = (s.wins * (1 - p) * (1 - p) + s.draws * (0.5 - p) * (0.5 - p) + s.losses * p * p) / n;
    const double margin = 1.96 * std::sqrt(variance / n);
    std::printf("%s: %ld games, +%ld =%ld -%ld, score %.1f %% , Elo %+.0f (95%% between %+.0f and %+.0f)\n", title,
                s.games(), s.wins, s.draws, s.losses, 100 * p, elo_from(p), elo_from(p - margin),
                elo_from(p + margin));
}

} // namespace

int main(int argc, char** argv) {
    std::string net_path, against = "hand", game_file;
    SearchOptions search = SearchOptions::standard(), search_other = SearchOptions::standard();
    std::string policy_path, policy_other_path;
    int variants = 60, pairs = 2, threads = 2, movetime_ms = 0, max_plies = 200;
    bool extended_games = false, plain_other = false;
    int walls_first[3] = {-1, -1, 0}, walls_other[3] = {-1, -1, 0}; // Sperrfeld-Bewertung je Seite (-1: Vorgabe)
    uint64_t nodes = 0, first_seed = 1000000000ULL;
    double decide = -1.0, sigmas = 3.0; // vorzeitiges Ende (decide < 0: aus)
    int min_games = 60;
    for (int i = 1; i < argc; ++i) {
        const std::string a = argv[i];
        if (i + 1 >= argc) { std::fprintf(stderr, "value missing for %s\n", a.c_str()); return 1; }
        const std::string v = argv[++i];
        if (a == "--net") net_path = v;
        else if (a == "--against") against = v;
        else if (a == "--variants") variants = std::stoi(v);
        else if (a == "--pairs") pairs = std::stoi(v);
        else if (a == "--threads") threads = std::stoi(v);
        else if (a == "--movetime-ms") movetime_ms = std::stoi(v);
        else if (a == "--nodes") nodes = std::stoull(v);
        else if (a == "--first-seed") first_seed = std::stoull(v);
        else if (a == "--game") game_file = v;
        else if (a == "--decide") decide = std::stod(v);
        else if (a == "--sigmas") sigmas = std::stod(v);
        else if (a == "--min-games") min_games = std::stoi(v);
        else if (a == "--max-plies") max_plies = std::stoi(v);
        else if (a == "--extend") extended_games = std::stoi(v) != 0;
        // "plain": die zweite Seite bewertet Figuren ohne die erweiterten Regeln
        else if (a == "--other-values") plain_other = v == "plain";
        else if (a == "--walls" || a == "--other-walls") {
            int* target = a == "--walls" ? walls_first : walls_other;
            if (std::sscanf(v.c_str(), "%d,%d,%d", &target[0], &target[1], &target[2]) < 2) { std::fprintf(stderr, "use --walls MOB,PROT\n"); return 1; }
        }
        else if (a == "--policy") policy_path = v;
        else if (a == "--policy-other") policy_other_path = v;
        else if (a == "--search" || a == "--search-other") {
            if (!SearchOptions::parse(v, a == "--search" ? search : search_other)) {
                std::fprintf(stderr, "unknown search option in %s\n", v.c_str());
                return 1;
            }
        }
        else { std::fprintf(stderr, "unknown option %s\n", a.c_str()); return 1; }
    }
    if (net_path.empty() || (!movetime_ms && !nodes)) {
        std::fprintf(stderr, "need --net and one of --movetime-ms / --nodes\n");
        return 1;
    }
    Model<float> model, other;
    const bool first_is_net = net_path != "hand"; // "hand": z.B. um zwei Suchverfahren zu vergleichen
    if (first_is_net && !model.load(net_path)) { std::fprintf(stderr, "cannot load %s\n", net_path.c_str()); return 1; }
    const bool other_is_net = against != "hand";
    if (other_is_net && !other.load(against)) { std::fprintf(stderr, "cannot load %s\n", against.c_str()); return 1; }

    PolicyModel<float> policy, policy_other;
    if (!policy_path.empty() && !policy.load(policy_path)) {
        std::fprintf(stderr, "cannot load %s\n", policy_path.c_str());
        return 1;
    }
    if (!policy_other_path.empty() && !policy_other.load(policy_other_path)) {
        std::fprintf(stderr, "cannot load %s\n", policy_other_path.c_str());
        return 1;
    }

    std::vector<vmg::Variant> list;
    if (!game_file.empty()) {
        std::ifstream in(game_file);
        std::stringstream text;
        text << in.rdbuf();
        vmg::Variant v;
        std::string error;
        if (!variant_from_text(text.str(), v, error)) { std::fprintf(stderr, "%s: %s\n", game_file.c_str(), error.c_str()); return 1; }
        list.push_back(v);
    } else if (!extended_games) {
        for (int i = 0; i < variants; ++i) list.push_back(random_variant(first_seed + static_cast<uint64_t>(i)));
    } else {
        for (uint64_t i = 0; static_cast<int>(list.size()) < variants && i < 100u * static_cast<uint64_t>(variants); ++i) {
            vmg::Variant v = random_variant(first_seed + i);
            std::mt19937_64 rng(first_seed + 7 * i + 1);
            if (extend_variant(v, rng)) list.push_back(v);
        }
    }

    Score total;
    long net_depth = 0, other_depth = 0;
    std::mutex mutex;
    std::atomic<int> next{0};
    std::atomic<bool> decided{false};
    const int jobs = static_cast<int>(list.size()) * pairs;
    // Steht die Entscheidung fest? (aufrufen mit gesperrtem mutex)
    auto clear_enough = [&]() {
        const double n = static_cast<double>(total.games());
        if (decide < 0 || n < min_games) return false;
        // Ein gedachter halber Sieg und eine halbe Niederlage: nur Remis oder
        // nur Siege duerfen keine Unsicherheit von null ergeben
        const double w = total.wins + 0.5, l = total.losses + 0.5, m = n + 1;
        const double mean = (w + 0.5 * total.draws) / m;
        const double variance =
            (w * (1 - mean) * (1 - mean) + total.draws * (0.5 - mean) * (0.5 - mean) + l * mean * mean) / m;
        return std::abs(total.rate() - decide) > sigmas * std::sqrt(variance / n);
    };
    auto worker = [&]() {
        while (!decided) {
            const int job = next.fetch_add(1);
            if (job >= jobs) return;
            const std::size_t which = static_cast<std::size_t>(job / pairs);
            VariantTables tables(list[which]);
            VariantTables plain(list[which], false);
            VariantTables other_copy = plain_other ? plain : tables;
            if (walls_first[0] >= 0) { tables.wall_mobility = walls_first[0]; tables.wall_protect = walls_first[1]; tables.wall_ward = walls_first[2]; }
            if (walls_other[0] >= 0) { other_copy.wall_mobility = walls_other[0]; other_copy.wall_protect = walls_other[1]; other_copy.wall_ward = walls_other[2]; }
            const VariantTables& other_tables_used = other_copy;
            std::unique_ptr<NetTables> net_tables;
            std::unique_ptr<NetEvaluator> net;
            if (first_is_net) {
                net_tables = std::make_unique<NetTables>(tables, model);
                net = std::make_unique<NetEvaluator>(*net_tables);
            }
            HandEvaluator hand(other_tables_used), hand_first(tables);
            std::unique_ptr<NetTables> other_tables;
            std::unique_ptr<NetEvaluator> other_net;
            if (other_is_net) {
                other_tables = std::make_unique<NetTables>(other_tables_used, other);
                other_net = std::make_unique<NetEvaluator>(*other_tables);
            }
            std::unique_ptr<PolicyTables> tables_a, tables_b;
            SearchOptions options_a = search, options_b = search_other;
            if (!policy_path.empty()) {
                tables_a = std::make_unique<PolicyTables>(tables, policy);
                options_a.policy = tables_a.get();
            }
            if (!policy_other_path.empty()) {
                tables_b = std::make_unique<PolicyTables>(tables, policy_other);
                options_b.policy = tables_b.get();
            }
            Searcher first(tables, first_is_net ? static_cast<Evaluator&>(*net) : hand_first, 16, options_a);
            Searcher second(other_tables_used, other_is_net ? static_cast<Evaluator&>(*other_net) : hand, 16, options_b);

            std::mt19937_64 rng(first_seed * 31 + static_cast<uint64_t>(job) * 977 + 5);
            vmg::Position opening;
            std::vector<uint64_t> history;
            bool ok = false;
            for (int attempt = 0; attempt < 20 && !ok; ++attempt)
                ok = random_opening(tables, 4 + static_cast<int>(rng() % 5), rng, opening, history);
            if (!ok) continue;
            for (int colour = 0; colour < 2; ++colour) {
                GameSetup setup;
                setup.white = colour == 0 ? &first : &second;
                setup.black = colour == 0 ? &second : &first;
                setup.limits.max_nodes = nodes;
                setup.limits.max_seconds = movetime_ms / 1000.0;
                setup.max_plies = max_plies;
                std::mt19937_64 game_rng(rng());
                const double white = play_game(tables, opening, history, setup, game_rng, nullptr);
                const double mine = colour == 0 ? white : 1.0 - white;
                std::lock_guard<std::mutex> lock(mutex);
                if (mine == 1.0) ++total.wins;
                else if (mine == 0.0) ++total.losses;
                else ++total.draws;
            }
            // Wie tief kommen beide in dieser Stellung? (zeigt die Kosten des Netzes)
            Limits limits;
            limits.max_nodes = nodes;
            limits.max_seconds = movetime_ms / 1000.0;
            first.clear();
            second.clear();
            const int a = first.search(opening, limits, history).depth;
            const int b = second.search(opening, limits, history).depth;
            std::lock_guard<std::mutex> lock(mutex);
            net_depth += a;
            other_depth += b;
            if (clear_enough()) decided = true; // nach ganzen Paaren: beide Farben zaehlen
            if ((total.games() % 40) == 0) {
                report("  so far", total);
                std::fflush(stdout);
            }
        }
    };
    const auto start = std::chrono::steady_clock::now();
    std::vector<std::thread> pool;
    for (int i = 0; i < threads; ++i) pool.emplace_back(worker);
    for (auto& t : pool) t.join();
    const std::string opponent = other_is_net ? against : "handcrafted";
    std::printf("%s vs %s, %s per move, %zu games not used in training\n", net_path.c_str(), opponent.c_str(),
                movetime_ms ? (std::to_string(movetime_ms) + " ms").c_str()
                            : (std::to_string(nodes) + " nodes").c_str(),
                list.size());
    report("RESULT (for the first net)", total);
    std::printf("SCORE wins=%ld draws=%ld losses=%ld\n", total.wins, total.draws, total.losses); // fuer pipeline.py
    const double n = std::max(1.0, total.games() / 2.0);
    std::printf("average search depth at the opening: net %.1f, opponent %.1f | %.1f min\n", net_depth / n,
                other_depth / n, std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count() / 60);
}
