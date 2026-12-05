#pragma once
// Standardschach als eine Variante unter vielen - plus FEN und UCI-Notation,
// die es nur fuer Standardschach gibt. Die Website nutzt das als
// Regelinstanz fuer die Partien gegen die Engine (unabhaengig davon, welche
// Engine-Version gerade laeuft).

#include <string>

#include "variant.h"

namespace vmg {

enum StandardType { ST_KING = 0, ST_QUEEN, ST_ROOK, ST_BISHOP, ST_KNIGHT, ST_PAWN };

const Variant& standard_chess();

// false + `error` bei ungueltiger FEN (inkl. fehlender/mehrfacher Koenige).
bool parse_fen(const std::string& fen, Position& out, std::string& error);
std::string to_fen(const Position& p);
std::string to_uci(const Move& m);

} // namespace vmg
