#include "toMateTo_nnue.h"
#include "tablebase.h"

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <mutex>
#include <vector>

// Correction history is part of the engine: at 25,000 nodes per move it was
// worth +156 Elo with the ToMateTo5 nets and +106 with a net trained by
// training_torch/ (300 games each, 2026-11-28). -DNNUE_NO_CORRECTION_HISTORY
// builds without it, for comparisons and for investigation/learn_in_search.py.
#if !defined(NNUE_CORRECTION_HISTORY) && !defined(NNUE_NO_CORRECTION_HISTORY)
#define NNUE_CORRECTION_HISTORY
#endif
// The aspiration window at the root passed its match too (+30 Elo, 801 games
// at 25,000 nodes per move, on top of correction history).
#if !defined(NNUE_ASPIRATION) && !defined(NNUE_NO_ASPIRATION)
#define NNUE_ASPIRATION
#endif

const int MATE_SCORE = 99998;
const int DELTA_MARGIN = 50;
const int ALPHA_START = -99999;
const int BETA_START = 99999;

namespace {

constexpr int MAX_PLY = 128;
constexpr int ACC_STACK_SIZE = MAX_PLY + 64; // headroom over MAX_PLY - see .h comment

constexpr int SCORE_TT       = 2000000;
constexpr int SCORE_CAPTURE  = 1000000;
constexpr int SCORE_PROMO_Q  = 900000;
constexpr int SCORE_KILLER1  = 800000;
constexpr int SCORE_KILLER2  = 700000;
constexpr int HISTORY_LIMIT  = 16384;    // quiet moves are ordered by history, within +- this
#ifdef NNUE_ASPIRATION
constexpr int ASPIRATION_DELTA = 25;     // first half-width of the root window, in centipawns
constexpr int ASPIRATION_MIN_DEPTH = 5;  // shallower iterations swing too much
#endif

// pruning margins, in the evaluation's centipawns
constexpr int REVERSE_FUTILITY_MARGIN = 90;  // per ply of depth
constexpr int FUTILITY_BASE = 100;
constexpr int FUTILITY_PER_PLY = 120;
constexpr int SCORE_UNDERPROMOTION = -100000;

// Whole-board piece count range a bucket-NNUE setup must exactly partition
// - duplicated from full_cycle.cpp's identical constants rather than
// shared, same reasoning as this file's other small duplicated helpers
// (this links a different chess_board type than full_cycle.cpp's own).
constexpr int kMinPieces = 2;
constexpr int kMaxPieces = 32;

inline int piece_count_of(const chess_board& board) {
    return __builtin_popcountll(board.white.side_all | board.black.side_all);
}

// Own minus opponent material (P1 N3 B3 R5 Q9), seen by the side to move.
inline int material_balance(const chess_board& board) {
    auto value = [](const one_side& s) {
        return __builtin_popcountll(s.pawns) + 3 * __builtin_popcountll(s.knights | s.bishop) +
               5 * __builtin_popcountll(s.rooks) + 9 * __builtin_popcountll(s.queen);
    };
    const int white_ahead = value(board.white) - value(board.black);
    return board.whites_turn ? white_ahead : -white_ahead;
}

inline bool covers(const NnueBucket& b, int pieces, int balance) {
    const int diff = b.abs_diff ? std::abs(balance) : balance;
    return pieces >= b.min_pieces && pieces <= b.max_pieces && diff >= b.min_diff && diff <= b.max_diff;
}

// What one move changed, as seen by one perspective's accumulator.
struct PerspectiveDelta {
    bool rebuild;  // cannot be derived from the parent: own king moved, or another bucket's net
    int8_t n_add, n_sub;
    int add[1];  // features switched on  (a chess move: at most one)
    int sub[2];  // features switched off (moved piece, captured piece)
    void added(int feature) { add[n_add++] = feature; }
    void removed(int feature) { sub[n_sub++] = feature; }
};
struct MoveDelta {
    PerspectiveDelta side[2];  // indexed by nnue::Color
};

// Static evaluations already computed. The search comes back to the same
// position again and again (other move orders, and every iteration of the
// iterative deepening), and a look-up is far cheaper than the net.
struct EvalCacheEntry {
    uint64_t key = 0;
    int32_t value = 0;
};
constexpr std::size_t EVAL_CACHE_SIZE = 1 << 17;  // 2 MB per thread, stays close to the CPU

struct SearchState {
    std::vector<EvalCacheEntry> eval_cache;  // only valid for the nets it was filled with
    Move killers[MAX_PLY][2];
    uint64_t nodes;
    bool stop;
    std::chrono::steady_clock::time_point deadline;

