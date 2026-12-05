#pragma once
// Syzygy endgame tablebase probing (via the vendored Fathom library, see
// ../../../third_party/fathom/README - MIT licensed, src/tbprobe.c is the
// only compiled translation unit, it #includes tbchess.c itself). Root-only
// integration, the standard first step for adding tablebases to an engine:
// alpha_beta_tt_toMateTo() probes once per move, before searching at all,
// and - when the position is covered (<= tablebase_largest() pieces, no
// castling rights left) - returns the tablebase's move directly instead of
// running iterative deepening. This makes the engine play provably optimal
// endgame technique in any position a table covers, for free (no search
// depth needed to "see" a 30-ply winning line - the table already encodes
// it), which is exactly the class of position a fixed-depth/time search is
// weakest at (long, exact, non-tactical technique).
//
// In-search WDL probing (replacing the eval at interior nodes near the
// tablebase boundary, not just at the root) is a further standard step this
// does NOT do - root probing alone already covers "does the engine convert a
// won endgame correctly", which was the actual complaint; the interior-node
// version is a bigger, riskier change (bound-type bookkeeping against
// alpha/beta, 50-move-rule interaction) for comparatively little extra
// benefit once root probing is in.

#include <string>

#include "move_generation/chess_board.h"

// Loads every .rtbw/.rtbz file found directly in `path` (no recursion).
// Safe to call with a path that doesn't exist or is empty - tablebase_*
// below then simply never match anything (tablebase_largest() stays 0),
// same as if this were never called at all. Call once at program start,
// before any search thread runs - not thread-safe, and every search thread
// shares the same loaded tables (tb_probe_root() calls, below, are
// internally serialized - see tablebase.cpp).
bool tablebase_init(const std::string& path);

// Positions with more than this many total pieces (both kings included,
// same counting convention used throughout this codebase) are never
// probed - 0 if tablebase_init() was never called or found no files.
unsigned tablebase_largest();

// Probes the DTZ tables for `board`'s position. Returns false (leaving
// out_move/out_wdl untouched) if the position isn't covered - piece count
// too high, castling rights still held (tables don't cover those positions
// at all), tablebase_init() was never called, or the specific material
// signature's files aren't present. On true, out_move is a legal move that
// provably preserves the position's game-theoretic value (out_wdl: one of
// Fathom's TB_LOSS/TB_BLESSED_LOSS/TB_DRAW/TB_CURSED_WIN/TB_WIN from
// tbprobe.h, from the side-to-move's perspective) - playing it is always at
// least as good as anything a fixed-depth search could find, so a caller
// can use it unconditionally rather than as just one more candidate move.
bool tablebase_probe_root(const chess_board& board, Move& out_move, unsigned& out_wdl);
