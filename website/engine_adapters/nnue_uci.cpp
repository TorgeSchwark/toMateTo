// UCI-Programm um die NNUE-TestEngine aus ../../nnue-chess/engine. Die
// Netzarchitektur steht beim Kompilieren fest (NNUE_ACC_SIZE/H1/H2/H3), die
// Gewichte werden beim Start geladen:
//
//   engine_uci --net PFAD.nnue
//   engine_uci --net-buckets "2-14:a.nnue,15-32:b.nnue"
//   engine_uci --net-buckets "2-32@-999..-2:a.nnue,2-32@-1..1:b.nnue,2-32@2..999:c.nnue"
//              [--tablebase-dir VERZEICHNIS]

#include <memory>

#include "toMateTo_engine/toMateTo/tablebase.h"
#include "toMateTo_engine/toMateTo/toMateTo_nnue.h"
#include "uci_common.hpp"

namespace {

[[noreturn]] void die(const std::string& message) {
    std::fprintf(stderr, "%s\n", message.c_str());
    std::exit(1);
}

std::string after_moves(const std::string& fen, const std::vector<std::string>& moves) {
    chess_board board{};
    setup_fen_position(board, fen);
    for (const std::string& move : moves)
        if (!uci::apply_uci_move(board, move)) return "";
    return board_to_fen(board);
}

// Der Wert der letzten Suche, Seite am Zug
void set_score(uci::Line& line, int score) {
    constexpr int kMateBound = NNUE_MATE_SCORE - 1000;
    line.mate = std::abs(score) > kMateBound;
    line.score = line.mate ? (score > 0 ? 1 : -1) * ((NNUE_MATE_SCORE - std::abs(score) + 1) / 2) : score;
}

// Groesser ist besser (fuer die Reihenfolge der Varianten)
long long rank(const uci::Line& line) {
    if (!line.mate) return line.score;
    return line.score > 0 ? 1'000'000 - line.score : -1'000'000 - line.score;
}

// Die besten `lines` Zuege: erst der beste, dann ohne ihn der zweitbeste und so
// weiter (bis zur selben Tiefe), danach zu jedem zwei Folgezuege.
std::vector<uci::Line> analyse(const std::string& fen, double seconds, int lines) {
    std::vector<uci::Line> found;
    std::vector<std::uint16_t> excluded;
    int first_depth = 64;
    nnue_search_set_analysis(&excluded);
    for (int k = 0; k < lines; ++k) {
        const double budget = seconds * (k == 0 ? 0.45 : 0.4 / std::max(1, lines - 1));
        nnue_search_set_max_depth(k == 0 ? 64 : first_depth);
        const std::string best = alpha_beta_tt_toMateTo(fen, budget);
        if (best.empty() || nnue_search_last_score() == NNUE_NO_SCORE) break;
        // Ein gefundenes Matt beendet die Suche frueh: dann rechnen die weiteren
        // Varianten ganz normal auf Zeit, nicht nur bis zu dieser kleinen Tiefe
        if (k == 0)
            first_depth = std::abs(nnue_search_last_score()) > NNUE_MATE_SCORE - 1000
                              ? 64
                              : std::max(1, nnue_search_last_depth());
        uci::Line line;
        line.pv = {best};
        line.depth = nnue_search_last_depth();
        set_score(line, nnue_search_last_score());
        found.push_back(line);
        chess_board board{};
        setup_fen_position(board, fen);
        Move move;
        if (!uci::find_uci_move(board, best, move)) break;
        excluded.push_back(move.move);
    }
    nnue_search_set_analysis(nullptr);
    std::stable_sort(found.begin(), found.end(),
                     [](const uci::Line& a, const uci::Line& b) { return rank(a) > rank(b); });
    for (uci::Line& line : found) {
        for (int ply = 1; ply < 3; ++ply) {
            const std::string next = after_moves(fen, line.pv);
            if (next.empty()) break;
            nnue_search_set_max_depth(std::max(1, first_depth - ply));
            const std::string reply = alpha_beta_tt_toMateTo(next, seconds * 0.15 / (2.0 * lines));
            if (reply.empty()) break; // Partie dort zu Ende
            line.pv.push_back(reply);
        }
    }
    nnue_search_set_max_depth(64);
    return found;
}

} // namespace

int main(int argc, char** argv) {
    std::string net_path, bucket_spec, tablebase_dir;
    for (int i = 1; i < argc; ++i) {
        const std::string arg = argv[i];
        auto value = [&]() -> std::string {
            if (i + 1 >= argc) die("missing value for " + arg);
            return argv[++i];
        };
        if (arg == "--net") net_path = value();
        else if (arg == "--net-buckets") bucket_spec = value();
        else if (arg == "--tablebase-dir") tablebase_dir = value();
        else die("unknown argument: " + arg);
    }
    if (net_path.empty() == bucket_spec.empty()) die("give exactly one of --net or --net-buckets");

    uci::init_move_tables();
    init_zobrist();

    std::vector<std::unique_ptr<SearchNet>> nets;
    std::vector<NnueBucket> buckets;
    auto load = [&](const std::string& path) -> const SearchNet* {
        auto net = SearchNet::make();
        if (!net->load(path))
            die("could not load " + path + " (missing, or exported for another architecture than NNUE<" +
                std::to_string(NNUE_ACC_SIZE) + "," + std::to_string(NNUE_H1) + "," + std::to_string(NNUE_H2) + "," +
                std::to_string(NNUE_H3) + ">)");
        nets.push_back(std::move(net));
        return nets.back().get();
    };

    if (!net_path.empty()) {
        buckets.push_back(NnueBucket{2, 32, load(net_path)});
    } else {
        std::istringstream in(bucket_spec);
        std::string entry;
        while (std::getline(in, entry, ',')) {
            // "MIN-MAX:PFAD", wahlweise mit Materialunterschied: "MIN-MAX@VON..BIS:PFAD"
            const auto colon = entry.find(':');
            NnueBucket bucket{};
            if (colon == std::string::npos || !parse_bucket_range(entry.substr(0, colon), bucket))
                die("bad --net-buckets entry (MIN-MAX[@LO..HI]:PATH): " + entry);
            bucket.net = load(entry.substr(colon + 1));
            buckets.push_back(bucket);
        }
    }
    const std::string coverage = validate_bucket_coverage(buckets);
    if (!coverage.empty()) die("--net-buckets: " + coverage);

    if (!tablebase_dir.empty() && (!tablebase_init(tablebase_dir) || tablebase_largest() == 0))
        die("no Syzygy tablebases found in " + tablebase_dir);

    nnue_search_init_thread_buckets(&buckets);

    uci::Engine engine;
    engine.name = "toMateTo NNUE";
    engine.search = [](const std::string& fen, double seconds) { return alpha_beta_tt_toMateTo(fen, seconds); };
    engine.last_depth = []() { return nnue_search_last_depth(); };
    engine.analyse = analyse;
    return uci::loop(engine);
}