    const std::vector<NnueBucket>* buckets = nullptr;
    bool shared_ft = false;  // every bucket's net has the same first layer
    std::vector<SearchAcc> acc_stack;  // acc_stack[root_dist] == accumulator for the position at that ply
    std::vector<int> acc_bucket;       // acc_bucket[root_dist] == index into *buckets of the net for that ply
    // Accumulators are only computed when a position is really evaluated (most
    // nodes never are): each ply remembers what its move changed.
    std::vector<MoveDelta> deltas;               // deltas[ply]: how ply differs from ply - 1
    std::vector<std::array<bool, 2>> ready;      // ready[ply][perspective]: acc_stack[ply] is filled in
    // history[side][from][to]: how often this quiet move caused a cutoff
    // recently (and how often it was tried first in vain)
    int16_t history[2][64][64]{};
    // ---- draws by repetition ----
    std::vector<uint64_t> game_keys;             // positions of the game before the searched one, oldest first
    std::array<uint64_t, ACC_STACK_SIZE> path_keys{};  // path_keys[ply]: position at that ply of the current line
    std::array<int, ACC_STACK_SIZE> reversible{};      // plies back to the last capture, pawn or null move
    std::array<bool, ACC_STACK_SIZE> after_null{};     // this ply was reached by a null move
    const std::vector<std::uint16_t>* analysis = nullptr;  // see nnue_search_set_analysis()
    int last_completed_depth = 0;
    int last_score = NNUE_NO_SCORE;
    int max_depth = 64;  // iterative deepening stops here (fixed-depth searches)
    uint64_t node_limit = 0;  // 0 = none; else the search stops after this many nodes
    int iteration_depth = 1;  // the depth of the running iteration
#ifdef NNUE_CONT_HISTORY
    // moved[ply]: piece and target square of the move that led to ply, -1 after
    // a null move and at the root. continuation[n]: how good a quiet move was
    // as the answer to the move n + 1 plies earlier.
    std::array<int, ACC_STACK_SIZE> moved{};
    std::vector<int16_t> continuation[2];
#endif
#ifdef NNUE_SINGULAR
    std::array<int, ACC_STACK_SIZE> excluded{};  // the move a singular test leaves out at this ply
#endif
#ifdef NNUE_IMPROVING
    std::array<int, ACC_STACK_SIZE> static_evals{};
#endif
#ifdef NNUE_CORRECTION_HISTORY
    std::vector<int32_t> correction;  // see "correction history" below
#endif
};

thread_local SearchState S;

// Single-net callers (nnue_search_init_thread(), still the common case) get
// a one-entry bucket list covering the whole range, so the rest of this
// file only has to know about the bucket-aware path, not two parallel
// ones. Lives per-thread (nnue_search_init_thread() is called once per
// search thread) so its address stays valid for that thread's lifetime.
thread_local std::vector<NnueBucket> S_single_bucket_holder;

// Which bucket covers this position - linear scan over (at most a few
// dozen) buckets, called once per move, nowhere near hot enough to matter.
// Returns 0 (not -1) if none match, so a gap that slipped past
// validate_bucket_coverage() degrades to "wrong net for some positions"
// rather than an out-of-bounds access - validate_bucket_coverage() is what
// actually prevents that in practice.
int bucket_for(const chess_board& board) {
    if (S.buckets->size() == 1) return 0;
    const int pieces = piece_count_of(board);
    const int balance = material_balance(board);
    for (std::size_t i = 0; i < S.buckets->size(); ++i)
        if (covers((*S.buckets)[i], pieces, balance)) return static_cast<int>(i);
    return 0;
}

// ---- incremental NNUE accumulator update ---------------------------------
// See toMateTo_nnue.h's header comment. Must run AFTER make_move(board, m,
// st) has already mutated `board` - it reads the moved/captured piece types
// out of `st` (make_move already filled those in) and the board's new king
// squares, rather than needing a separate "before" snapshot.

inline nnue::PieceType to_nnue_piece(PieceType pt) {
    switch (pt) {
        case PAWN:   return nnue::PAWN;
        case KNIGHT: return nnue::KNIGHT;
        case BISHOP: return nnue::BISHOP;
        case ROOK:   return nnue::ROOK;
        case QUEEN:  return nnue::QUEEN;
        default:     return nnue::PAWN; // unreachable: KING is never a tracked feature (caller excludes it)
    }
}

// Fixed-capacity, matching efficiency_check.hpp's "32 active features" bound
// (max 15 non-king pieces per side even with promotions in any realistic
// game; 32 leaves generous headroom without heap-allocating in a hot path).
struct FeatureList {
    std::array<int, 32> idx;
    int n = 0;
    void push(int f) { idx[static_cast<std::size_t>(n++)] = f; }
    const int* begin() const { return idx.data(); }
    const int* end() const { return idx.data() + n; }
};

void collect_features_for(const chess_board* b, nnue::Color perspective, int king_sq, FeatureList& out) {
    out.n = 0;
    auto scan_side = [&](const one_side& side, nnue::Color color) {
        auto scan_bb = [&](Bitboard bb, nnue::PieceType pt) {
            while (bb) {
                int sq = __builtin_ctzll(bb);
                bb &= bb - 1;
                out.push(nnue::feature_index(perspective, sq, pt, color, king_sq));
            }
        };
        scan_bb(side.pawns, nnue::PAWN);
        scan_bb(side.knights, nnue::KNIGHT);
        scan_bb(side.bishop, nnue::BISHOP);
        scan_bb(side.rooks, nnue::ROOK);
        scan_bb(side.queen, nnue::QUEEN);
    };
    scan_side(b->white, nnue::WHITE);
    scan_side(b->black, nnue::BLACK);
}

// Which features the move switches on and off. `board` must already reflect
// the move (make_move already called). `white_moved`: which side made the move
// (board->whites_turn has already been flipped by make_move by this point, so
// it can't be read back off the board itself).
MoveDelta describe_move(const chess_board* board, Move m, const StateInfo& st, bool white_moved) {
    MoveDelta delta{};
    const square from = m.from_sq();
    const square to = m.to_sq();
    const int flag = m.move_flag();
    const nnue::Color mover_color = white_moved ? nnue::WHITE : nnue::BLACK;
    const nnue::Color other_color = white_moved ? nnue::BLACK : nnue::WHITE;
    const int king_sq_white = __builtin_ctzll(board->white.king);
    const int king_sq_black = __builtin_ctzll(board->black.king);

    if (st.moving == KING) {
        // Every feature this side's perspective sees is king-square-relative
        // (see halfkp.hpp) - a king move invalidates all of them, so it is
        // rebuilt from the post-move board rather than patched.
        delta.side[mover_color].rebuild = true;

        // The OTHER perspective's own king didn't move, so it needs only an
        // ordinary incremental patch: the king itself isn't a tracked
        // feature for anyone, but castling's rook move and a king-capture's
        // removed piece both are.
        const nnue::Color other_persp = other_color;
        const int other_king_sq = other_persp == nnue::WHITE ? king_sq_white : king_sq_black;
        PerspectiveDelta& other = delta.side[other_persp];
        if (flag == 3) { // castling - rook squares exactly as make_move derives them
            square rook_from, rook_to;
            if (to > from) { rook_from = to + 1; rook_to = to - 1; } // kingside: h->f
            else { rook_from = to - 2; rook_to = to + 1; }           // queenside: a->d
            other.removed(nnue::feature_index(other_persp, rook_from, nnue::ROOK, mover_color, other_king_sq));
            other.added(nnue::feature_index(other_persp, rook_to, nnue::ROOK, mover_color, other_king_sq));
        } else if (st.captured != NO_PIECE_TYPE) { // plain king move that captures (never en passant/promotion)
            other.removed(nnue::feature_index(other_persp, to, to_nnue_piece(st.captured), other_color,
                                               other_king_sq));
        }
        return delta;
    }

    // Non-king mover: both perspectives see the same physical change, just
    // indexed relative to their own (here: unaffected) king square.
    for (nnue::Color persp : {nnue::WHITE, nnue::BLACK}) {
        const int ksq = persp == nnue::WHITE ? king_sq_white : king_sq_black;
        PerspectiveDelta& d = delta.side[persp];
        if (flag == 1) { // promotion: the pawn disappears, the promoted piece appears
            d.removed(nnue::feature_index(persp, from, nnue::PAWN, mover_color, ksq));
            d.added(nnue::feature_index(persp, to, to_nnue_piece(static_cast<PieceType>(m.promo_piece())),
                                         mover_color, ksq));
        } else {
            d.removed(nnue::feature_index(persp, from, to_nnue_piece(st.moving), mover_color, ksq));
            d.added(nnue::feature_index(persp, to, to_nnue_piece(st.moving), mover_color, ksq));
        }
        if (st.captured != NO_PIECE_TYPE) {
            if (flag == 2) { // en passant - captured pawn is NOT on `to`
                const square cap_sq = static_cast<square>(to + (white_moved ? -8 : 8));
                d.removed(nnue::feature_index(persp, cap_sq, nnue::PAWN, other_color, ksq));
            } else {
                d.removed(nnue::feature_index(persp, to, to_nnue_piece(st.captured), other_color, ksq));
            }
        }
    }
    return delta;
}

// One perspective computed from scratch from the board.
void rebuild_perspective(SearchAcc& acc, nnue::Color persp, const chess_board* board,
                         const nnue::FeatureTransformer<NNUE_ACC_SIZE>& ft) {
    FeatureList feats;
    const int king_sq = __builtin_ctzll(persp == nnue::WHITE ? board->white.king : board->black.king);
    collect_features_for(board, persp, king_sq, feats);
    acc.refresh(ft, persp, feats);
}

// One perspective derived from the parent position's.
inline void apply_delta(SearchAcc& child, const SearchAcc& parent, std::size_t persp, const PerspectiveDelta& d,
                        const nnue::FeatureTransformer<NNUE_ACC_SIZE>& ft) {
    ft.combine(child.values[persp].data(), parent.values[persp].data(), d.add, d.n_add, d.sub, d.n_sub);
}

// `child` becomes the accumulator of the position after the move, from
// `parent` (the position before it) - same steps the search takes, in one go.
void update_accumulator(SearchAcc& child, const SearchAcc& parent, const chess_board* board, Move m,
                        const StateInfo& st, bool white_moved, const nnue::FeatureTransformer<NNUE_ACC_SIZE>& ft) {
    const MoveDelta delta = describe_move(board, m, st, white_moved);
    for (nnue::Color persp : {nnue::WHITE, nnue::BLACK}) {
        if (delta.side[persp].rebuild) rebuild_perspective(child, persp, board, ft);
        else apply_delta(child, parent, persp, delta.side[persp], ft);
    }
}

inline const nnue::FeatureTransformer<NNUE_ACC_SIZE>& transformer_at(std::size_t slot) {
    return (*S.buckets)[static_cast<std::size_t>(S.acc_bucket[slot])].net->feature_transformer;
}

// Fills in acc_stack[slot], starting from the nearest ply above that already
// has it. All plies in between use the same net: a move into another bucket
// rebuilds at once (see search_make_move).
inline void materialize(std::size_t slot) {
    for (std::size_t persp = 0; persp < 2; ++persp) {
        if (S.ready[slot][persp]) continue;
        std::size_t from = slot;
        while (from > 0 && !S.ready[from][persp]) --from;
        const nnue::FeatureTransformer<NNUE_ACC_SIZE>& ft = transformer_at(slot);
        for (std::size_t ply = from + 1; ply <= slot; ++ply) {
            apply_delta(S.acc_stack[ply], S.acc_stack[ply - 1], persp, S.deltas[ply].side[persp], ft);
            S.ready[ply][persp] = true;
        }
    }
}

inline int nnue_eval(const chess_board* board, int root_dist) {
    const std::size_t slot = std::min(static_cast<std::size_t>(root_dist), S.acc_stack.size() - 1);
    const nnue::Color side = board->whites_turn ? nnue::WHITE : nnue::BLACK;
    const uint64_t key = calculate_hash(const_cast<chess_board*>(board));
    EvalCacheEntry& cached = S.eval_cache[key & (EVAL_CACHE_SIZE - 1)];
    int value;
    if (cached.key == key) {
        value = cached.value;
    } else {
        materialize(slot);
        // With a shared first layer the accumulator suits every net, so the
        // net is chosen for the position itself (a null move changes the
        // side to move and with it the balance).
        const int bucket = S.shared_ft ? bucket_for(*board) : S.acc_bucket[slot];
        const SearchNet* net = (*S.buckets)[static_cast<std::size_t>(bucket)].net;
        value = static_cast<int>(net->evaluate_cp(S.acc_stack[slot], side));
        cached = {key, value};
    }
#ifdef NNUE_VERIFY_EVAL
    // Test builds only: every single evaluation of the search against one made
    // from scratch with the net the piece count calls for.
    {
        const SearchNet* right =
            (*S.buckets)[static_cast<std::size_t>(bucket_for(*board))].net;
        SearchAcc fresh;
        rebuild_perspective(fresh, nnue::WHITE, board, right->feature_transformer);
        rebuild_perspective(fresh, nnue::BLACK, board, right->feature_transformer);
        const int truth = static_cast<int>(right->evaluate_cp(fresh, side));
        if (truth != value) {
            std::fprintf(stderr, "NNUE_VERIFY_EVAL: search used %d, from scratch %d, ply %d, %s\n", value, truth,
                         root_dist, board_to_fen(*board).c_str());
            std::abort();
        }
    }
#endif
    return value;
}

#ifdef NNUE_TRACE_NODES
// Research builds only (investigation/learn_in_search.py): one line per fully
// searched node into $NNUE_TRACE_FILE, in the order the search finishes them:
// depth;bound;search score;net's own score;in check;best move quiet;fen
static void trace_node(const chess_board& board, int depth, int bound, int score, int static_eval, bool in_check,
                       bool best_is_quiet) {
    static std::FILE* out = [] {
        const char* path = std::getenv("NNUE_TRACE_FILE");
        std::FILE* f = path ? std::fopen(path, "w") : nullptr;
        if (f) std::setvbuf(f, nullptr, _IOLBF, 1 << 16);
        return f;
    }();
    if (out)
        std::fprintf(out, "%d;%d;%d;%d;%d;%d;%s\n", depth, bound, score, static_eval, int(in_check),
                     int(best_is_quiet), board_to_fen(board).c_str());
}
#endif

#ifdef NNUE_CORRECTION_HISTORY
// ---- correction history --------------------------------------------------
// The search learns, while it runs, how far the net tends to be off in
// positions that share something with the current one: the same pawns, the
// same white or black pieces, the same material. Whenever a node's search
// result says something about the net's score, the four matching entries move
// a little towards the difference. Measured offline against Stockfish
// (investigation/learn_in_search.py) this was the best of the methods tried.
// Entries are in 1/256 centipawns and live as long as the game's hash table.
constexpr std::size_t CORRECTION_SIZE = 1 << 14;  // per table and side to move
constexpr int CORRECTION_GRAIN = 256;
constexpr int CORRECTION_TARGET_LIMIT = 150;      // centipawns
constexpr int CORRECTION_MAX_SCORE = 3000;        // beyond: about mate, not about the eval

struct CorrectionSlots {
    std::size_t at[4];
};

inline uint64_t mix_bits(uint64_t h, uint64_t value) {
    h ^= value + 0x9e3779b97f4a7c15ULL + (h << 6) + (h >> 2);
    h *= 0xbf58476d1ce4e5b9ULL;
    return h ^ (h >> 31);
}

inline CorrectionSlots correction_slots(const chess_board& board) {
    const auto pieces = [](const one_side& s) {
        return mix_bits(mix_bits(mix_bits(mix_bits(mix_bits(1, s.knights), s.bishop), s.rooks), s.queen), s.king);
    };
    uint64_t material = 0;
    for (const one_side* s : {&board.white, &board.black})
        for (const Bitboard b : {s->pawns, s->knights, s->bishop, s->rooks, s->queen})
            material = (material << 4) | static_cast<uint64_t>(__builtin_popcountll(b));
    const uint64_t keys[4] = {mix_bits(mix_bits(2, board.white.pawns), board.black.pawns), pieces(board.white),
                              pieces(board.black), mix_bits(3, material)};
    CorrectionSlots slots;
    const std::size_t side = board.whites_turn ? 0 : 4;
    for (std::size_t kind = 0; kind < 4; ++kind)
        slots.at[kind] = (side + kind) * CORRECTION_SIZE + (keys[kind] & (CORRECTION_SIZE - 1));
    return slots;
}

inline int32_t* correction_table() {
    if (S.correction.empty()) S.correction.assign(8 * CORRECTION_SIZE, 0);
    return S.correction.data();
}

inline void learn_correction(const chess_board& board, int depth, int difference) {
    int32_t* table = correction_table();
    const CorrectionSlots slots = correction_slots(board);
    int total = 0;
    for (const std::size_t at : slots.at) total += table[at];
    const int target = std::clamp(difference, -CORRECTION_TARGET_LIMIT, CORRECTION_TARGET_LIMIT) * CORRECTION_GRAIN;
    // a quarter (four tables) of 0.3 of what is still missing, less near the leaves
    const int step = (target - total) * 3 * std::min(6, depth + 1) / (10 * 6 * 4);
    for (const std::size_t at : slots.at) table[at] += step;
}
#endif

// The evaluation the search works with: the net's score, corrected by what the
// search has learned (if built with correction history).
inline int search_eval(const chess_board* board, int root_dist) {
    const int raw = nnue_eval(board, root_dist);
#ifdef NNUE_CORRECTION_HISTORY
    const int32_t* table = correction_table();
    int total = 0;
    for (const std::size_t at : correction_slots(*board).at) total += table[at];
    return raw + total / CORRECTION_GRAIN;
#else
    return raw;
#endif
}

// ---- draws and mate scores ----------------------------------------------

// A mate score says "mate N plies from the root". The same position can be
// reached at another ply, so the hash table stores "mate N plies from HERE".
constexpr int MATE_BOUND = 99998 - 1000;
inline int score_to_tt(int score, int ply) {
    return score > MATE_BOUND ? score + ply : score < -MATE_BOUND ? score - ply : score;
}
inline int score_from_tt(int score, int ply) {
    return score > MATE_BOUND ? score - ply : score < -MATE_BOUND ? score + ply : score;
}

// Does the position at `ply` count as a draw by repetition? Once is enough if
// the earlier occurrence lies inside the searched line (whoever could repeat
// it once can do it again); positions from the game up to and including the
// searched one must have occurred twice before, as in the rules.
bool is_repetition(int ply, uint64_t key) {
    const int limit = S.reversible[static_cast<std::size_t>(ply)];
    int earlier_in_game = 0;
    for (int back = 4; back <= limit; back += 2) {
        const int then = ply - back;
        if (then > 0) {
            if (S.path_keys[static_cast<std::size_t>(then)] == key) return true;
        } else if (then == 0) {
            if (S.path_keys[0] == key) ++earlier_in_game;
        } else {
            const long index = static_cast<long>(S.game_keys.size()) + then;
            if (index < 0) break;
            if (S.game_keys[static_cast<std::size_t>(index)] == key) ++earlier_in_game;
        }
        if (earlier_in_game >= 2) return true;
    }
    return false;
}

inline bool out_of_time() {
    if ((++S.nodes & 2047) == 0 && std::chrono::steady_clock::now() >= S.deadline) S.stop = true;
    if (S.node_limit && S.nodes >= S.node_limit) S.stop = true;
    return S.stop;
}

inline void store_killer(int ply, Move m) {
    if (ply >= MAX_PLY) return;
    if (S.killers[ply][0].move != m.move) {
        S.killers[ply][1] = S.killers[ply][0];
        S.killers[ply][0] = m;
    }
}

// Moves a history entry towards +-HISTORY_LIMIT; the pull back grows with the
// size of the entry, so old results fade and it can never leave the range.
inline void pull_towards(int16_t& entry, int bonus) {
    entry = static_cast<int16_t>(entry + bonus - entry * std::abs(bonus) / HISTORY_LIMIT);
}

inline void add_history(bool white, Move m, int bonus) {
    pull_towards(S.history[white ? 1 : 0][m.from_sq()][m.to_sq()], bonus);
}

#ifdef NNUE_CONT_HISTORY
constexpr std::size_t MOVE_KINDS = 2 * 7 * 64;  // colour x piece type x square

inline int move_kind(bool white, PieceType piece, int to) {
    return ((white ? 0 : 7) + static_cast<int>(piece)) * 64 + to;
}

// The two continuation entries of a quiet move `kind` played at `ply`, or
// nullptr where there is no earlier move to answer.
inline std::array<int16_t*, 2> continuation_entries(int ply, int kind) {
    std::array<int16_t*, 2> entries{nullptr, nullptr};
    for (int back = 0; back < 2; ++back) {
        if (ply - back < 0 || ply - back >= ACC_STACK_SIZE) continue;
        const int earlier = S.moved[static_cast<std::size_t>(ply - back)];
        if (earlier < 0) continue;
        if (S.continuation[back].empty()) S.continuation[back].assign(MOVE_KINDS * MOVE_KINDS, 0);
        entries[static_cast<std::size_t>(back)] =
            &S.continuation[back][static_cast<std::size_t>(earlier) * MOVE_KINDS + static_cast<std::size_t>(kind)];
    }
    return entries;
}

inline void add_continuation(const chess_board& board, int ply, Move m, int bonus) {
    const one_side& me = board.whites_turn ? board.white : board.black;
    const int kind = move_kind(board.whites_turn, piece_on(me, m.from_sq()), m.to_sq());
    for (int16_t* entry : continuation_entries(ply, kind))
        if (entry) pull_towards(*entry, bonus);
}
#endif

struct OrderedMove {
    Move move;
    PieceType victim;
    int score;
};

inline void pick_best(OrderedMove* list, int i, int n) {
    int best = i;
    for (int j = i + 1; j < n; ++j)
        if (list[j].score > list[best].score) best = j;
    if (best != i) std::swap(list[i], list[best]);
}

inline int score_captures(OrderedMove* list, int n, const Move* begin, const Move* end, const one_side& us,
                           const one_side& them, int tt_move) {
    for (const Move* m = begin; m != end; ++m) {
        const int flag = m->move_flag();
        const PieceType attacker = piece_on(us, m->from_sq());
        const PieceType victim = piece_on(them, m->to_sq());
        const PieceType v = (flag == 2) ? PAWN : victim;

        int s = SCORE_CAPTURE + PIECE_VALUE[v] * 256 - PIECE_VALUE[attacker];
        if (flag == 1 && m->promo_piece() == QUEEN) s += 100000;
        if (m->move == tt_move) s = SCORE_TT;

        list[n++] = {*m, victim, s};
    }
    return n;
}

inline int build_move_list(OrderedMove* list, const MoveStacks& ms, const chess_board* b, int ply, int tt_move) {
    const one_side& us = b->whites_turn ? b->white : b->black;
    const one_side& them = b->whites_turn ? b->black : b->white;

    int n = score_captures(list, 0, ms.capture_moves, ms.capture_end, us, them, tt_move);

    const int k1 = (ply < MAX_PLY) ? S.killers[ply][0].move : 0;
    const int k2 = (ply < MAX_PLY) ? S.killers[ply][1].move : 0;

    const auto& history = S.history[b->whites_turn ? 1 : 0];
    for (const Move* m = ms.normal_moves; m != ms.normal_end; ++m) {
        const int flag = m->move_flag();
        int s;
        if (flag == 1) s = (m->promo_piece() == QUEEN) ? SCORE_PROMO_Q : SCORE_UNDERPROMOTION;
        else if (m->move == k1) s = SCORE_KILLER1;
        else if (m->move == k2) s = SCORE_KILLER2;
        else {
            s = history[m->from_sq()][m->to_sq()];
#ifdef NNUE_CONT_HISTORY
            const int kind = move_kind(b->whites_turn, piece_on(us, m->from_sq()), m->to_sq());
            for (const int16_t* entry : continuation_entries(ply, kind))
                if (entry) s += *entry;
#endif
        }
        if (m->move == tt_move) s = SCORE_TT;
        list[n++] = {*m, NO_PIECE_TYPE, s};
    }
    return n;
}

} // namespace

