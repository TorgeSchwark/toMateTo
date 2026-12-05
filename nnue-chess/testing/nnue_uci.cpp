// UCI front end for the NNUE engine, so it can be used in chess GUIs and be
// measured exactly as it is.
//
//   nnue_uci --net-buckets "2-8:a.nnue,9-14:b.nnue,..."   (or --net one.nnue)
//            [--tablebase-dir DIR]                          ("" = no tablebases)
//
// Besides the usual UCI commands: "go depth N" (fixed depth), "go nodes N", "eval" (the net
// alone) and "cleartt".

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <iostream>
#include <memory>
#include <sstream>
#include <string>
#include <vector>

#include "toMateTo_engine/move_generation/chess_board.h"
#include "toMateTo_engine/table_generation/TT.h"
#include "toMateTo_engine/table_generation/knight_tables.h"
#include "toMateTo_engine/table_generation/magic_gen.h"
#include "toMateTo_engine/table_generation/magic_king_tables.h"
#include "toMateTo_engine/toMateTo/tablebase.h"
#include "toMateTo_engine/toMateTo/toMateTo_nnue.h"

#ifndef TABLEBASE_DIR_PATH
#define TABLEBASE_DIR_PATH ""
#endif

namespace {

constexpr const char* kStartFen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";

void init_engine_tables() {  // same order as strength_match.cpp
    init_knight_table();
    init_magic_rook_or_bishop("rook");
    init_magic_rook_or_bishop("bishop");
    init_squares_in_between_table();
    init_square_on_the_line_table();
    init_king_mask();
    init_pinned_tables_rook_and_bishop();
    init_pawn_attack_lookup();
    init_direction_rays();
    init_rows();
}

bool apply_uci_move(chess_board& board, const std::string& text) {
    MoveStacks ms;
    find_all_moves(&ms, &board);
    auto match = [&](Move* begin, Move* end) {
        for (Move* m = begin; m != end; ++m) {
            if (m->move_to_string(board.whites_turn) == text) {
                StateInfo st;
                make_move(&board, *m, st);
                return true;
            }
        }
        return false;
    };
    return match(ms.capture_moves, ms.capture_end) || match(ms.normal_moves, ms.normal_end);
}

// "position startpos|fen <fen> [moves m1 m2 ...]" -> the resulting FEN, and in
// `history` the earlier positions that could still be repeated
std::string read_position(std::istringstream& in, std::vector<uint64_t>& history) {
    history.clear();
    std::string word, fen;
    in >> word;
    if (word == "startpos") {
        fen = kStartFen;
        in >> word;  // "moves", if any
    } else {
        while (in >> word && word != "moves") fen += (fen.empty() ? "" : " ") + word;
    }
    chess_board board{};
    setup_fen_position(board, fen);
    if (word == "moves") {
        while (in >> word) {
            const uint64_t before = calculate_hash(&board);
            if (!apply_uci_move(board, word)) {
                std::printf("info string illegal move %s ignored, with the rest of the line\n", word.c_str());
                break;
            }
            if (board.halve_move_counter == 0) history.clear();  // capture or pawn move
            else history.push_back(before);
        }
    }
    return board_to_fen(board);
}

// Seconds to think for one "go" command.
double time_for_move(std::istringstream& in, bool white_to_move, int& depth, long long& nodes) {
    long movetime = -1, wtime = -1, btime = -1, winc = 0, binc = 0, movestogo = 0;
    depth = 64;
    nodes = 0;
    std::string word;
    while (in >> word) {
        if (word == "movetime") in >> movetime;
        else if (word == "depth") in >> depth;
        else if (word == "nodes") in >> nodes;
        else if (word == "wtime") in >> wtime;
        else if (word == "btime") in >> btime;
        else if (word == "winc") in >> winc;
        else if (word == "binc") in >> binc;
        else if (word == "movestogo") in >> movestogo;
    }
    if (movetime >= 0) return movetime / 1000.0;
    const long left = white_to_move ? wtime : btime;
    if (left < 0) return depth < 64 || nodes > 0 ? 1e6 : 5.0;  // "go depth/nodes N" / "go infinite" (cannot be stopped here)
    const long increment = white_to_move ? winc : binc;
    const long share = left / (movestogo > 0 ? movestogo + 1 : 25) + increment * 3 / 4;
    return std::max(10L, std::min(share, left - 50)) / 1000.0;
}

}  // namespace

