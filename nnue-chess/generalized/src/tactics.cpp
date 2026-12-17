#include "tactics.h"

#include <algorithm>
#include <bitset>
#include <cstdlib>

namespace gnn {

namespace {

inline int sign(int a) { return (a > 0) - (a < 0); }

inline int direction_of(int ux, int uy) {
    // Reihenfolge wie vmg::kDirDx/kDirDy: N, NO, O, SO, S, SW, W, NW
    static constexpr int table[3][3] = {{5, 4, 3}, {6, -1, 2}, {7, 0, 1}};
    return table[uy + 1][ux + 1];
}

// Wie PieceType::capture_jump_lut im Zuggenerator.
inline std::size_t jump_index(int dx, int dy) {
    return static_cast<std::size_t>((dy + vmg::kMaxSize - 1) * vmg::kLutWidth + (dx + vmg::kMaxSize - 1));
}

// `type` der Farbe `color` von `from` nach `to`; empty(sq) sagt, ob ein Feld
// auf dem Weg frei ist.
template <class Empty>
bool reaches_capture(const vmg::Variant& v, int type, vmg::Color color, int from, int to, Empty empty) {
    const vmg::PieceType& piece = v.types[static_cast<std::size_t>(type)];
    const int ax = v.file_of[static_cast<std::size_t>(from)], ay = v.rank_of[static_cast<std::size_t>(from)];
    const int bx = v.file_of[static_cast<std::size_t>(to)], by = v.rank_of[static_cast<std::size_t>(to)];
    const int dx = bx - ax;
    const int dy = color == vmg::WHITE ? by - ay : ay - by; // Sicht der Figur
    if (dx == 0 && dy == 0) return false;
    if (piece.capture_jump_lut.test(jump_index(dx, dy))) return true;
    if (dx != 0 && dy != 0 && std::abs(dx) != std::abs(dy)) return false;
    const int distance = std::max(std::abs(dx), std::abs(dy));
    const int dir = direction_of(sign(dx), sign(dy));
    if (piece.slide_capture[static_cast<std::size_t>(dir)] < distance) return false;
    const int step = sign(by - ay) * v.width + sign(dx);
    for (int k = 1; k < distance; ++k)
        if (!empty(from + k * step)) return false;
    return true;
}

struct Attacker {
    int16_t square;
    int16_t step; // Schritt zum Ziel fuer Gleiter (Weg pruefen), 0 = Sprung
};
struct Attackers {
    std::array<Attacker, 48> entry;
    int count = 0;
};

// Alle Figuren beider Farben, die `to` nach ihren Regeln erreichen, wenn der
// Weg frei waere. false, wenn die Liste nicht reicht.
bool target_attackers(const vmg::Variant& v, const vmg::Position& p, int to, Attackers (&list)[2]) {
    const std::size_t target = static_cast<std::size_t>(to);
    const int tx = v.file_of[target], ty = v.rank_of[target];
    auto add = [&](int color, int square, int step) {
        Attackers& a = list[color];
        if (a.count == static_cast<int>(a.entry.size())) return false;
        a.entry[static_cast<std::size_t>(a.count++)] = {static_cast<int16_t>(square), static_cast<int16_t>(step)};
        return true;
    };
    for (const vmg::Offset& o : v.capture_offsets) {
        const std::size_t index = jump_index(o.dx, o.dy);
        for (int color = 0; color < 2; ++color) {
            const int x = tx - o.dx, y = ty - (color == vmg::WHITE ? o.dy : -o.dy);
            if (x < 0 || y < 0 || x >= v.width || y >= v.height) continue;
            const int from = y * v.width + x;
            const vmg::Cell& c = p.cells[static_cast<std::size_t>(from)];
            if (c.type >= 0 && c.color == color &&
                v.types[static_cast<std::size_t>(c.type)].capture_jump_lut.test(index) && !add(color, from, 0))
                return false;
        }
    }
    const int steps[vmg::kDirs] = {v.width, v.width + 1, 1, 1 - v.width, -v.width, -v.width - 1, -1, v.width - 1};
    for (int d = 0; d < vmg::kDirs; ++d) {
        const int limit = std::min<int>(std::max(v.ray_limit[0][static_cast<std::size_t>(d)],
                                                 v.ray_limit[1][static_cast<std::size_t>(d)]),
                                        v.to_edge[target][static_cast<std::size_t>(d)]);
        int from = to;
        for (int k = 1; k <= limit; ++k) {
            from += steps[d];
            const vmg::Cell& c = p.cells[static_cast<std::size_t>(from)];
            if (c.type < 0) continue;
            const vmg::PieceType& piece = v.types[static_cast<std::size_t>(c.type)];
            if (piece.slide_capture[v.ray_view[c.color][static_cast<std::size_t>(d)]] < k) continue;
            // wer auch springend hinkommt, steht schon in der Liste
            const int dx = tx - v.file_of[static_cast<std::size_t>(from)];
            const int dy = ty - v.rank_of[static_cast<std::size_t>(from)];
            if (piece.capture_jump_lut.test(jump_index(dx, c.color == vmg::WHITE ? dy : -dy))) continue;
            if (!add(c.color, from, -steps[d])) return false;
        }
    }
    return true;
}

// Der Abtausch selbst: beide Seiten schlagen immer mit der billigsten Figur
// zurueck, solange es sich lohnt.
template <class Cheapest>
int exchange(const vmg::Move&, vmg::Color mover, std::bitset<vmg::kMaxSquares>& gone, int (&gain)[64], int on_square,
             Cheapest cheapest) {
    vmg::Color side = vmg::other(mover);
    int depth = 0;
    int value = 0;
    int attacker = cheapest(side, value);
    while (attacker >= 0 && depth < 62) {
        if (value >= kRoyalValue) {
            // Der Koenig darf nur schlagen, wenn danach niemand zurueckschlagen kann.
            gone.set(static_cast<std::size_t>(attacker));
            int reply = 0;
            const bool defended = cheapest(vmg::other(side), reply) >= 0;
            if (defended) break;
        }
        ++depth;
        gain[depth] = on_square - gain[depth - 1];
        on_square = value;
        gone.set(static_cast<std::size_t>(attacker));
        side = vmg::other(side);
        attacker = cheapest(side, value);
    }
    // rueckwaerts: jede Seite darf den Abtausch auch lassen
    for (; depth > 0; --depth) gain[depth - 1] = -std::max(-gain[depth - 1], gain[depth]);
    return gain[0];
}

} // namespace

bool attacks_square(const vmg::Variant& v, const vmg::Position& p, int from, int to, const vmg::Zones* zones) {
    const vmg::Cell& c = p.cells[static_cast<std::size_t>(from)];
    if (c.empty()) return false;
    auto walled = [&](int sq) {
        return p.cells[static_cast<std::size_t>(sq)].empty() &&
               closed_for(v, p, zones, sq, static_cast<vmg::Color>(c.color), from);
    };
    return reaches_capture(v, c.type, c.color, from, to,
                           [&](int sq) { return p.cells[static_cast<std::size_t>(sq)].empty() && !walled(sq); }) &&
           !walled(to);
}

void PieceList::build(const VariantTables& t, const vmg::Position& p) {
    count = {0, 0};
    vmg::for_each_piece(p, t.squares, [&](int sq) {
        const vmg::Color color = p.cells[static_cast<std::size_t>(sq)].color;
        squares[color][static_cast<std::size_t>(count[color]++)] = static_cast<uint16_t>(sq);
    });
    zones.build(t.v, p);
}

void AttackMap::build(const VariantTables& t, const vmg::Position& p, const PieceList& pieces) {
    for (int color = 0; color < 2; ++color) {
        std::fill_n(count[static_cast<std::size_t>(color)].begin(), t.squares, uint8_t(0));
        std::fill_n(cheapest[static_cast<std::size_t>(color)].begin(), t.squares, kNoAttacker);
    }
    // je Figur zaehlt ein Feld nur einmal, auch wenn Gleiten und Sprung es erreichen
    std::array<uint16_t, vmg::kMaxSquares> seen{};
    uint16_t piece_number = 0;
    for (int color = 0; color < 2; ++color) {
        auto& n = count[static_cast<std::size_t>(color)];
        auto& low = cheapest[static_cast<std::size_t>(color)];
        for (int i = 0; i < pieces.count[static_cast<std::size_t>(color)]; ++i) {
            const int from = pieces.squares[static_cast<std::size_t>(color)][static_cast<std::size_t>(i)];
            const vmg::Cell& c = p.cells[static_cast<std::size_t>(from)];
            const int worth = exchange_value(t, c.type);
            ++piece_number;
            for_each_attack(
                t, p, c.type, c.color, from, -1,
                [&](int sq) {
                    const std::size_t at = static_cast<std::size_t>(sq);
                    if (seen[at] == piece_number) return;
                    seen[at] = piece_number;
                    if (n[at] < 255) ++n[at];
                    low[at] = std::min(low[at], worth);
                },
                &pieces.zones);
        }
    }
}

int static_exchange(const VariantTables& t, const vmg::Position& p, const PieceList& pieces, const vmg::Move& m) {
    const vmg::Variant& v = t.v;
    const vmg::Cell& mover = p.cells[static_cast<std::size_t>(m.from)];
    const vmg::Cell& victim = p.cells[static_cast<std::size_t>(m.to)];
    if (m.kind == vmg::Kind::Evolve || m.kind == vmg::Kind::Castle) return 0; // niemand wird geschlagen
    int gain[64];
    // eine eigene Figur zu schlagen kostet Material
    gain[0] = victim.empty() ? 0
              : victim.color == mover.color ? -exchange_value(t, victim.type) : exchange_value(t, victim.type);
    int on_square = exchange_value(t, mover.type); // was als Naechstes geschlagen werden kann
    std::bitset<vmg::kMaxSquares> gone;            // Felder, die inzwischen leer sind
    gone.set(static_cast<std::size_t>(m.from));
    if (m.kind == vmg::Kind::EnPassant && p.ep_victim >= 0) {
        const vmg::Cell& passed = p.cells[static_cast<std::size_t>(p.ep_victim)];
        if (!passed.empty()) gain[0] = exchange_value(t, passed.type);
        gone.set(static_cast<std::size_t>(p.ep_victim));
    }
    if (m.promo >= 0) {
        const int promoted = exchange_value(t, m.promo);
        gain[0] += promoted - on_square;
        on_square = promoted;
    }

    // Auf `m.to` steht ab jetzt die zuletzt gezogene Figur; fuer die Linien
    // ist nur wichtig, dass das Feld das Ziel ist.
    auto empty = [&](int sq) {
        return gone.test(static_cast<std::size_t>(sq)) || p.cells[static_cast<std::size_t>(sq)].empty();
    };

    // Wer kommt ueberhaupt in Frage? Einmal vom Zielfeld aus gesucht (Springer
    // auf ihren Feldern, Gleiter auf den Geraden - auch hinter anderen, die
    // beim Abtausch wegziehen). Nur diese werden danach geprueft.
    Attackers list[2];
    if (target_attackers(v, p, m.to, list)) {
        // billigster Angreifer einer Farbe, der noch nicht gezogen hat; bei
        // gleichem Wert der auf dem niedrigsten Feld
        auto cheapest = [&](vmg::Color color, int& value) {
            int best = -1;
            value = kNoAttacker;
            const Attackers& candidates = list[color];
            for (int i = 0; i < candidates.count; ++i) {
                const Attacker& a = candidates.entry[static_cast<std::size_t>(i)];
                const int from = a.square;
                if (gone.test(static_cast<std::size_t>(from))) continue;
                const int worth = exchange_value(t, p.cells[static_cast<std::size_t>(from)].type);
                if (worth > value || (worth == value && from > best)) continue;
                bool clear = true;
                if (a.step != 0)
                    for (int sq = from + a.step; sq != m.to; sq += a.step)
                        if (!empty(sq) || closed_for(v, p, &pieces.zones, sq, color, from, m.from)) {
                            clear = false;
                            break;
                        }
                if (clear) {
                    best = from;
                    value = worth;
                }
            }
            return best;
        };
        return exchange(m, mover.color, gone, gain, on_square, cheapest);
    }
    // Sehr viele Kandidaten (grosse Bretter): alle Figuren durchgehen
    auto cheapest = [&](vmg::Color color, int& value) {
        int best = -1;
        value = kNoAttacker;
        for (int i = 0; i < pieces.count[color]; ++i) {
            const int from = pieces.squares[color][static_cast<std::size_t>(i)];
            if (from == m.to || gone.test(static_cast<std::size_t>(from))) continue;
            const vmg::Cell& c = p.cells[static_cast<std::size_t>(from)];
            const int worth = exchange_value(t, c.type);
            if (worth >= value) continue;
            const auto passable = [&](int sq) {
                return empty(sq) && !closed_for(v, p, &pieces.zones, sq, color, from, m.from);
            };
            if (reaches_capture(v, c.type, c.color, from, m.to, passable)) {
                best = from;
                value = worth;
            }
        }
        return best;
    };
    return exchange(m, mover.color, gone, gain, on_square, cheapest);
}

} // namespace gnn