std::string validate_bucket_coverage(std::vector<NnueBucket> buckets) {
    if (buckets.empty()) return "keine Buckets angegeben";
    for (const NnueBucket& b : buckets)
        if (!b.net) return "Bucket " + std::to_string(b.min_pieces) + "-" + std::to_string(b.max_pieces) +
                            " hat kein geladenes Netz";
    const bool by_balance = std::any_of(buckets.begin(), buckets.end(), [](const NnueBucket& b) {
        return b.abs_diff || b.min_diff > -999 || b.max_diff < 999;
    });
    if (by_balance) {
        // every piece count with every balance: exactly one bucket
        for (int pieces = kMinPieces; pieces <= kMaxPieces; ++pieces)
            for (int balance = -110; balance <= 110; ++balance) {
                const auto found = std::count_if(buckets.begin(), buckets.end(), [&](const NnueBucket& b) {
                    return covers(b, pieces, balance);
                });
                if (found != 1)
                    return std::string(found ? "Ueberlappung" : "Luecke") + " bei " + std::to_string(pieces) +
                           " Figuren und Materialunterschied " + std::to_string(balance);
            }
        return "";
    }
    std::sort(buckets.begin(), buckets.end(), [](const NnueBucket& a, const NnueBucket& b) {
        return a.min_pieces < b.min_pieces;
    });
    if (buckets.front().min_pieces != kMinPieces)
        return "Abdeckung beginnt bei " + std::to_string(buckets.front().min_pieces) + " Figuren, muss aber bei " +
               std::to_string(kMinPieces) + " beginnen";
    for (std::size_t i = 0; i + 1 < buckets.size(); ++i) {
        if (buckets[i].max_pieces + 1 < buckets[i + 1].min_pieces)
            return "Luecke zwischen " + std::to_string(buckets[i].max_pieces) + " und " +
                   std::to_string(buckets[i + 1].min_pieces) + " Figuren - nicht abgedeckt";
        if (buckets[i].max_pieces >= buckets[i + 1].min_pieces)
            return "Ueberlappung: Bucket " + std::to_string(buckets[i].min_pieces) + "-" +
                   std::to_string(buckets[i].max_pieces) + " und " + std::to_string(buckets[i + 1].min_pieces) + "-" +
                   std::to_string(buckets[i + 1].max_pieces);
    }
    if (buckets.back().max_pieces != kMaxPieces)
        return "Abdeckung endet bei " + std::to_string(buckets.back().max_pieces) + " Figuren, muss aber bei " +
               std::to_string(kMaxPieces) + " enden";
    return "";
}