int main(int argc, char** argv) {
    std::string single, spec, tb_dir = TABLEBASE_DIR_PATH;
    for (int i = 1; i + 1 < argc; i += 2) {
        const std::string a = argv[i];
        if (a == "--net") single = argv[i + 1];
        else if (a == "--net-buckets") spec = argv[i + 1];
        else if (a == "--tablebase-dir") tb_dir = argv[i + 1];
    }
    if (single.empty() && spec.empty()) {
        std::fprintf(stderr, "usage: %s (--net PATH | --net-buckets \"MIN-MAX:PATH,...\") [--tablebase-dir DIR]\n",
                     argv[0]);
        return 1;
    }

    init_engine_tables();
    init_zobrist();
    if (!tb_dir.empty() && !tablebase_init(tb_dir)) std::fprintf(stderr, "no tablebases at %s\n", tb_dir.c_str());

    std::vector<std::unique_ptr<SearchNet>> nets;
    std::vector<NnueBucket> buckets;
    auto load = [&](const std::string& path, NnueBucket bucket) {
        auto net = SearchNet::make();
        if (!net->load(path)) {
            std::fprintf(stderr, "could not load %s (wrong path or other architecture)\n", path.c_str());
            std::exit(1);
        }
        nets.push_back(std::move(net));
        bucket.net = nets.back().get();
        buckets.push_back(bucket);
    };
    if (!spec.empty()) {
        std::stringstream list(spec);
        std::string entry;
        while (std::getline(list, entry, ',')) {
            const auto colon = entry.find(':');
            NnueBucket bucket{2, 32, nullptr};
            if (colon == std::string::npos || !parse_bucket_range(entry.substr(0, colon), bucket)) {
                std::fprintf(stderr, "bad --net-buckets entry: %s\n", entry.c_str());
                return 1;
            }
            load(entry.substr(colon + 1), bucket);
        }
    } else {
        load(single, NnueBucket{2, 32, nullptr});
    }
    std::string problem = validate_bucket_coverage(buckets);
    if (problem.empty() && !nnue_buckets_share_transformer(buckets))
        for (const NnueBucket& b : buckets)
            if (b.abs_diff || b.min_diff > -999 || b.max_diff < 999)
                problem = "buckets by material balance need nets with the same first layer";
    if (!problem.empty()) {
        std::fprintf(stderr, "%s\n", problem.c_str());
        return 1;
    }
    nnue_search_init_thread_buckets(&buckets);

    std::string line, fen = kStartFen;
    std::vector<uint64_t> history;
    while (std::getline(std::cin, line)) {
        std::istringstream in(line);
        std::string command;
        in >> command;
        if (command == "uci") {
            std::printf("id name toMateTo NNUE\nid author toMateTo\nuciok\n");
        } else if (command == "isready") {
            std::printf("readyok\n");
        } else if (command == "ucinewgame" || command == "cleartt") {
            nnue_search_clear_tt();
        } else if (command == "position") {
            fen = read_position(in, history);
        } else if (command == "go") {
            int depth = 64;
            long long node_limit = 0;
            const bool white = fen.find(" w ") != std::string::npos;
            const double seconds = time_for_move(in, white, depth, node_limit);
            nnue_search_set_max_depth(depth);
            nnue_search_set_node_limit(node_limit > 0 ? static_cast<uint64_t>(node_limit) : 0);
            nnue_search_set_game_history(history);
            const auto from = std::chrono::steady_clock::now();
            const std::string best = alpha_beta_tt_toMateTo(fen, seconds);
            const double spent = std::chrono::duration<double>(std::chrono::steady_clock::now() - from).count();
            const unsigned long long nodes = nnue_search_last_nodes();
            std::printf("info depth %d nodes %llu time %.0f nps %.0f", nnue_search_last_depth(), nodes,
                        spent * 1000.0, nodes / std::max(spent, 1e-6));
            if (nnue_search_last_score() != NNUE_NO_SCORE) std::printf(" score cp %d", nnue_search_last_score());
            std::printf("\nbestmove %s\n", best.empty() ? "0000" : best.c_str());
        } else if (command == "eval") {
            chess_board board{};
            setup_fen_position(board, fen);
            std::printf("eval cp %d\n", nnue_search_static_eval(board));
        } else if (command == "quit") {
            break;
        }
        std::fflush(stdout);
    }
    return 0;
}
