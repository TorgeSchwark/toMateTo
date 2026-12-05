// Trainingsdaten aus Partien auf zufaelligen Varianten. Lehrer ist die Suche
// mit der Handbewertung (oder, fuer spaetere Runden, mit einem Netz).
//
//   gen_data --out data/runde1 --minutes 20 --threads 2 [--depth 3]
//            [--games 6] [--first-seed 1] [--net netz.gnn]
//            [--moves 0] [--policy fokus.pol]   (Lehrerzuege nach PRAEFIX.moves)

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <mutex>
#include <thread>

#include "data_io.h"
#include "games.h"
#include "model.h"
#include "policy_data.h"

using namespace gnn;

namespace {

struct Options {
    std::string out, net, policy;
    int moves = 0;
    double minutes = 10;
    long variants = 0; // 0 = nur Zeitgrenze
    int games = 6, depth = 3, threads = 2, per_game = 40;
    uint64_t first_seed = 1;
    uint64_t nodes = 20000;
};

[[noreturn]] void usage(const char* problem) {
    std::fprintf(stderr, "%s\nsiehe Kommentar am Anfang von gen_data.cpp\n", problem);
    std::exit(1);
}

} // namespace

int main(int argc, char** argv) {
    Options o;
    for (int i = 1; i < argc; ++i) {
        const std::string a = argv[i];
        auto next = [&]() -> std::string {
            if (i + 1 >= argc) usage("value missing");
            return argv[++i];
        };
        if (a == "--out") o.out = next();
        else if (a == "--net") o.net = next();
        else if (a == "--moves") o.moves = std::stoi(next());
        else if (a == "--policy") o.policy = next();
        else if (a == "--minutes") o.minutes = std::stod(next());
        else if (a == "--variants") o.variants = std::stol(next());
        else if (a == "--games") o.games = std::stoi(next());
        else if (a == "--depth") o.depth = std::stoi(next());
        else if (a == "--nodes") o.nodes = std::stoull(next());
        else if (a == "--threads") o.threads = std::stoi(next());
        else if (a == "--per-game") o.per_game = std::stoi(next());
        else if (a == "--first-seed") o.first_seed = std::stoull(next());
        else usage(("unknown option " + a).c_str());
    }
    if (o.out.empty()) usage("--out is required");

    Model<float> model;
    if (!o.net.empty() && !model.load(o.net)) usage("cannot load net");
    PolicyModel<float> policy_model;
    if (!o.policy.empty() && !policy_model.load(o.policy)) usage("cannot load policy");
    const auto parent = std::filesystem::path(o.out).parent_path();
    if (!parent.empty()) std::filesystem::create_directories(parent);
    std::FILE* data_file = std::fopen((o.out + ".bin").c_str(), "ab");
    std::FILE* variant_file = std::fopen((o.out + ".variants").c_str(), "a");
    std::FILE* move_file = o.moves > 0 ? std::fopen((o.out + ".moves").c_str(), "ab") : nullptr;
    if (!data_file || !variant_file || (o.moves > 0 && !move_file)) usage("cannot open output files");

    std::atomic<uint64_t> next_seed{o.first_seed};
    std::atomic<long> positions{0}, done_variants{0}, done_games{0}, white_wins{0}, draws{0};
    std::mutex write_mutex;
    const auto start = std::chrono::steady_clock::now();
    auto elapsed = [&] { return std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count(); };

    auto worker = [&]() {
        for (;;) {
            if (elapsed() > o.minutes * 60) return;
            const uint64_t seed = next_seed.fetch_add(1);
            if (o.variants && seed >= o.first_seed + static_cast<uint64_t>(o.variants)) return;
            const vmg::Variant variant = random_variant(seed);
            const VariantTables tables(variant);
            std::unique_ptr<NetTables> net_tables;
            std::unique_ptr<Evaluator> evaluator;
            if (o.net.empty()) evaluator = std::make_unique<HandEvaluator>(tables);
            else {
                net_tables = std::make_unique<NetTables>(tables, model);
                evaluator = std::make_unique<NetEvaluator>(*net_tables);
            }
            std::unique_ptr<PolicyTables> policy_tables;
            SearchOptions search_options = SearchOptions::standard();
            if (!o.policy.empty()) {
                policy_tables = std::make_unique<PolicyTables>(tables, policy_model);
                search_options.policy = policy_tables.get();
            }
            Searcher searcher(tables, *evaluator, 15, search_options);
            std::mt19937_64 rng(seed * 7919 + 17);
            std::vector<char> bytes, move_bytes;
            long count = 0;
            for (int g = 0; g < o.games && elapsed() <= o.minutes * 60; ++g) {
                vmg::Position p;
                std::vector<uint64_t> history;
                const int opening = 2 + static_cast<int>(rng() % 9);
                if (!random_opening(tables, opening, rng, p, history)) continue;
                GameSetup setup;
                setup.white = setup.black = &searcher;
                setup.limits.max_depth = o.depth;
                setup.limits.max_nodes = o.nodes;
                setup.max_plies = 160;
                setup.adjudicate_score = 1500;
                setup.random_move = 0.06;
                std::vector<RecordedPosition> record;
                std::vector<PolicySample> teacher;
                if (o.moves > 0) setup.policy_record = &teacher;
                const double white = play_game(tables, p, history, setup, rng, &record);
                if (o.moves > 0) {
                    std::shuffle(teacher.begin(), teacher.end(), rng);
                    if (static_cast<int>(teacher.size()) > o.moves) teacher.resize(static_cast<std::size_t>(o.moves));
                    for (const PolicySample& s : teacher)
                        encode_move_record(static_cast<uint32_t>(seed), s.position, tables.squares, s.best, move_bytes);
                }
                ++done_games;
                if (white == 1.0) ++white_wins;
                if (white == 0.5) ++draws;
                std::shuffle(record.begin(), record.end(), rng);
                if (static_cast<int>(record.size()) > o.per_game) record.resize(static_cast<std::size_t>(o.per_game));
                for (const RecordedPosition& r : record) {
                    const double mine = r.position.side == vmg::WHITE ? white : 1.0 - white;
                    encode_record(static_cast<uint32_t>(seed), r.position, tables.squares, r.score,
                                  static_cast<int>(mine * 2 + 0.5), bytes);
                    ++count;
                }
            }
            std::lock_guard<std::mutex> lock(write_mutex);
            std::fprintf(variant_file, "%llu\t%s\n", static_cast<unsigned long long>(seed),
                         variant_to_text(variant).c_str());
            std::fflush(variant_file);
            std::fwrite(bytes.data(), 1, bytes.size(), data_file);
            std::fflush(data_file);
            if (move_file) {
                std::fwrite(move_bytes.data(), 1, move_bytes.size(), move_file);
                std::fflush(move_file);
            }
            positions += count;
            ++done_variants;
        }
    };

    std::vector<std::thread> threads;
    for (int i = 0; i < o.threads; ++i) threads.emplace_back(worker);
    std::atomic<bool> finished{false};
    std::thread reporter([&] {
        double last = 0;
        while (!finished) {
            std::this_thread::sleep_for(std::chrono::milliseconds(500));
            if (elapsed() - last < 60) continue;
            last = elapsed();
            std::printf("%.0f min: %ld positions (%.0f/s), %ld variants, %ld games\n", last / 60, positions.load(),
                        positions.load() / last, done_variants.load(), done_games.load());
            std::fflush(stdout);
        }
    });
    for (auto& t : threads) t.join();
    finished = true;
    reporter.join();
    std::fclose(data_file);
    if (move_file) std::fclose(move_file);
    std::fclose(variant_file);
    std::printf("done: %ld positions from %ld variants, %ld games (white won %ld, draws %ld) in %.1f min\n",
                positions.load(), done_variants.load(), done_games.load(), white_wins.load(), draws.load(),
                elapsed() / 60);
}