bool parse_bucket_range(const std::string& text, NnueBucket& out) {
    try {
        const auto at = text.find('@');
        const std::string pieces = text.substr(0, at);
        const auto dash = pieces.find('-');
        if (dash == std::string::npos) return false;
        out.min_pieces = std::stoi(pieces.substr(0, dash));
        out.max_pieces = std::stoi(pieces.substr(dash + 1));
        out.min_diff = -999;
        out.max_diff = 999;
        out.abs_diff = false;
        if (at == std::string::npos) return true;
        std::string diff = text.substr(at + 1);
        if (!diff.empty() && diff[0] == '~') {
            out.abs_diff = true;
            diff.erase(0, 1);
        }
        const auto dots = diff.find("..");
        if (dots == std::string::npos) return false;
        out.min_diff = std::stoi(diff.substr(0, dots));
        out.max_diff = std::stoi(diff.substr(dots + 2));
        return out.min_diff <= out.max_diff;
    } catch (const std::exception&) {
        return false;
    }
}

bool nnue_buckets_share_transformer(const std::vector<NnueBucket>& buckets) {
    for (const NnueBucket& b : buckets)
        if (b.net != buckets.front().net &&
            (b.net->feature_transformer.biases != buckets.front().net->feature_transformer.biases ||
             b.net->feature_transformer.weights != buckets.front().net->feature_transformer.weights))
            return false;
    return true;
}

