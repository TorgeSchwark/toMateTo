#pragma once
// Taktik fuer beliebige Figurenregeln: wer greift welches Feld an, und lohnt
// sich ein Abtausch? Die Suche sortiert und kuerzt damit, das Fokus-Netz
// benutzt dieselben Angaben als Merkmale. Alles kommt aus den Zugregeln.

#include <array>
#include <cstdint>
#include <vector>

#include "encoding.h"
#include "movegen.h"

namespace gnn {

constexpr int kRoyalValue = 20000; // im Abtausch: Koenig schlaegt zuletzt
constexpr int kNoAttacker = 1 << 20;

// Kann die Figur auf `from` (in dieser Stellung) auf `to` schlagen? Gleiter
// werden von jeder Figur dazwischen blockiert.
bool attacks_square(const vmg::Variant& v, const vmg::Position& p, int from, int to);

// Figurenfelder beider Seiten - damit niemand jedes Mal das ganze Brett
// ablaufen muss.
struct PieceList {
    std::array<std::array<uint16_t, vmg::kMaxSquares>, 2> squares;
    std::array<int, 2> count{0, 0};
    void build(const VariantTables& t, const vmg::Position& p);
};

// Fuer jede Farbe: wie oft ist ein Feld angegriffen (auch eigene = gedeckt)
// und vom wie billigsten Angreifer.
struct AttackMap {
    std::array<std::array<uint8_t, vmg::kMaxSquares>, 2> count;
    std::array<std::array<int, vmg::kMaxSquares>, 2> cheapest;
    void build(const VariantTables& t, const vmg::Position& p, const PieceList& pieces);
};

// Ruft hit(feld) fuer jedes Feld auf, das eine Figur vom Typ `type` der Farbe
// `color` von `from` aus angreift; `vacated` gilt als leer (dort stand sie
// gerade noch). Erreichen Gleiten und ein Sprung dasselbe Feld, kommt es
// zweimal. Leere gesperrte oder gegnerisch abgewehrte Felder greift sie nicht
// an, und dort endet jede Linie.
// Ohne Zwischenliste - das laeuft fuer jeden Zug.
template <class Hit>
inline void for_each_attack(const VariantTables& t, const vmg::Position& p, int type, vmg::Color color, int from,
                            int vacated, Hit&& on_square) {
    const vmg::Variant& v = t.v;
    // die Figur selbst sperrt nicht - weder dort, wo sie steht, noch wo sie war
    const int gone = vacated >= 0 ? vacated : from;
    // Leere Felder, die gesperrt oder gegnerisch abgewehrt sind: dort greift sie
    // nicht an, und dort endet ihre Linie.
    auto walled = [&](int sq) {
        return (v.has_blocks || v.has_wards) && (sq == vacated || p.cells[static_cast<std::size_t>(sq)].empty()) &&
               vmg::is_closed(v, p, sq, color, from, gone);
    };
    auto hit = [&](int sq) {
        if (!walled(sq)) on_square(sq);
    };
    const vmg::PieceType& piece = v.types[static_cast<std::size_t>(type)];
    const int x = v.file_of[static_cast<std::size_t>(from)], y = v.rank_of[static_cast<std::size_t>(from)];
    const int forward = color == vmg::WHITE ? 1 : -1;
    for (int d = 0; d < vmg::kDirs; ++d) {
        const int board = color == vmg::WHITE ? d : (4 - d + vmg::kDirs) % vmg::kDirs;
        const int reach = std::min<int>(piece.slide_capture[static_cast<std::size_t>(d)],
                                        v.to_edge[static_cast<std::size_t>(from)][static_cast<std::size_t>(board)]);
        const int step = vmg::kDirDy[board] * v.width + vmg::kDirDx[board];
        for (int k = 1; k <= reach; ++k) {
            const int sq = from + k * step;
            if (walled(sq)) break;
            on_square(sq);
            if (sq != vacated && !p.cells[static_cast<std::size_t>(sq)].empty()) break;
        }
    }
    for (const vmg::Jump& j : piece.jumps) {
        if (!j.capture) continue;
        const int nx = x + j.dx, ny = y + j.dy * forward;
        if (nx >= 0 && ny >= 0 && nx < v.width && ny < v.height) hit(ny * v.width + nx);
    }
}

inline int exchange_value(const VariantTables& t, int type) {
    return t.v.types[static_cast<std::size_t>(type)].royal ? kRoyalValue : t.value[static_cast<std::size_t>(type)];
}

// Statische Abtauschbewertung (Centibauern) fuer den Zug `m` aus Sicht des
// Ziehenden: was bleibt, wenn auf dem Zielfeld beide Seiten immer mit der
// billigsten Figur zurueckschlagen, solange es sich lohnt.
int static_exchange(const VariantTables& t, const vmg::Position& p, const PieceList& pieces, const vmg::Move& m);

} // namespace gnn
