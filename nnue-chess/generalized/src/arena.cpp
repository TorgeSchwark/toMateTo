// Messwerkzeug: Wie stark ist ein Computergegner in einem Spiel?
//
//   arena match    --a SPIELER --b SPIELER  [--pairs 20] [--threads 2]
//   arena depth    --a SPIELER              [--positions 60]
//   arena blunders --a SPIELER [--judge SPIELER] [--positions 200]
//
// Spiele (mehrfach moeglich, sonst Standardschach):
//   --game datei.txt            Spieldatei im Format von vmg_cli
//   --variants N [--first-seed S]   Zufallsspiele, die im Training nie vorkamen
//
// SPIELER ist ein Text aus Woertern, zuerst die Art:
//   random                      zieht zufaellig
//   greedy                      schlaegt immer das Wertvollste, sonst zufaellig
//   material depth=2            flache Suche, die nur Material zaehlt
//   hand   <Grenze> [search=..] Suche mit der Bewertung nach Regeln
//   net=PFAD <Grenze> [search=..] [policy=PFAD] Suche mit dem Netz
//   level=anfaenger|mittel|stark net=PFAD [policy=PFAD]   eine Spielstufe
// Grenze: nodes=N (reproduzierbar), cpu=MS (Rechenzeit des Threads, faire
// Messung auch auf vollem Rechner), time=MS oder depth=D.
// search= classic, standard oder Liste (see,history,lmr,lmp,nmp,rfp,futility)
//
// Partien werden paarweise mit vertauschten Farben und gleicher Eroeffnung
// gespielt. Bewertet wird nie nach Einschaetzung: nach --max-plies Halbzuegen
// ist es Remis.

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <fstream>
#include <memory>
#include <mutex>
#include <sstream>
#include <thread>

#include "games.h"
#include "model.h"
#include "players.h"

using namespace gnn;