namespace {
// quiescence() uses pesto_piece_value() for delta pruning. Its tables are
// filled by pesto_init_tables(); without that call every piece is worth 0 and
// every non-promotion capture gets pruned as soon as the side to move is
// DELTA_MARGIN below alpha. Done here so no program using this search can
// forget it.
void ensure_pruning_tables() {
    static std::once_flag once;
    std::call_once(once, [] { pesto_init_tables(); });
}
} // namespace

void nnue_search_init_thread(const SearchNet* net) {
    ensure_pruning_tables();
    S_single_bucket_holder.assign(1, NnueBucket{kMinPieces, kMaxPieces, net});
    S.buckets = &S_single_bucket_holder;
    S.shared_ft = true;
    S.acc_stack.assign(ACC_STACK_SIZE, SearchAcc{});
    S.acc_bucket.assign(ACC_STACK_SIZE, 0);
    S.deltas.assign(ACC_STACK_SIZE, MoveDelta{});
    S.ready.assign(ACC_STACK_SIZE, {false, false});
    S.eval_cache.assign(EVAL_CACHE_SIZE, EvalCacheEntry{});
}

void nnue_search_init_thread_buckets(const std::vector<NnueBucket>* buckets) {
    ensure_pruning_tables();
    S.buckets = buckets;
    // Comparing the first layers takes a moment: only when the nets change.
    thread_local std::vector<const SearchNet*> compared;
    thread_local bool compared_shared = false;
    std::vector<const SearchNet*> wanted;
    for (const NnueBucket& b : *buckets) wanted.push_back(b.net);
    if (wanted != compared) {
        compared_shared = nnue_buckets_share_transformer(*buckets);
        compared = wanted;
    }
    S.shared_ft = compared_shared;
#ifdef NNUE_NO_SHARED_FT
    S.shared_ft = false;  // for comparing: rebuild on every change of bucket
#endif
    S.eval_cache.assign(EVAL_CACHE_SIZE, EvalCacheEntry{});
    S.acc_stack.assign(ACC_STACK_SIZE, SearchAcc{});
    S.acc_bucket.assign(ACC_STACK_SIZE, 0);
    S.deltas.assign(ACC_STACK_SIZE, MoveDelta{});
    S.ready.assign(ACC_STACK_SIZE, {false, false});
}

void nnue_search_set_root(const chess_board& board) {
    const int bucket = bucket_for(board);
    const SearchNet* net = (*S.buckets)[static_cast<std::size_t>(bucket)].net;
    FeatureList feats;
    const int king_sq_white = __builtin_ctzll(board.white.king);
    const int king_sq_black = __builtin_ctzll(board.black.king);
    collect_features_for(&board, nnue::WHITE, king_sq_white, feats);
    S.acc_stack[0].refresh(net->feature_transformer, nnue::WHITE, feats);
    collect_features_for(&board, nnue::BLACK, king_sq_black, feats);
    S.acc_stack[0].refresh(net->feature_transformer, nnue::BLACK, feats);
    S.acc_bucket[0] = bucket;
    S.ready[0] = {true, true};
    chess_board copy = board;
    S.path_keys[0] = calculate_hash(&copy);
    S.reversible[0] = board.halve_move_counter;
#ifdef NNUE_CONT_HISTORY
    S.moved[0] = -1;
#endif
#ifdef NNUE_SINGULAR
    S.excluded.fill(0);
#endif
#ifdef NNUE_IMPROVING
    S.static_evals.fill(NNUE_NO_SCORE);
#endif
}

#ifdef NNUE_DEBUG_LEGALITY
// Independent (no magic bitboards) re-check, same as tests/test_move_
// legality.cpp - duplicated here rather than shared so this stays a single
// self-contained #ifdef block that costs nothing when NNUE_DEBUG_LEGALITY
// isn't defined. Only used to hunt the "king sometimes missing" report -
// not meant to stay compiled into normal builds (it's not free: one full
// attack re-scan per move).
bool debug_square_attacked_bruteforce(const chess_board& b, int target, bool by_white) {
    const one_side& atk = by_white ? b.white : b.black;
    const int tf = target % 8, tr = target / 8;
    auto has = [&](Bitboard bb, int f, int r) {
        if (f < 0 || f > 7 || r < 0 || r > 7) return false;
        return ((bb >> (r * 8 + f)) & 1ULL) != 0;
    };
    if (by_white) {
        if (has(atk.pawns, tf - 1, tr - 1) || has(atk.pawns, tf + 1, tr - 1)) return true;
    } else {
        if (has(atk.pawns, tf - 1, tr + 1) || has(atk.pawns, tf + 1, tr + 1)) return true;
    }
    static const int kd[8][2] = {{1, 2}, {2, 1}, {2, -1}, {1, -2}, {-1, -2}, {-2, -1}, {-2, 1}, {-1, 2}};
    for (auto& d : kd)
        if (has(atk.knights, tf + d[0], tr + d[1])) return true;
    for (int df = -1; df <= 1; ++df)
        for (int dr = -1; dr <= 1; ++dr)
            if ((df || dr) && has(atk.king, tf + df, tr + dr)) return true;
    const Bitboard occ = b.complete_board;
    auto ray = [&](int df, int dr, Bitboard mask) -> bool {
        int f = tf + df, r = tr + dr;
        while (f >= 0 && f < 8 && r >= 0 && r < 8) {
            const int sq = r * 8 + f;
            const Bitboard bit = 1ULL << sq;
            if (occ & bit) return (mask & bit) != 0;
            f += df;
            r += dr;
        }
        return false;
    };
    const Bitboard diag = atk.bishop | atk.queen;
    if (ray(1, 1, diag) || ray(1, -1, diag) || ray(-1, 1, diag) || ray(-1, -1, diag)) return true;
    const Bitboard orth = atk.rooks | atk.queen;
    if (ray(1, 0, orth) || ray(-1, 0, orth) || ray(0, 1, orth) || ray(0, -1, orth)) return true;
    return false;
}

void debug_check_legality(const chess_board& before, const chess_board& after, Move m, bool white_moved) {
    if (__builtin_popcountll(after.white.king) != 1 || __builtin_popcountll(after.black.king) != 1) {
        std::fprintf(stderr, "\n=== NNUE_DEBUG_LEGALITY: a king disappeared ===\nFEN before: %s\nmove: %s\n",
                      board_to_fen(before).c_str(), m.move_to_string(before.whites_turn).c_str());
        std::abort();
    }
    const int mover_king_sq = white_moved ? __builtin_ctzll(after.white.king) : __builtin_ctzll(after.black.king);
    if (debug_square_attacked_bruteforce(after, mover_king_sq, !white_moved)) {
        std::fprintf(stderr,
                      "\n=== NNUE_DEBUG_LEGALITY: move left the mover's own king in check ===\n"
                      "FEN before: %s\nmove: %s\n",
                      board_to_fen(before).c_str(), m.move_to_string(before.whites_turn).c_str());
        std::abort();
    }
}
#endif

// Applies `move` to `board` (make_move) AND records for ply root_dist+1 what
// the accumulator needs: which features changed (computed later, only if the
// position is evaluated - see materialize()), or a rebuild right away where it
// cannot be derived from the parent. Every make_move call site in this file
// goes through this wrapper instead of calling make_move directly.
inline void search_make_move(chess_board* board, Move m, StateInfo& st, int root_dist) {
    const bool white_moved = board->whites_turn;
#ifdef NNUE_DEBUG_LEGALITY
    const chess_board before = *board;
#endif
    make_move(board, m, st);
#ifdef NNUE_DEBUG_LEGALITY
    debug_check_legality(before, *board, m, white_moved);
#endif
    const std::size_t child_slot = static_cast<std::size_t>(root_dist + 1);
    if (child_slot < S.acc_stack.size()) {
        const std::size_t parent_slot = static_cast<std::size_t>(root_dist);
        S.reversible[child_slot] = board->halve_move_counter == 0 ? 0 : S.reversible[parent_slot] + 1;
        S.after_null[child_slot] = false;
        const int new_bucket = bucket_for(*board);
        MoveDelta& delta = S.deltas[child_slot];
        delta = describe_move(board, m, st, white_moved);
#ifdef NNUE_CONT_HISTORY
        const one_side& mover = white_moved ? board->white : board->black;
        S.moved[child_slot] = move_kind(white_moved, piece_on(mover, m.to_sq()), m.to_sq());
#endif
        S.acc_bucket[child_slot] = new_bucket;
        if (!S.shared_ft && new_bucket != S.acc_bucket[parent_slot]) {
            // Crossed into a different bucket's net (multi-bucket setups
            // only). Accumulators of different nets aren't compatible, so
            // both perspectives are rebuilt whatever the move was.
            delta.side[0].rebuild = true;
            delta.side[1].rebuild = true;
        }
        for (nnue::Color persp : {nnue::WHITE, nnue::BLACK}) {
            // a rebuild needs the board as it is now, so it cannot wait
            if (delta.side[persp].rebuild)
                rebuild_perspective(S.acc_stack[child_slot], persp, board, transformer_at(child_slot));
            S.ready[child_slot][persp] = delta.side[persp].rebuild;
        }
    }
    // If the (pathological, practically unreachable within any real time
    // budget - see the .h's ACC_STACK_SIZE comment) search line exceeds the
    // stack's headroom, the eval at that ply would read stale/wrong data;
    // out_of_time()'s node-count-based deadline check makes actually
    // reaching that depth within a normal search essentially impossible.
}

