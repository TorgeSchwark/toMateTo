// Self-Play fuer EIN Spiel - die Datenquelle der Pipeline (pipeline.py).
//
//   selfplay --game spiel.txt (--net netz.gnn | --hand) --out PRAEFIX
//            --positions 100000 [--threads 8] [--nodes 4000]
//            [--random-move 0.05] [--opening-min 2] [--opening-max 10]
//            [--per-game 60] [--seed 1] [--moves 0] [--policy fokus.pol]
//            [--search standard]   (Suchverfahren, siehe search.h)
//            [--adjudicate 2500]   (Partie werten, wenn 5 Halbzuege lang
//                                   |Wert| darueber liegt; 0 = nie)
//
// --moves N schreibt zusaetzlich bis zu N Lehrerzuege je Partie nach
// PRAEFIX.moves (Training des Fokus-Netzes). --policy: das Fokus-Netz hilft
// schon beim Suchen.
//
// Beide Seiten spielen mit derselben Bewertung und derselben Knotenzahl je
// Zug (unabhaengig davon, wie ausgelastet der Rechner ist). Abwechslung kommt
// aus zufaelligen Eroeffnungen und gelegentlichen Zufallszuegen. Jede 10.
// Partie landet komplett in PRAEFIX_val: Stellungen einer Partie haengen
// zusammen, deshalb darf keine Partie auf beide Mengen verteilt sein.
//
// Letzte Zeile (fuer pipeline.py):
//   SELFPLAY positions=.. val_positions=.. games=.. white_wins=.. draws=.. black_wins=.. avg_plies=..

#include <atomic>
#include <chrono>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <sstream>
#include <thread>

#include "data_io.h"
#include "games.h"
#include "model.h"
#include "policy_data.h"

using namespace gnn;

namespace {

constexpr uint32_t kGameId = 1; // alle Stellungen gehoeren zu diesem einen Spiel

struct Options {
    std::string game, net, out, policy, search = "standard";
    int moves = 0;
    bool hand = false;
    long positions = 100000;
    int threads = 4, per_game = 60, opening_min = 2, opening_max = 10;
    uint64_t nodes = 4000, seed = 1;
    double random_move = 0.05;
    int adjudicate = 2500; // siehe GameSetup::adjudicate_score
};

[[noreturn]] void fail(const std::string& problem) {
    std::fprintf(stderr, "selfplay: %s\n", problem.c_str());
    std::exit(1);
}

struct Output {
    std::FILE* data = nullptr;
    std::FILE* moves = nullptr;
    void open(const std::string& prefix, const std::string& variant_line, bool with_moves) {
        std::FILE* variants = std::fopen((prefix + ".variants").c_str(), "w");
        data = std::fopen((prefix + ".bin").c_str(), "wb");
        moves = with_moves ? std::fopen((prefix + ".moves").c_str(), "wb") : nullptr;
        if (!variants || !data || (with_moves && !moves)) fail("cannot write " + prefix);
        std::fprintf(variants, "%u\t%s\n", kGameId, variant_line.c_str());
        std::fclose(variants);
    }
    void write(const std::vector<char>& bytes, const std::vector<char>& move_bytes) {
        if (std::fwrite(bytes.data(), 1, bytes.size(), data) != bytes.size()) fail("disk full?");
        if (moves && std::fwrite(move_bytes.data(), 1, move_bytes.size(), moves) != move_bytes.size())
            fail("disk full?");
    }
    void close() {
        std::fclose(data);
        if (moves) std::fclose(moves);
    }
};

} // namespace

