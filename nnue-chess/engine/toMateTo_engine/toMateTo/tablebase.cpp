#include "tablebase.h"

#include <mutex>

#include "tbprobe.h" // vendored Fathom - see tablebase.h's header comment

namespace {

// tb_probe_root() is explicitly documented as NOT thread-safe (unlike
// tb_probe_wdl()) - strength_match.cpp runs many games, each with its own
// search thread, concurrently, so without this every one of those threads
// calling tablebase_probe_root() at once would race on Fathom's internal
// state. One root probe is cheap (a handful of table lookups, not a search),
// so serializing it here costs nothing worth noticing.
std::mutex g_root_mutex;

PieceType promotes_to_piece_type(unsigned promotes) {
    switch (promotes) {
        case TB_PROMOTES_QUEEN:  return QUEEN;
        case TB_PROMOTES_ROOK:   return ROOK;
        case TB_PROMOTES_BISHOP: return BISHOP;
        default:                 return KNIGHT; // TB_PROMOTES_KNIGHT
    }
}

} // namespace

bool tablebase_init(const std::string& path) {
    return tb_init(path.c_str());
}

unsigned tablebase_largest() { return TB_LARGEST; }

bool tablebase_probe_root(const chess_board& board, Move& out_move, unsigned& out_wdl) {
    if (TB_LARGEST == 0) return false;
    if (board.castling_rights != NO_CASTLING) return false; // tables don't cover these positions at all

    const int piece_count = __builtin_popcountll(board.white.side_all | board.black.side_all);
    if (piece_count > int(TB_LARGEST)) return false;

    const uint64_t white = board.white.side_all;
    const uint64_t black = board.black.side_all;
    const uint64_t kings = board.white.king | board.black.king;
    const uint64_t queens = board.white.queen | board.black.queen;
    const uint64_t rooks = board.white.rooks | board.black.rooks;
    const uint64_t bishops = board.white.bishop | board.black.bishop;
    const uint64_t knights = board.white.knights | board.black.knights;
    const uint64_t pawns = board.white.pawns | board.black.pawns;
    const unsigned rule50 = unsigned(board.halve_move_counter);
    // 0 doubles as "no en passant square" (a1 can never actually be one) -
    // exactly chess_board's own SQ_NONE convention for everything else.
    const unsigned ep = board.ep_square == SQ_NONE ? 0u : unsigned(board.ep_square);

    unsigned result;
    {
        std::lock_guard<std::mutex> lock(g_root_mutex);
        result = tb_probe_root(white, black, kings, queens, rooks, bishops, knights, pawns, rule50,
                                /*castling=*/0, ep, board.whites_turn, /*results=*/nullptr);
    }
    if (result == TB_RESULT_FAILED || result == TB_RESULT_CHECKMATE || result == TB_RESULT_STALEMATE) return false;

    const square from = square(TB_GET_FROM(result));
    const square to = square(TB_GET_TO(result));
    const unsigned promotes = TB_GET_PROMOTES(result);
    out_wdl = TB_GET_WDL(result);

    if (promotes != TB_PROMOTES_NONE) {
        out_move = Move(from, to, PROMOTION, int8_t(promotes_to_piece_type(promotes)));
    } else if (TB_GET_EP(result)) {
        out_move = Move(from, to, EN_PASSANT);
    } else {
        out_move = Move(from, to);
    }
    return true;
}