inline void search_undo_move(chess_board* board, Move m, const StateInfo& st) { undo_move(board, m, st); }

bool nnue_search_debug_check_move(chess_board* board, Move m) {
    const bool white_moved = board->whites_turn;
    const SearchNet* net = (*S.buckets)[static_cast<std::size_t>(S.acc_bucket[0])].net;
    StateInfo st;
    const SearchAcc parent = S.acc_stack[0];
    make_move(board, m, st);

    SearchAcc incremental;
    update_accumulator(incremental, parent, board, m, st, white_moved, net->feature_transformer);

    SearchAcc refreshed;
    FeatureList feats;
    const int ksq_w = __builtin_ctzll(board->white.king);
    const int ksq_b = __builtin_ctzll(board->black.king);
    collect_features_for(board, nnue::WHITE, ksq_w, feats);
    refreshed.refresh(net->feature_transformer, nnue::WHITE, feats);
    collect_features_for(board, nnue::BLACK, ksq_b, feats);
    refreshed.refresh(net->feature_transformer, nnue::BLACK, feats);

    S.acc_stack[0] = incremental; // carry forward so the next call continues the same game

    return incremental.values == refreshed.values;
}

// ============================================================
//  Root
// ============================================================
std::string alpha_beta_tt_toMateTo(std::string fen, double time_limit) {
    chess_board board;
    setup_fen_position(board, fen);
    nnue_search_set_root(board);
    S.last_completed_depth = 0;
    S.last_score = NNUE_NO_SCORE;
    S.nodes = 0;
    // the history given for this search must not leak into the next one
    struct ForgetHistory {
        ~ForgetHistory() { S.game_keys.clear(); }
    } forget_history;

    MoveStacks moves;
    find_all_moves(&moves, &board);
    if (moves.empty()) return "";

    Move all_moves[256];
    int count = 0;
    for (Move* m = moves.capture_moves; m != moves.capture_end; ++m) all_moves[count++] = *m;
    for (Move* m = moves.normal_moves; m != moves.normal_end; ++m) all_moves[count++] = *m;

    if (S.analysis) {
        int kept = 0;
        for (int i = 0; i < count; ++i)
            if (std::find(S.analysis->begin(), S.analysis->end(), all_moves[i].move) == S.analysis->end())
                all_moves[kept++] = all_moves[i];
        count = kept;
        if (count == 0) return "";
    }

    if (count == 1 && !S.analysis) return all_moves[0].move_to_string(board.whites_turn);

    // Tablebase root probe - see tablebase.h's header comment. Cheap
    // relative to a whole search, so this runs unconditionally on every
    // move; tablebase_probe_root() itself is the fast no-op when the
    // position isn't covered (too many pieces, castling rights still held,
    // or no tablebase loaded at all).
    if (!S.analysis) {
        Move tb_move;
        unsigned tb_wdl;
        if (tablebase_probe_root(board, tb_move, tb_wdl)) {
            S.last_completed_depth = 0;
            return tb_move.move_to_string(board.whites_turn);
        }
    }

    for (int p = 0; p < MAX_PLY; ++p) {
        S.killers[p][0] = Move{};
        S.killers[p][1] = Move{};
    }
    S.nodes = 0;
    S.stop = false;

    const auto start = std::chrono::steady_clock::now();
    S.deadline =
        start + std::chrono::duration_cast<std::chrono::steady_clock::duration>(std::chrono::duration<double>(time_limit));

    int scores[256]{};
    int order[256];

    Move best_move = all_moves[0];

    for (int depth = 1; depth <= S.max_depth; ++depth) {
        S.iteration_depth = depth;
        // The window the root moves are searched with. Normally everything.
        int window_low = ALPHA_START, window_high = BETA_START;
#ifdef NNUE_ASPIRATION
        // Aspiration window: the score rarely moves far between two depths, and
        // a narrow window cuts off much more. A score outside it is only a
        // bound, so that depth is searched again with a wider one.
        int delta = ASPIRATION_DELTA;
        if (depth >= ASPIRATION_MIN_DEPTH && S.last_score != NNUE_NO_SCORE && std::abs(S.last_score) < MATE_BOUND) {
            window_low = std::max(S.last_score - delta, ALPHA_START);
            window_high = std::min(S.last_score + delta, BETA_START);
        }
#endif
        int best_score = ALPHA_START;
        Move iter_best = best_move;

        for (;;) {  // once, unless the score falls outside the window
            for (int i = 0; i < count; ++i) order[i] = i;

            if (depth > 1) {
                std::stable_sort(order, order + count, [&](int a, int b) {
                    const bool a_best = all_moves[a].move == best_move.move;
                    const bool b_best = all_moves[b].move == best_move.move;
                    if (a_best != b_best) return a_best;
                    return scores[a] > scores[b];
                });
            }

            int alpha = window_low;
            const int beta = window_high;
            best_score = ALPHA_START;
            iter_best = best_move;

            for (int i = 0; i < count; ++i) {
                const int index = order[i];
                const Move move = all_moves[index];

                StateInfo st;
                search_make_move(&board, move, st, 0);

                int score;
                if (i == 0) {
                    score = -alpha_beta(&board, depth - 1, -beta, -alpha, 1);
                } else {
                    score = -alpha_beta(&board, depth - 1, -alpha - 1, -alpha, 1);
                    if (score > alpha && score < beta) score = -alpha_beta(&board, depth - 1, -beta, -alpha, 1);
                }

                search_undo_move(&board, move, st);

                if (S.stop) break;

                scores[index] = score;
                if (score > best_score) {
                    best_score = score;
                    iter_best = move;
                }
                if (score > alpha) alpha = score;
                if (alpha >= beta) break;  // above the window (never with the full one)
            }

            if (S.stop) break;
#ifdef NNUE_ASPIRATION
            if (best_score <= window_low && window_low > ALPHA_START) {  // below: everything may be worse
                window_high = (window_low + window_high) / 2;
                window_low = std::max(best_score - delta, ALPHA_START);
                delta *= 2;
                continue;
            }
            if (best_score >= window_high && window_high < BETA_START) {  // above: this move is better
                best_move = iter_best;
                window_high = std::min(best_score + delta, BETA_START);
                delta *= 2;
                continue;
            }
#endif
            break;
        }

        if (S.stop) {
            // Out of time in the middle of a depth: a move that has already
            // proved better than the previous best (searched first) stands.
            if (best_score > window_low) best_move = iter_best;
            break;
        }

        best_move = iter_best;
        S.last_completed_depth = depth;
        S.last_score = best_score;

        if (best_score > MATE_SCORE - 200) break;

        const double elapsed = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
        if (elapsed >= time_limit) break;
    }

    return best_move.move_to_string(board.whites_turn);
}