int main(int argc, char** argv) {
    Options o;
    for (int i = 1; i < argc; ++i) {
        const std::string a = argv[i];
        if (a == "--hand") { o.hand = true; continue; }
        if (i + 1 >= argc) fail("value missing for " + a);
        const std::string v = argv[++i];
        if (a == "--game") o.game = v;
        else if (a == "--net") o.net = v;
        else if (a == "--out") o.out = v;
        else if (a == "--positions") o.positions = std::stol(v);
        else if (a == "--threads") o.threads = std::stoi(v);
        else if (a == "--nodes") o.nodes = std::stoull(v);
        else if (a == "--random-move") o.random_move = std::stod(v);
        else if (a == "--opening-min") o.opening_min = std::stoi(v);
        else if (a == "--opening-max") o.opening_max = std::stoi(v);
        else if (a == "--per-game") o.per_game = std::stoi(v);
        else if (a == "--seed") o.seed = std::stoull(v);
        else if (a == "--moves") o.moves = std::stoi(v);
        else if (a == "--policy") o.policy = v;
        else if (a == "--search") o.search = v;
        else if (a == "--adjudicate") o.adjudicate = std::stoi(v);
        else fail("unknown option " + a);
    }
    if (o.game.empty() || o.out.empty() || (o.net.empty() && !o.hand)) fail("need --game, --out and --net or --hand");

    std::ifstream in(o.game);
    if (!in) fail("cannot open " + o.game);
    std::stringstream text;
    text << in.rdbuf();
    vmg::Variant variant;
    std::string error;
    if (!variant_from_text(text.str(), variant, error)) fail(o.game + ": " + error);

    Model<float> model;
    if (!o.hand && !model.load(o.net)) fail("cannot load net " + o.net);
    const VariantTables tables(variant);
    std::unique_ptr<NetTables> net_tables;
    if (!o.hand) net_tables = std::make_unique<NetTables>(tables, model);

    PolicyModel<float> policy_model;
    std::unique_ptr<PolicyTables> policy_tables;
    if (!o.policy.empty()) {
        if (!policy_model.load(o.policy)) fail("cannot load policy " + o.policy);
        policy_tables = std::make_unique<PolicyTables>(tables, policy_model);
    }
    SearchOptions search_options;
    if (!SearchOptions::parse(o.search, search_options)) fail("unknown search option in " + o.search);
    search_options.policy = policy_tables.get();

    const auto parent = std::filesystem::path(o.out).parent_path();
    if (!parent.empty()) std::filesystem::create_directories(parent);
    Output train, validation;
    train.open(o.out, variant_to_text(variant), o.moves > 0);
    validation.open(o.out + "_val", variant_to_text(variant), o.moves > 0);

    std::atomic<long> next_game{0}, positions{0}, val_positions{0};
    std::atomic<long> games{0}, white_wins{0}, draws{0}, plies_total{0}, failed_openings{0};
    std::mutex write_mutex;
    const auto start = std::chrono::steady_clock::now();
    double next_report = 20;
    // Auf grossen Brettern dauern Partien laenger.
    const int max_plies = std::clamp(tables.squares * 5 / 2, 160, 400);

    auto worker = [&]() {
        std::unique_ptr<Evaluator> evaluator;
        if (o.hand) evaluator = std::make_unique<HandEvaluator>(tables);
        else evaluator = std::make_unique<NetEvaluator>(*net_tables);
        Searcher searcher(tables, *evaluator, 16, search_options);
        while (positions + val_positions < o.positions) {
            const long number = next_game.fetch_add(1);
            std::mt19937_64 rng(o.seed * 0x9E3779B97F4A7C15ULL + static_cast<uint64_t>(number) * 7919 + 17);
            vmg::Position p;
            std::vector<uint64_t> history;
            const int span = std::max(1, o.opening_max - o.opening_min + 1);
            if (!random_opening(tables, o.opening_min + static_cast<int>(rng() % static_cast<uint64_t>(span)), rng, p,
                                history)) {
                // Spiele, die oft schon in der Eroeffnung enden, duerfen nicht endlos drehen
                if (++failed_openings > 1000 + 10 * games) fail("almost every random opening ends the game");
                continue;
            }
            GameSetup setup;
            setup.white = setup.black = &searcher;
            setup.limits.max_nodes = o.nodes;
            setup.max_plies = max_plies;
            setup.adjudicate_score = o.adjudicate; // klar entschiedene Partien nicht ausspielen
            setup.random_move = o.random_move;
            int plies = 0;
            setup.plies_played = &plies;
            std::vector<RecordedPosition> record;
            std::vector<PolicySample> teacher;
            if (o.moves > 0) setup.policy_record = &teacher;
            const double white = play_game(tables, p, history, setup, rng, &record);
            std::shuffle(record.begin(), record.end(), rng);
            if (static_cast<int>(record.size()) > o.per_game) record.resize(static_cast<std::size_t>(o.per_game));
            std::vector<char> bytes;
            for (const RecordedPosition& r : record) {
                const double mine = r.position.side == vmg::WHITE ? white : 1.0 - white;
                encode_record(kGameId, r.position, tables.squares, r.score, static_cast<int>(mine * 2 + 0.5), bytes);
            }
            std::vector<char> move_bytes;
            if (o.moves > 0) {
                std::shuffle(teacher.begin(), teacher.end(), rng);
                if (static_cast<int>(teacher.size()) > o.moves) teacher.resize(static_cast<std::size_t>(o.moves));
                for (const PolicySample& s : teacher)
                    encode_move_record(kGameId, s.position, tables.squares, s.best, move_bytes);
            }
            std::lock_guard<std::mutex> lock(write_mutex);
            const bool held_out = number % 10 == 9;
            (held_out ? validation : train).write(bytes, move_bytes);
            (held_out ? val_positions : positions) += static_cast<long>(record.size());
            ++games;
            plies_total += plies;
            if (white == 1.0) ++white_wins;
            if (white == 0.5) ++draws;
            const double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
            if (seconds >= next_report) {
                next_report = seconds + 60;
                const long done = positions + val_positions;
                std::printf("  self-play: %ld / %ld positions, %ld games, %.0f s, about %.0f s left\n", done,
                            o.positions, games.load(), seconds,
                            done ? seconds * static_cast<double>(o.positions - done) / done : 0.0);
                std::fflush(stdout);
            }
        }
    };

    std::vector<std::thread> threads;
    for (int i = 0; i < o.threads; ++i) threads.emplace_back(worker);
    for (auto& t : threads) t.join();
    train.close();
    validation.close();
    const long n = std::max(1L, games.load());
    std::printf("SELFPLAY positions=%ld val_positions=%ld games=%ld white_wins=%ld draws=%ld black_wins=%ld "
                "avg_plies=%.1f seconds=%.0f\n",
                positions.load(), val_positions.load(), games.load(), white_wins.load(), draws.load(),
                games.load() - white_wins.load() - draws.load(), static_cast<double>(plies_total.load()) / n,
                std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count());
}