namespace {

struct Game {
    std::string label;
    vmg::Variant variant;
};

struct Args {
    std::string mode, a, b = "random", judge = "hand nodes=60000 search=standard";
    std::vector<Game> games;
    int pairs = 20, threads = 2, positions = 100, max_plies = 200, opening_min = 4, opening_max = 8;
    uint64_t first_seed = 1000000000ULL, seed = 1;
    bool per_game = false;
};

[[noreturn]] void die(const std::string& problem) {
    std::fprintf(stderr, "arena: %s\n", problem.c_str());
    std::exit(1);
}

std::string basename_of(const std::string& path) {
    const std::size_t slash = path.find_last_of('/');
    std::string name = slash == std::string::npos ? path : path.substr(slash + 1);
    const std::size_t dot = name.find_last_of('.');
    return dot == std::string::npos ? name : name.substr(0, dot);
}

Args parse(int argc, char** argv) {
    Args args;
    if (argc < 2) die("usage: arena match|depth|blunders ...");
    args.mode = argv[1];
    int random_games = 0;
    for (int i = 2; i < argc; ++i) {
        const std::string a = argv[i];
        if (a == "--per-game") { args.per_game = true; continue; }
        if (i + 1 >= argc) die("value missing for " + a);
        const std::string v = argv[++i];
        if (a == "--a") args.a = v;
        else if (a == "--b") args.b = v;
        else if (a == "--judge") args.judge = v;
        else if (a == "--game") {
            std::ifstream in(v);
            if (!in) die("cannot open " + v);
            std::stringstream text;
            text << in.rdbuf();
            Game game{basename_of(v), {}};
            std::string error;
            if (!variant_from_text(text.str(), game.variant, error)) die(v + ": " + error);
            args.games.push_back(game);
        } else if (a == "--variants") random_games = std::stoi(v);
        else if (a == "--first-seed") args.first_seed = std::stoull(v);
        else if (a == "--seed") args.seed = std::stoull(v);
        else if (a == "--pairs") args.pairs = std::stoi(v);
        else if (a == "--threads") args.threads = std::max(1, std::stoi(v));
        else if (a == "--positions") args.positions = std::stoi(v);
        else if (a == "--max-plies") args.max_plies = std::stoi(v);
        else if (a == "--opening-min") args.opening_min = std::stoi(v);
        else if (a == "--opening-max") args.opening_max = std::stoi(v);
        else die("unknown option " + a);
    }
    for (int i = 0; i < random_games; ++i) {
        const uint64_t seed = args.first_seed + static_cast<uint64_t>(i);
        args.games.push_back({"zufall-" + std::to_string(seed), random_variant(seed)});
    }
    if (args.games.empty()) {
        Game game{"Standardschach", {}};
        std::string error;
        variant_from_text("standard", game.variant, error);
        args.games.push_back(game);
    }
    return args;
}

struct Score {
    long wins = 0, draws = 0, losses = 0;
    long games() const { return wins + draws + losses; }
    double rate() const { return games() ? (wins + 0.5 * draws) / games() : 0.5; }
    void add(double mine) {
        if (mine == 1.0) ++wins;
        else if (mine == 0.0) ++losses;
        else ++draws;
    }
};

double elo_from(double rate) {
    const double r = std::min(std::max(rate, 1e-3), 1.0 - 1e-3);
    return -400.0 * std::log10(1.0 / r - 1.0);
}

std::string describe(const Score& s) {
    const double n = std::max(1.0, static_cast<double>(s.games()));
    // gedachter halber Sieg und halbe Niederlage, damit 20:0 nicht "sicher" heisst
    const double w = s.wins + 0.5, l = s.losses + 0.5, total = n + 1;
    const double mean = (w + s.draws / 2.0) / total;
    const double variance = (w * (1 - mean) * (1 - mean) + s.draws * (0.5 - mean) * (0.5 - mean) + l * mean * mean) / total;
    const double margin = 1.96 * std::sqrt(variance / n);
    const double p = s.rate();
    char text[200];
    std::snprintf(text, sizeof(text), "+%ld =%ld -%ld  %5.1f %%  Elo %+5.0f (%+.0f .. %+.0f)", s.wins, s.draws,
                  s.losses, 100 * p, elo_from(p), elo_from(p - margin), elo_from(p + margin));
    return text;
}

void print_stats(const char* name, const MoveStats& s) {
    if (!s.searched) return;
    std::printf("  %s: Tiefe %.2f, %.0f Knoten und %.1f ms Rechenzeit je Zug (%.0f Tsd. Knoten/s)\n", name,
                static_cast<double>(s.depth) / s.searched, static_cast<double>(s.nodes) / s.searched,
                1000.0 * s.cpu_seconds / s.searched,
                s.cpu_seconds > 0 ? s.nodes / s.cpu_seconds / 1000.0 : 0.0);
}

// ------------------------------------------------------------------ Partien

double play_one(const VariantTables& t, vmg::Position p, std::vector<uint64_t> history, Player& white, Player& black,
                int max_plies, std::mt19937_64& rng, MoveStats* white_stats, MoveStats* black_stats) {
    white.new_game();
    black.new_game();
    for (int ply = 0; ply < max_plies; ++ply) {
        const vmg::Status status = vmg::status(t.v, p);
        if (status == vmg::Status::Checkmate || status == vmg::Status::NoPieces)
            return p.side == vmg::WHITE ? 0.0 : 1.0;
        if (status == vmg::Status::Stalemate) return 0.5;
        const uint64_t key = position_hash(t, p);
        if (p.halfmove >= 100 || std::count(history.begin(), history.end(), key) >= 2) return 0.5;
        const bool white_to_move = p.side == vmg::WHITE;
        Player& mover = white_to_move ? white : black;
        const vmg::Move move = mover.choose(p, history, rng, *(white_to_move ? white_stats : black_stats));
        history.push_back(key);
        p = vmg::apply_move(t.v, p, move);
    }
    return 0.5;
}

int run_match(const Args& args) {
    const PlayerSpec first_spec = PlayerSpec::parse(args.a), second_spec = PlayerSpec::parse(args.b);
    PlayerResources resources;
    resources.load(first_spec);
    resources.load(second_spec);

    const int jobs = static_cast<int>(args.games.size()) * args.pairs;
    Score total;
    std::vector<Score> per_game(args.games.size());
    MoveStats stats_a, stats_b;
    std::mutex mutex;
    std::atomic<int> next{0};
    const auto start = std::chrono::steady_clock::now();
    double next_report = 30;
    auto worker = [&]() {
        for (;;) {
            const int job = next.fetch_add(1);
            if (job >= jobs) return;
            const std::size_t which = static_cast<std::size_t>(job) % args.games.size();
            const VariantTables tables(args.games[which].variant);
            std::unique_ptr<Player> a = resources.make(first_spec, tables);
            std::unique_ptr<Player> b = resources.make(second_spec, tables);
            std::mt19937_64 rng(args.seed * 1000003 + static_cast<uint64_t>(job) * 977 + 5);
            vmg::Position opening;
            std::vector<uint64_t> history;
            bool ok = false;
            const int span = std::max(1, args.opening_max - args.opening_min + 1);
            for (int attempt = 0; attempt < 20 && !ok; ++attempt)
                ok = random_opening(tables, args.opening_min + static_cast<int>(rng() % static_cast<uint64_t>(span)),
                                    rng, opening, history);
            if (!ok) continue;
            const uint64_t game_seed = rng();
            for (int colour = 0; colour < 2; ++colour) {
                std::mt19937_64 game_rng(game_seed);
                MoveStats mine, theirs;
                const double white = colour == 0 ? play_one(tables, opening, history, *a, *b, args.max_plies, game_rng,
                                                            &mine, &theirs)
                                                 : play_one(tables, opening, history, *b, *a, args.max_plies, game_rng,
                                                            &theirs, &mine);
                const double result = colour == 0 ? white : 1.0 - white;
                std::lock_guard<std::mutex> lock(mutex);
                total.add(result);
                per_game[which].add(result);
                stats_a.add(mine);
                stats_b.add(theirs);
                const double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
                if (seconds >= next_report) {
                    next_report = seconds + 60;
                    std::printf("  ... %ld Partien: %s\n", total.games(), describe(total).c_str());
                    std::fflush(stdout);
                }
            }
        }
    };
    std::vector<std::thread> pool;
    for (int i = 0; i < args.threads; ++i) pool.emplace_back(worker);
    for (auto& t : pool) t.join();

    std::printf("A: %s\nB: %s\n", args.a.c_str(), args.b.c_str());
    if (args.per_game)
        for (std::size_t i = 0; i < args.games.size(); ++i)
            std::printf("  %-28s %s\n", args.games[i].label.c_str(), describe(per_game[i]).c_str());
    std::printf("ERGEBNIS fuer A (%zu Spiele, %ld Partien): %s\n", args.games.size(), total.games(),
                describe(total).c_str());
    print_stats("A", stats_a);
    print_stats("B", stats_b);
    std::printf("SCORE wins=%ld draws=%ld losses=%ld\n", total.wins, total.draws, total.losses);
    std::printf("Dauer %.1f min\n", std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count() / 60);
    return 0;
}

// ------------------------------------------------------------------ Stellungen

struct Sample {
    std::size_t game = 0;
    vmg::Position position;
    std::vector<uint64_t> history;
};

// Dieselben Stellungen fuer jeden Pruefling: Partien einer flachen
// Materialsuche mit vielen Zufallszuegen, jede 5. Stellung.
std::vector<Sample> sample_positions(const Args& args) {
    std::vector<Sample> samples;
    const int per_game = std::max(1, (args.positions + static_cast<int>(args.games.size()) - 1) /
                                         static_cast<int>(args.games.size()));
    PlayerResources resources;
    const PlayerSpec spec = PlayerSpec::parse("material depth=1");
    for (std::size_t g = 0; g < args.games.size(); ++g) {
        const VariantTables tables(args.games[g].variant);
        std::unique_ptr<Player> player = resources.make(spec, tables);
        std::mt19937_64 rng(args.seed * 7919 + g * 131 + 3);
        int taken = 0;
        for (int attempt = 0; attempt < 200 && taken < per_game; ++attempt) {
            vmg::Position p;
            std::vector<uint64_t> history;
            if (!random_opening(tables, 2 + static_cast<int>(rng() % 5), rng, p, history)) continue;
            MoveStats ignored;
            for (int ply = 0; ply < 120 && taken < per_game; ++ply) {
                if (vmg::status(tables.v, p) != vmg::Status::Ongoing || p.halfmove >= 100) break;
                if (ply % 5 == 4) {
                    samples.push_back({g, p, history});
                    ++taken;
                }
                const std::vector<vmg::Move> legal = vmg::legal_moves(tables.v, p);
                const vmg::Move move = rng() % 4 == 0 ? legal[rng() % legal.size()]
                                                      : player->choose(p, history, rng, ignored);
                history.push_back(position_hash(tables, p));
                p = vmg::apply_move(tables.v, p, move);
            }
        }
    }
    return samples;
}

int run_depth(const Args& args) {
    const PlayerSpec spec = PlayerSpec::parse(args.a);
    PlayerResources resources;
    resources.load(spec);
    const std::vector<Sample> samples = sample_positions(args);
    std::vector<MoveStats> stats(args.games.size());
    std::vector<double> moves(args.games.size(), 0);
    std::vector<long> counted(args.games.size(), 0);
    std::unique_ptr<VariantTables> tables;
    std::unique_ptr<Player> player;
    std::size_t built = args.games.size();
    std::mt19937_64 rng(args.seed);
    for (const Sample& s : samples) {
        if (s.game != built) {
            built = s.game;
            player.reset();
            tables = std::make_unique<VariantTables>(args.games[built].variant);
            player = resources.make(spec, *tables);
        }
        player->new_game();
        player->choose(s.position, s.history, rng, stats[s.game]);
        moves[s.game] += static_cast<double>(vmg::legal_moves(tables->v, s.position).size());
        ++counted[s.game];
    }
    std::printf("A: %s\n", args.a.c_str());
    MoveStats all;
    double all_moves = 0;
    long all_count = 0;
    for (std::size_t g = 0; g < args.games.size(); ++g) {
        if (!counted[g]) continue;
        std::printf("  %-28s %3ld Stellungen, im Schnitt %5.1f erlaubte Zuege\n", args.games[g].label.c_str(),
                    counted[g], moves[g] / counted[g]);
        print_stats("   ", stats[g]);
        all.add(stats[g]);
        all_moves += moves[g];
        all_count += counted[g];
    }
    std::printf("GESAMT: %.1f erlaubte Zuege, Tiefe %.2f, %.0f Tsd. Knoten/s Rechenzeit\n", all_moves / all_count,
                static_cast<double>(all.depth) / std::max(1L, all.searched),
                all.cpu_seconds > 0 ? all.nodes / all.cpu_seconds / 1000.0 : 0.0);
    return 0;
}

int run_blunders(const Args& args) {
    const PlayerSpec spec = PlayerSpec::parse(args.a), judge_spec = PlayerSpec::parse(args.judge);
    PlayerResources resources;
    resources.load(spec);
    resources.load(judge_spec);
    const std::vector<Sample> samples = sample_positions(args);
    std::atomic<std::size_t> next{0};
    std::mutex mutex;
    long judged = 0, blunders = 0, grave = 0, agreed = 0;
    double loss_sum = 0;
    auto worker = [&]() {
        for (;;) {
            const std::size_t i = next.fetch_add(1);
            if (i >= samples.size()) return;
            const Sample& s = samples[i];
            const VariantTables tables(args.games[s.game].variant);
            std::unique_ptr<Player> player = resources.make(spec, tables);
            std::unique_ptr<Judge> judge = resources.make_judge(judge_spec, tables);
            std::mt19937_64 rng(args.seed * 31 + i);
            MoveStats ignored;
            player->new_game();
            const vmg::Move chosen = player->choose(s.position, s.history, rng, ignored);
            vmg::Move best;
            const int best_score = judge->best(s.position, s.history, best);
            if (best_score < -600) continue; // schon verloren - da gibt es nichts mehr zu patzen
            const int chosen_score = chosen.same_as(best) ? best_score
                                                          : judge->value_of(s.position, s.history, chosen);
            // Matt und riesige Vorteile deckeln, damit sie den Schnitt nicht beherrschen
            const int loss = std::max(0, std::clamp(best_score, -1500, 1500) - std::clamp(chosen_score, -1500, 1500));
            std::lock_guard<std::mutex> lock(mutex);
            ++judged;
            loss_sum += loss;
            blunders += loss >= 200;
            grave += loss >= 500;
            agreed += chosen.same_as(best);
        }
    };
    std::vector<std::thread> pool;
    for (int i = 0; i < args.threads; ++i) pool.emplace_back(worker);
    for (auto& t : pool) t.join();
    const double n = std::max(1L, judged);
    std::printf("A: %s\nSchiedsrichter: %s\n", args.a.c_str(), args.judge.c_str());
    std::printf("PATZER stellungen=%ld patzer=%.1f%% grobe=%.1f%% verlust=%.0f gleich=%.1f%%\n", judged,
                100.0 * blunders / n, 100.0 * grave / n, loss_sum / n, 100.0 * agreed / n);
    return 0;
}

} // namespace

int main(int argc, char** argv) {
    const Args args = parse(argc, argv);
    if (args.mode == "match") return run_match(args);
    if (args.mode == "depth") return run_depth(args);
    if (args.mode == "blunders") return run_blunders(args);
    die("unknown mode " + args.mode);
}