// Iterative-deepening depth actually completed by the most recent
// alpha_beta_tt_toMateTo() call on this thread (0 if none yet) - see
// strength_match.cpp, which averages this across all TestEngine moves to
// answer "how deep is it actually searching under this --movetime-ms" (a
// slow/degenerate average here, e.g. always stuck at depth 1-2, is the kind
// of thing that would explain "wins fast games, loses long ones": a time-
// management or contention problem starving the search, not necessarily an
// eval/training problem).
int nnue_search_last_depth() { return S.last_completed_depth; }
void nnue_search_set_analysis(const std::vector<std::uint16_t>* excluded_root_moves) { S.analysis = excluded_root_moves; }
static_assert(MATE_SCORE == NNUE_MATE_SCORE, "the header's mate score must match the search");
void nnue_search_set_game_history(const std::vector<uint64_t>& earlier_keys) { S.game_keys = earlier_keys; }
int nnue_search_last_score() { return S.last_score; }
uint64_t nnue_search_last_nodes() { return S.nodes; }
void nnue_search_set_max_depth(int depth) { S.max_depth = depth < 1 || depth > 64 ? 64 : depth; }
void nnue_search_set_node_limit(uint64_t nodes) { S.node_limit = nodes; }
void nnue_search_clear_tt() {
    std::fill(transposition_table.begin(), transposition_table.end(), TTEntry{});
    std::fill(S.eval_cache.begin(), S.eval_cache.end(), EvalCacheEntry{});
    std::fill(&S.history[0][0][0], &S.history[0][0][0] + 2 * 64 * 64, int16_t(0));
#ifdef NNUE_CORRECTION_HISTORY
    std::fill(S.correction.begin(), S.correction.end(), 0);
#endif
}

int nnue_search_static_eval(const chess_board& board) {
    nnue_search_set_root(board);
    return nnue_eval(&board, 0);
}

// ============================================================
//  Alpha-Beta
// ============================================================
int alpha_beta(chess_board* board, int depth, int alpha, int beta, int root_dist) {
    const uint64_t hash = calculate_hash(board);
    if (root_dist < ACC_STACK_SIZE) {
        S.path_keys[static_cast<std::size_t>(root_dist)] = hash;
        // Draws by rule, checked before the hash table: whether a position is
        // a repetition depends on how it was reached. (Mate on the very move
        // that completes the 50 moves still counts, hence the check test.)
        if (is_repetition(root_dist, hash)) return 0;
        if (board->halve_move_counter >= 100 && !is_in_check(board)) return 0;
    }

#ifdef NNUE_CHECK_EXTENSION
    // A check forces the reply and often starts a sequence the horizon would
    // cut in half: search such positions one ply deeper. The limit keeps long
    // chains of checks from running away.
    if (root_dist < 2 * S.iteration_depth && root_dist < ACC_STACK_SIZE && is_in_check(board)) ++depth;
#endif

    if (depth <= 0) return quiescence(board, alpha, beta, root_dist);
    if (out_of_time()) return 0;

    TTEntry& entry = transposition_table[hash & (TT_SIZE - 1)];
    const TTEntry tt = entry;

#ifdef NNUE_SINGULAR
    // set while this node is searched once more without one move (see below)
    const int excluded = root_dist < ACC_STACK_SIZE ? S.excluded[static_cast<std::size_t>(root_dist)] : 0;
#else
    constexpr int excluded = 0;
#endif

    int tt_move = 0;
    if (tt.key == hash) {
        tt_move = tt.best_move.move;
        if (tt.depth >= depth && !excluded) {
            const int tt_score = score_from_tt(tt.score, root_dist);
            if (tt.flag == LOWERBOUND) {
                if (tt_score >= beta) return tt_score;
            } else if (tt.flag == UPPERBOUND) {
                if (tt_score <= alpha) return tt_score;
            } else {
                return tt_score;
            }
        }
    }

    const int original_alpha = alpha;

    MoveStacks moves;
    find_all_moves(&moves, board);

    if (moves.empty()) {
        if (board->attack_count) return -MATE_SCORE + root_dist;
        return 0;
    }
    const bool in_check = board->attack_count != 0;
    const bool pv_node = beta - alpha > 1;

    // Without a move from the hash table the ordering here is poor; a slightly
    // shallower search finds one, and the next iteration profits from it.
    if (depth >= 4 && tt_move == 0) --depth;

    OrderedMove list[256];
    const one_side& me = board->whites_turn ? board->white : board->black;
    const bool has_pieces = (me.knights | me.bishop | me.rooks | me.queen) != 0;

    // Pruning from the static evaluation is only allowed where a surprise is
    // unlikely to matter: not in the principal variation, not in check, and
    // not when the window is about mate.
    const bool prunable = !pv_node && !in_check && beta < MATE_BOUND && beta > -MATE_BOUND &&
                          root_dist < ACC_STACK_SIZE;
    int eval = 0;
    int improving_plies = 0;  // 1 if the side to move stands better than two plies ago
#ifdef NNUE_IMPROVING
    bool improving = true;    // unknown counts as improving: the careful side for late-move pruning
    if (root_dist < ACC_STACK_SIZE) S.static_evals[static_cast<std::size_t>(root_dist)] = NNUE_NO_SCORE;
#endif
    if (prunable) {
        eval = search_eval(board, root_dist);
#ifdef NNUE_IMPROVING
        S.static_evals[static_cast<std::size_t>(root_dist)] = eval;
        if (root_dist >= 2) {
            const int before = S.static_evals[static_cast<std::size_t>(root_dist - 2)];
            if (before != NNUE_NO_SCORE) {
                improving = eval > before;
                improving_plies = improving ? 1 : 0;
            }
        }
#endif
        // a stored search result is a better estimate than the net alone
        if (tt.key == hash) {
            const int stored = score_from_tt(tt.score, root_dist);
            if (std::abs(stored) < MATE_BOUND &&
                (tt.flag == EXACT || (tt.flag == LOWERBOUND && stored > eval) ||
                 (tt.flag == UPPERBOUND && stored < eval)))
                eval = stored;
        }
        // so far above beta that a few moves cannot make up for it
        if (depth <= 6 && !excluded && eval - REVERSE_FUTILITY_MARGIN * (depth - improving_plies) >= beta) return beta;
    }

    // Null move: if even passing keeps the score above beta, a real move will too.
    if (prunable && depth >= 3 && has_pieces && eval >= beta && !excluded &&
        !S.after_null[static_cast<std::size_t>(root_dist)]) {
        const square old_ep = board->ep_square;
        board->ep_square = SQ_NONE;
        board->whites_turn = !board->whites_turn;

        // Null move doesn't touch any piece: the child ply is "same pieces,
        // other side to move", i.e. an empty change to this ply's
        // accumulator. The bucket label has to travel with it: without it
        // the child ply keeps the label some earlier line left there, and a
        // different bucket's net then reads this accumulator.
        const std::size_t slot = static_cast<std::size_t>(root_dist);
        const std::size_t child_slot = static_cast<std::size_t>(root_dist + 1);
        if (child_slot < S.acc_stack.size()) {
            S.deltas[child_slot] = MoveDelta{};
            S.acc_bucket[child_slot] = S.acc_bucket[slot];
            S.ready[child_slot] = {false, false};
            S.reversible[child_slot] = 0;  // no repetition reaches back across a null move
            S.after_null[child_slot] = true;
#ifdef NNUE_CONT_HISTORY
            S.moved[child_slot] = -1;
#endif
        }

        const int R = 3 + depth / 4 + std::min(3, (eval - beta) / 200);
        const int score = -alpha_beta(board, depth - 1 - R, -beta, -beta + 1, root_dist + 1);

        board->whites_turn = !board->whites_turn;
        board->ep_square = old_ep;

        if (S.stop) return 0;
        if (score >= beta) return beta;
    }

#ifdef NNUE_TRACE_NODES
    const bool traced = root_dist < ACC_STACK_SIZE;
    const int traced_eval = traced ? nnue_eval(board, root_dist) : 0;
#endif

    int tt_move_extension = 0;
#ifdef NNUE_SINGULAR
    // Singular extension: is the stored move the only good one here? Search all
    // the others with a window a margin below its score. If none reaches it,
    // the stored move decides this node - look one ply deeper into it. If even
    // that window lies above beta, a second good move exists and the node can
    // be cut off.
    if (!excluded && depth >= 7 && tt_move != 0 && tt.key == hash && tt.depth >= depth - 3 &&
        tt.flag != UPPERBOUND && root_dist < ACC_STACK_SIZE && root_dist < 2 * S.iteration_depth) {
        const int stored = score_from_tt(tt.score, root_dist);
        if (std::abs(stored) < MATE_BOUND) {
            const int singular_beta = stored - 2 * depth;
            S.excluded[static_cast<std::size_t>(root_dist)] = tt_move;
            const int others = alpha_beta(board, (depth - 1) / 2, singular_beta - 1, singular_beta, root_dist);
            S.excluded[static_cast<std::size_t>(root_dist)] = 0;
            if (S.stop) return 0;
            if (others < singular_beta) tt_move_extension = 1;
            else if (!pv_node && singular_beta >= beta) return beta;
        }
    }
#endif

    const int n = build_move_list(list, moves, board, root_dist, tt_move);
    const Bitboard enemy_occ = board->whites_turn ? board->black.side_all : board->white.side_all;

    int best_score = ALPHA_START;
    Move best_move{};
    bool cutoff = false;
    const bool mover_is_white = board->whites_turn;
    Move quiets_tried[64];
    int quiet_count = 0;

    for (int i = 0; i < n; ++i) {
        pick_best(list, i, n);
        const Move move = list[i].move;

        const int flag = move.move_flag();
        const bool quiet = !((enemy_occ >> move.to_sq()) & 1ULL) && flag != 2 && flag != 1;

        // only once a move has been found that does not get mated
        const bool may_skip = prunable && quiet && i > 0 && best_score > -MATE_BOUND;
        // late quiet moves at low depth practically never turn out best
#ifdef NNUE_IMPROVING
        const int late_move_count = improving ? 4 + depth * depth : (4 + depth * depth) * 2 / 3;
#else
        const int late_move_count = 4 + depth * depth;
#endif
        if (may_skip && depth <= 6 && i >= late_move_count) continue;
        if (move.move == excluded) continue;

        StateInfo st;
        search_make_move(board, move, st, root_dist);
        const bool gives_check = quiet && is_in_check(board);

        // too far below alpha for a quiet move to matter this close to the leaves
        if (may_skip && !gives_check && depth <= 6 && eval + FUTILITY_BASE + FUTILITY_PER_PLY * depth <= alpha) {
            search_undo_move(board, move, st);
            continue;
        }

        int score;
        const int extension = move.move == tt_move ? tt_move_extension : 0;
        if (i == 0) {
            score = -alpha_beta(board, depth - 1 + extension, -beta, -alpha, root_dist + 1);
        } else {
            // Late move reductions: late quiet moves that are no killers are
            // first looked at less deeply. (A log(depth)*log(move) table with
            // history adjustments was tried and lost against this rule.)
            const int r = (quiet && !in_check && depth >= 3 && i >= 3 && list[i].score < SCORE_KILLER2)
                              ? (i >= 8 ? 2 : 1)
                              : 0;
            score = -alpha_beta(board, depth - 1 - r, -alpha - 1, -alpha, root_dist + 1);
            if (score > alpha && r > 0) score = -alpha_beta(board, depth - 1, -alpha - 1, -alpha, root_dist + 1);
            if (score > alpha && score < beta) score = -alpha_beta(board, depth - 1, -beta, -alpha, root_dist + 1);
        }

        search_undo_move(board, move, st);

        if (S.stop) return 0;

        if (score > best_score) {
            best_score = score;
            best_move = move;
        }
        if (score > alpha) alpha = score;

        if (alpha >= beta) {
            cutoff = true;
            if (quiet) {
                store_killer(root_dist, move);
                const int bonus = std::min(16 * depth * depth + 32 * depth, 1600);
                add_history(mover_is_white, move, bonus);
                for (int q = 0; q < quiet_count; ++q) add_history(mover_is_white, quiets_tried[q], -bonus);
#ifdef NNUE_CONT_HISTORY
                add_continuation(*board, root_dist, move, bonus);
                for (int q = 0; q < quiet_count; ++q) add_continuation(*board, root_dist, quiets_tried[q], -bonus);
#endif
            }
            break;
        }
        if (quiet && quiet_count < 64) quiets_tried[quiet_count++] = move;
    }

    TTFlag flag;
    if (cutoff) flag = LOWERBOUND;
    else if (best_score <= original_alpha) flag = UPPERBOUND;
    else flag = EXACT;

#ifdef NNUE_CORRECTION_HISTORY
    // Learn only where the result says something about the net: not in check,
    // not when a capture or promotion decided the node, and not from a bound
    // that lies on the other side of the net's score.
    if (root_dist < ACC_STACK_SIZE && !in_check && !excluded && std::abs(best_score) < CORRECTION_MAX_SCORE) {
        const int move_flag = best_move.move_flag();
        const bool quiet_best = flag == UPPERBOUND || (!((enemy_occ >> best_move.to_sq()) & 1ULL) &&
                                                       move_flag != 2 && move_flag != 1);
        if (quiet_best) {
            const int raw = nnue_eval(board, root_dist);
            if (!(flag == LOWERBOUND && best_score <= raw) && !(flag == UPPERBOUND && best_score >= raw))
                learn_correction(*board, depth, best_score - raw);
        }
    }
#endif

#ifdef NNUE_TRACE_NODES
    if (traced) {
        // when no move reached alpha there is no best move: count that as quiet
        const int move_flag = best_move.move_flag();
        const bool best_is_quiet = flag == UPPERBOUND || (!((enemy_occ >> best_move.to_sq()) & 1ULL) &&
                                                          move_flag != 2 && move_flag != 1);
        trace_node(*board, depth, flag == EXACT ? 0 : (flag == LOWERBOUND ? 1 : 2), best_score, traced_eval, in_check,
                   best_is_quiet);
    }
#endif

    // a search that left a move out says nothing about the position itself
    if (!excluded && (entry.key != hash || entry.depth <= depth)) {
        entry.key = hash;
        entry.best_move = best_move;
        entry.score = score_to_tt(best_score, root_dist);
        entry.depth = depth;
        entry.flag = flag;
    }

    return cutoff ? beta : best_score;
}

