// Correctness check for tablebase.cpp's Fathom integration: known-WDL
// endgame FENs must come back with the expected result, and the suggested
// move must actually be legal in that position (a wrong square/promotion
// mapping between Fathom's move encoding and this engine's Move would
// otherwise silently hand the search an illegal "best move").

#include <cstdio>
#include <cstdlib>
#include <string>

#include "toMateTo_engine/move_generation/chess_board.h"
#include "toMateTo_engine/table_generation/knight_tables.h"
#include "toMateTo_engine/table_generation/magic_gen.h"
#include "toMateTo_engine/table_generation/magic_king_tables.h"
#include "toMateTo_engine/table_generation/TT.h"
#include "toMateTo_engine/toMateTo/tablebase.h"
#include "tbprobe.h" // TB_WIN/TB_LOSS/TB_DRAW

#ifndef TABLEBASE_DIR_PATH
#define TABLEBASE_DIR_PATH ""
#endif

void init_engine_tables() {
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

bool move_is_legal(const chess_board& board, Move m) {
    chess_board b = board;
    MoveStacks ms;
    find_all_moves(&ms, &b);
    for (const Move* p = ms.normal_moves; p != ms.normal_end; ++p)
        if (p->move == m.move) return true;
    for (const Move* p = ms.capture_moves; p != ms.capture_end; ++p)
        if (p->move == m.move) return true;
    return false;
}

int main() {
    init_engine_tables();

    if (!tablebase_init(TABLEBASE_DIR_PATH)) {
        std::fprintf(stderr, "tb_init failed for path: %s\n", TABLEBASE_DIR_PATH);
        return 1;
    }
    if (tablebase_largest() < 5) {
        std::fprintf(stderr, "FAIL: expected tablebase_largest() >= 5, got %u (path: %s)\n", tablebase_largest(),
                      TABLEBASE_DIR_PATH);
        return 1;
    }
    std::printf("tablebases loaded, largest=%u\n", tablebase_largest());

    struct Case {
        const char* fen;
        const char* name;
        unsigned expect_wdl; // from side-to-move's perspective
    };
    const Case cases[] = {
        // KQ vs K, white to move: a forced win for white.
        {"4k3/8/8/8/8/8/8/K6Q w - - 0 1", "KQvK white-to-move (expect WIN)", TB_WIN},
        // Same material, black to move: a forced loss for black.
        {"4k3/8/8/8/8/8/8/K6Q b - - 0 1", "KQvK black-to-move (expect LOSS)", TB_LOSS},
        // KR vs K, white to move: forced win.
        {"4k3/8/8/8/8/8/8/K6R w - - 0 1", "KRvK white-to-move (expect WIN)", TB_WIN},
        // KB vs K: insufficient material, always a draw regardless of side to move.
        {"4k3/8/8/8/8/8/8/KB6 w - - 0 1", "KBvK (expect DRAW)", TB_DRAW},
        {"4k3/8/8/8/8/8/8/KB6 b - - 0 1", "KBvK black-to-move (expect DRAW)", TB_DRAW},
    };

    bool ok = true;
    for (const Case& c : cases) {
        chess_board board;
        setup_fen_position(board, c.fen);
        Move move;
        unsigned wdl;
        if (!tablebase_probe_root(board, move, wdl)) {
            std::printf("FAIL: %s - probe did not return a result\n", c.name);
            ok = false;
            continue;
        }
        const bool legal = move_is_legal(board, move);
        const bool wdl_ok = wdl == c.expect_wdl;
        std::printf("%-40s wdl=%u (expect %u) move=%s legal=%s\n", c.name, wdl, c.expect_wdl,
                    move.move_to_string(board.whites_turn).c_str(), legal ? "yes" : "NO");
        if (!wdl_ok || !legal) ok = false;
    }

    std::printf(ok ? "PASS\n" : "FAIL\n");
    return ok ? 0 : 1;
}
