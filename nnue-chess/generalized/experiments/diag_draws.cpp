// Diagnose: WARUM enden Partien eines Spiels remis? Spielt Self-Play-Partien wie selfplay.cpp
// (gleiche Eroeffnung, gleiche Suche) und zaehlt Endgruende, Material und Schlaege.
//
//   diag_draws --game spiel.txt (--net netz.gnn | --hand) [--games 16] [--nodes 4000] [--threads 8]
//              [--max-plies 400] [--seed 1] [--show 3]
// Bauen (ohne CMake): siehe experiments/build_diag.sh
#include <algorithm>
#include <atomic>
#include <cstdio>
#include <fstream>
#include <map>
#include <mutex>
#include <sstream>
#include <thread>

#include "games.h"
#include "model.h"

using namespace gnn;

struct Outcome {
    std::string reason;
    int plies = 0, captures = 0, first_capture = -1, last_capture = -1;
    std::vector<int> white_left, black_left; // je Figurentyp
    int max_halfmove = 0;
    double result = 0.5;
};

int main(int argc, char** argv) {
    std::string game, net;
    bool hand = false;
    int games = 16, threads = 8, max_plies = 400, show = 2;
    uint64_t nodes = 4000, seed = 1;
    int opening_min = 2, opening_max = 10, adjudicate = 2500;
    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        auto next = [&]() { return std::string(argv[++i]); };
        if (a == "--game") game = next();
        else if (a == "--net") net = next();
        else if (a == "--hand") hand = true;
        else if (a == "--games") games = std::stoi(next());
        else if (a == "--nodes") nodes = std::stoull(next());
        else if (a == "--threads") threads = std::stoi(next());
        else if (a == "--max-plies") max_plies = std::stoi(next());
        else if (a == "--seed") seed = std::stoull(next());
        else if (a == "--show") show = std::stoi(next());
        else if (a == "--adjudicate") adjudicate = std::stoi(next());
        else { std::fprintf(stderr, "unknown %s\n", a.c_str()); return 1; }
    }
    std::ifstream in(game);
    std::stringstream text;
    text << in.rdbuf();
    vmg::Variant variant;
    std::string error;
    if (!variant_from_text(text.str(), variant, error)) { std::fprintf(stderr, "%s\n", error.c_str()); return 1; }
    Model<float> model;
    if (!hand && !model.load(net)) { std::fprintf(stderr, "cannot load net\n"); return 1; }
    const VariantTables tables(variant);
    std::unique_ptr<NetTables> net_tables;
    if (!hand) net_tables = std::make_unique<NetTables>(tables, model);

    std::vector<Outcome> outcomes(static_cast<std::size_t>(games));
    std::atomic<int> next_game{0};
    auto worker = [&]() {
        std::unique_ptr<Evaluator> evaluator;
        if (hand) evaluator = std::make_unique<HandEvaluator>(tables);
        else evaluator = std::make_unique<NetEvaluator>(*net_tables);
        SearchOptions options;
        Searcher searcher(tables, *evaluator, 16, options);
        for (;;) {
            const int number = next_game.fetch_add(1);
            if (number >= games) return;
            std::mt19937_64 rng(seed * 0x9E3779B97F4A7C15ULL + static_cast<uint64_t>(number) * 7919 + 17);
            vmg::Position p;
            std::vector<uint64_t> history;
            const int span = std::max(1, opening_max - opening_min + 1);
            if (!random_opening(tables, opening_min + static_cast<int>(rng() % static_cast<uint64_t>(span)), rng, p, history)) {
                outcomes[static_cast<std::size_t>(number)].reason = "opening-ended";
                continue;
            }
            Outcome& o = outcomes[static_cast<std::size_t>(number)];
            searcher.clear();
            Limits limits;
            limits.max_nodes = nodes;
            int decided = 0, ply = 0;
            auto count = [&](const vmg::Position& q) {
                int n = 0;
                for (int s = 0; s < tables.squares; ++s) if (!q.cells[static_cast<std::size_t>(s)].empty()) ++n;
                return n;
            };
            int pieces = count(p);
            for (; ply < max_plies; ++ply) {
                const vmg::Status status = vmg::status(tables.v, p);
                if (status == vmg::Status::Checkmate || status == vmg::Status::NoPieces) {
                    o.reason = status == vmg::Status::Checkmate ? "mate" : "no-pieces";
                    o.result = vmg::other(p.side) == vmg::WHITE ? 1.0 : 0.0;
                    break;
                }
                if (status == vmg::Status::Stalemate) { o.reason = "stalemate"; break; }
                const uint64_t key = position_hash(tables, p);
                o.max_halfmove = std::max(o.max_halfmove, p.halfmove);
                if (p.halfmove >= 100) { o.reason = "50-move"; break; }
                if (std::count(history.begin(), history.end(), key) >= 2) { o.reason = "repetition"; break; }
                const SearchResult r = searcher.search(p, limits, history);
                const int white_score = p.side == vmg::WHITE ? r.score : -r.score;
                if (adjudicate > 0) {
                    if (white_score > adjudicate) decided = std::max(decided, 0) + 1;
                    else if (white_score < -adjudicate) decided = std::min(decided, 0) - 1;
                    else decided = 0;
                    if (decided >= 5) { o.reason = "adjudicated"; o.result = 1.0; break; }
                    if (decided <= -5) { o.reason = "adjudicated"; o.result = 0.0; break; }
                }
                history.push_back(key);
                p = vmg::apply_move(tables.v, p, r.best);
                const int now = count(p);
                if (now < pieces) {
                    ++o.captures;
                    if (o.first_capture < 0) o.first_capture = ply;
                    o.last_capture = ply;
                }
                pieces = now;
            }
            if (o.reason.empty()) o.reason = "max-plies";
            o.plies = ply;
            o.white_left.assign(static_cast<std::size_t>(tables.types), 0);
            o.black_left.assign(static_cast<std::size_t>(tables.types), 0);
            for (int s = 0; s < tables.squares; ++s) {
                const vmg::Cell& c = p.cells[static_cast<std::size_t>(s)];
                if (c.empty()) continue;
                (c.color == vmg::WHITE ? o.white_left : o.black_left)[static_cast<std::size_t>(c.type)]++;
            }
        }
    };
    std::vector<std::thread> pool;
    for (int i = 0; i < threads; ++i) pool.emplace_back(worker);
    for (auto& t : pool) t.join();

    std::map<std::string, int> reasons;
    double plies = 0, captures = 0, first = 0, last = 0;
    int with_capture = 0;
    for (const Outcome& o : outcomes) {
        reasons[o.reason + (o.result == 1.0 ? " (white)" : o.result == 0.0 ? " (black)" : "")]++;
        plies += o.plies; captures += o.captures;
        if (o.first_capture >= 0) { first += o.first_capture; ++with_capture; }
        last += std::max(0, o.last_capture);
    }
    const double n = std::max(1, games);
    std::printf("games %d  avg plies %.0f  avg captures %.1f  first capture at ply %.0f  last capture at ply %.0f\n", games,
                plies / n, captures / n, with_capture ? first / with_capture : -1.0, last / n);
    for (const auto& [reason, count] : reasons) std::printf("  %-22s %d\n", reason.c_str(), count);
    std::printf("pieces left at the end (avg per game, white+black), per type:\n ");
    for (int t = 0; t < tables.types; ++t) {
        double sum = 0;
        for (const Outcome& o : outcomes)
            if (!o.white_left.empty()) sum += o.white_left[static_cast<std::size_t>(t)] + o.black_left[static_cast<std::size_t>(t)];
        std::printf(" t%d:%.1f", t, sum / n);
    }
    std::printf("\n");
    for (int i = 0; i < std::min(show, games); ++i) {
        const Outcome& o = outcomes[static_cast<std::size_t>(i)];
        std::printf("game %d: %s after %d plies, captures %d (first %d, last %d), max halfmove %d\n", i, o.reason.c_str(),
                    o.plies, o.captures, o.first_capture, o.last_capture, o.max_halfmove);
    }
    return 0;
}