// ============================================================
//  Quiescence
// ============================================================
int quiescence(chess_board* board, int alpha, int beta, int root_dist) {
    if (out_of_time()) return 0;

    if (is_in_check(board)) {
        MoveStacks moves;
        find_all_moves(&moves, board);
        if (moves.empty()) return -MATE_SCORE + root_dist;

        OrderedMove list[256];
        const int n = build_move_list(list, moves, board, MAX_PLY, 0);

        for (int i = 0; i < n; ++i) {
            pick_best(list, i, n);
            const Move move = list[i].move;

            StateInfo st;
            search_make_move(board, move, st, root_dist);
            const int score = -quiescence(board, -beta, -alpha, root_dist + 1);
            search_undo_move(board, move, st);

            if (S.stop) return 0;
            if (score >= beta) return beta;
            if (score > alpha) alpha = score;
        }
        return alpha;
    }

    // ---------- Stand-Pat (NNUE, not pesto_eval) ----------
    const int stand_pat = search_eval(board, root_dist);
    // game_phase is still PESTO's - only used below for delta_pruning's
    // rough material-value estimate, not for the actual score (see this
    // file's header comment for why that split is fine).
    const int game_phase = pesto_game_phase(board);

    if (stand_pat >= beta) return beta;
    int local_alpha = alpha;
    if (stand_pat > local_alpha) local_alpha = stand_pat;

    MoveStacks moves;
    find_all_capture_moves(&moves, board);
    if (moves.capture_end == moves.capture_moves) return local_alpha;

    const one_side& us = board->whites_turn ? board->white : board->black;
    const one_side& them = board->whites_turn ? board->black : board->white;

    OrderedMove list[256];
    const int n = score_captures(list, 0, moves.capture_moves, moves.capture_end, us, them, 0);

    for (int i = 0; i < n; ++i) {
        pick_best(list, i, n);
        const Move move = list[i].move;

        if (move.move_flag() != 1) {
            const int victim_value =
                pesto_piece_value(list[i].victim, move.to_sq(), !board->whites_turn, game_phase, board->ep_square);
            if (stand_pat + victim_value + DELTA_MARGIN <= local_alpha) continue;
        }

        StateInfo st;
        search_make_move(board, move, st, root_dist);
        const int score = -quiescence(board, -beta, -local_alpha, root_dist + 1);
        search_undo_move(board, move, st);

        if (S.stop) return 0;
        if (score >= beta) return beta;
        if (score > local_alpha) local_alpha = score;
    }

    return local_alpha;
}
