#include "movegen.h"

#include <algorithm>
#include <cstdlib>

namespace vmg {

namespace {

inline int lut_index(int dx, int dy) { return (dy + kMaxSize - 1) * kLutWidth + (dx + kMaxSize - 1); }

inline bool on_board(const Variant& v, int x, int y) { return x >= 0 && y >= 0 && x < v.width && y < v.height; }

inline int sign(int a) { return (a > 0) - (a < 0); }

int direction_index(int ux, int uy) {
    for (int d = 0; d < kDirs; ++d)
        if (kDirDx[d] == ux && kDirDy[d] == uy) return d;
    return -1;
}

bool chooses_freely(const PieceType& t) {
    return (t.on_capture.when != Change::Never && t.on_capture.to == kAnyTarget) ||
           (t.on_move.when != Change::Never && t.on_move.to == kAnyTarget) ||
           (t.evolve.when != Change::Never && t.evolve.to == kAnyTarget);
}

// Wozu eine Verwandlung fuehren kann
template <class Visit>
void for_each_target(const PieceType& t, const Transform& change, Visit&& visit) {
    if (change.when == Change::Never) return;
    if (change.to == kAnyTarget)
        for (int target : t.any_targets) visit(target);
    else
        visit(change.to);
}

} // namespace

void Variant::finalize() {
    promotion_targets.clear();
    has_blocks = false;
    has_wards = false;
    for (std::size_t i = 0; i < types.size(); ++i) {
        PieceType& t = types[i];
        t.capture_jump_lut.reset();
        for (const Jump& j : t.jumps)
            if (j.capture) t.capture_jump_lut.set(static_cast<std::size_t>(lut_index(j.dx, j.dy)));
        // Tabelle und Liste der Versaetze, jeder nur einmal
        auto zone_table = [](const std::vector<Offset>& offsets, std::bitset<kLutWidth * kLutWidth>& lut,
                             std::vector<Offset>& set) {
            lut.reset();
            set.clear();
            for (const Offset& o : offsets) {
                if (std::abs(o.dx) >= kMaxSize || std::abs(o.dy) >= kMaxSize) continue;
                const std::size_t index = static_cast<std::size_t>(lut_index(o.dx, o.dy));
                if (lut.test(index)) continue;
                lut.set(index);
                set.push_back(o);
            }
        };
        zone_table(t.blocks, t.block_lut, t.block_set);
        has_blocks = has_blocks || !t.blocks.empty();
        zone_table(t.wards, t.ward_lut, t.ward_set);
        has_wards = has_wards || !t.wards.empty();
        if (!t.royal && !t.pawn) promotion_targets.push_back(static_cast<int>(i));
    }
    block_rules.clear();
    ward_rules.clear();
    zone_mask = 0;
    for (std::size_t i = 0; i < types.size(); ++i) {
        for (const Offset& o : types[i].block_set) block_rules.push_back({static_cast<int>(i), o.dx, o.dy});
        for (const Offset& o : types[i].ward_set) ward_rules.push_back({static_cast<int>(i), o.dx, o.dy});
        if (!types[i].block_set.empty() || !types[i].ward_set.empty()) zone_mask |= 1u << i;
    }

    // "beliebig": erst finden, welche Figuren ueber ihre Verwandlungen bei
    // einer "beliebig"-Figur landen koennen
    std::vector<char> leads(types.size(), 0);
    for (std::size_t i = 0; i < types.size(); ++i) leads[i] = chooses_freely(types[i]);
    for (std::size_t round = 0; round < types.size(); ++round)
        for (std::size_t i = 0; i < types.size(); ++i)
            for (const Transform* change : {&types[i].on_capture, &types[i].on_move, &types[i].evolve})
                if (change->when != Change::Never && change->to >= 0 && change->to < static_cast<int>(types.size()) &&
                    leads[static_cast<std::size_t>(change->to)])
                    leads[i] = 1;
    for (std::size_t i = 0; i < types.size(); ++i) {
        types[i].any_targets.clear();
        if (!chooses_freely(types[i])) continue;
        for (std::size_t j = 0; j < types.size(); ++j)
            if (j != i && !types[j].royal && !types[j].pawn && !leads[j])
                types[i].any_targets.push_back(static_cast<int>(j));
    }

    file_of.fill(0);
    rank_of.fill(0);
    to_edge = {};
    for (int sq = 0; sq < width * height && sq < kMaxSquares; ++sq) {
        const int x = sq % width, y = sq / width;
        file_of[static_cast<std::size_t>(sq)] = static_cast<uint8_t>(x);
        rank_of[static_cast<std::size_t>(sq)] = static_cast<uint8_t>(y);
        for (int d = 0; d < kDirs; ++d) {
            int steps = 0;
            while (on_board(*this, x + (steps + 1) * kDirDx[d], y + (steps + 1) * kDirDy[d])) ++steps;
            to_edge[static_cast<std::size_t>(sq)][static_cast<std::size_t>(d)] = static_cast<uint8_t>(steps);
        }
    }

    royal_mask = 0;
    capture_offsets.clear();
    std::bitset<kLutWidth * kLutWidth> listed;
    std::array<int, kDirs> farthest{}; // laengstes Schlag-Gleiten je Richtung (Sicht der Figur)
    for (std::size_t i = 0; i < types.size(); ++i) {
        const PieceType& t = types[i];
        if (t.royal) royal_mask |= 1u << i;
        for (const Jump& j : t.jumps)
            if (j.capture && !listed.test(static_cast<std::size_t>(lut_index(j.dx, j.dy)))) {
                listed.set(static_cast<std::size_t>(lut_index(j.dx, j.dy)));
                capture_offsets.push_back({j.dx, j.dy});
            }
        for (int d = 0; d < kDirs; ++d)
            farthest[static_cast<std::size_t>(d)] =
                std::max(farthest[static_cast<std::size_t>(d)], t.slide_capture[static_cast<std::size_t>(d)]);
    }
    for (int color = 0; color < 2; ++color)
        for (int d = 0; d < kDirs; ++d) {
            // von Richtung d her heisst: die Figur zieht in Richtung -d; fuer
            // Schwarz ist "vorwaerts" unten
            const int view = direction_index(-kDirDx[d], color == WHITE ? -kDirDy[d] : kDirDy[d]);
            ray_view[static_cast<std::size_t>(color)][static_cast<std::size_t>(d)] = static_cast<uint8_t>(view);
            ray_limit[static_cast<std::size_t>(color)][static_cast<std::size_t>(d)] =
                static_cast<uint8_t>(std::min(farthest[static_cast<std::size_t>(view)], kMaxSize - 1));
        }
}

namespace {

// Fuehrt von der Figurenart `from` eine Kette von Verwandlungen zu ihr zurueck?
bool transforms_in_circle(const std::vector<PieceType>& types) {
    std::vector<std::vector<int>> next(types.size());
    for (std::size_t i = 0; i < types.size(); ++i)
        for (const Transform* change : {&types[i].on_capture, &types[i].on_move, &types[i].evolve})
            for_each_target(types[i], *change, [&](int target) { next[i].push_back(target); });
    // 0 = noch nicht besucht, 1 = auf dem aktuellen Weg, 2 = erledigt
    std::vector<int> seen(types.size(), 0);
    std::vector<std::pair<std::size_t, std::size_t>> stack; // (Art, naechste zu pruefende Kante)
    for (std::size_t first = 0; first < types.size(); ++first) {
        if (seen[first]) continue;
        stack.push_back({first, 0});
        seen[first] = 1;
        while (!stack.empty()) {
            const std::size_t type = stack.back().first;
            const std::size_t edge = stack.back().second++;
            if (edge >= next[type].size()) {
                seen[type] = 2;
                stack.pop_back();
                continue;
            }
            const std::size_t to = static_cast<std::size_t>(next[type][edge]);
            if (seen[to] == 1) return true;
            if (seen[to] == 0) {
                seen[to] = 1;
                stack.push_back({to, 0});
            }
        }
    }
    return false;
}

} // namespace

std::string Variant::validate() const {
    if (width < kMinSize || width > kMaxSize || height < kMinSize || height > kMaxSize) return "bad board size";
    if (types.empty() || static_cast<int>(types.size()) > kMaxTypes) return "bad number of piece types";
    if (castle_step < 2 || castle_step >= kMaxSize) return "bad castle step";
    for (const PieceType& t : types) {
        if (t.royal && (t.castle_partner || t.pawn)) return "king cannot also be pawn or castle partner";
        for (int d = 0; d < kDirs; ++d)
            if (t.slide_move[static_cast<std::size_t>(d)] < 0 || t.slide_move[static_cast<std::size_t>(d)] >= kMaxSize ||
                t.slide_capture[static_cast<std::size_t>(d)] < 0 ||
                t.slide_capture[static_cast<std::size_t>(d)] >= kMaxSize)
                return "bad slide range";
        for (const Jump& j : t.jumps)
            if (std::abs(j.dx) >= kMaxSize || std::abs(j.dy) >= kMaxSize || (j.dx == 0 && j.dy == 0))
                return "bad jump offset";
        for (const Offset& o : t.blocks)
            if (std::abs(o.dx) >= kMaxSize || std::abs(o.dy) >= kMaxSize || (o.dx == 0 && o.dy == 0))
                return "bad block offset";
        for (const Offset& o : t.wards)
            if (std::abs(o.dx) >= kMaxSize || std::abs(o.dy) >= kMaxSize || (o.dx == 0 && o.dy == 0))
                return "bad ward offset";
        for (const Transform* change : {&t.on_capture, &t.on_move, &t.evolve}) {
            if (change->when == Change::Never) {
                if (change->to != -1) return "transformation target without a transformation";
                continue;
            }
            if (change->to == kAnyTarget) {
                if (t.royal) return "kings cannot be transformed from or into";
                if (t.any_targets.empty()) return "nothing to transform into";
                continue;
            }
            if (change->to < 0 || change->to >= static_cast<int>(types.size())) return "bad transformation target";
            if (t.royal || types[static_cast<std::size_t>(change->to)].royal)
                return "kings cannot be transformed from or into";
        }
    }
    if (transforms_in_circle(types)) return "transformations must not lead back";
    std::array<bool, kMaxSquares> used{};
    int royals = 0;
    for (const Placement& s : white_start) {
        if (s.type < 0 || s.type >= static_cast<int>(types.size())) return "bad piece type in start position";
        if (s.x < 0 || s.x >= width || s.y < 0 || s.y >= height) return "start square off the board";
        const int w = s.y * width + s.x;
        const int b = (height - 1 - s.y) * width + s.x;
        if (w == b || used[static_cast<std::size_t>(w)] || used[static_cast<std::size_t>(b)])
            return "overlapping start squares";
        used[static_cast<std::size_t>(w)] = used[static_cast<std::size_t>(b)] = true;
        if (types[static_cast<std::size_t>(s.type)].royal) ++royals;
    }
    if (royals > kMaxRoyalsPerSide) return "too many kings";
    return "";
}

Position start_position(const Variant& v) {
    Position p;
    for (const Placement& s : v.white_start) {
        p.cells[static_cast<std::size_t>(s.y * v.width + s.x)] = Cell{static_cast<int8_t>(s.type), WHITE, 0};
        p.cells[static_cast<std::size_t>((v.height - 1 - s.y) * v.width + s.x)] =
            Cell{static_cast<int8_t>(s.type), BLACK, 0};
    }
    return p;
}

// Vom Feld aus rueckwaerts: fuer jede Sperrregel (Figurentyp, Versatz) gibt es
// je Farbe genau ein Feld, von dem aus eine solche Figur `sq` sperren wuerde.
bool is_blocked(const Variant& v, const Position& p, int sq, int mover, int ignored) {
    if (!v.has_blocks) return false;
    const int tx = sq % v.width, ty = sq / v.width;
    for (const Variant::ZoneRule& r : v.block_rules)
        for (int color = 0; color < 2; ++color) {
            const int x = tx - r.dx, y = color == WHITE ? ty - r.dy : ty + r.dy; // Sicht der Sperr-Figur
            if (!on_board(v, x, y)) continue;
            const int from = y * v.width + x;
            if (from == mover || from == ignored) continue;
            const Cell& c = p.cells[static_cast<std::size_t>(from)];
            if (c.type == r.type && c.color == color) return true;
        }
    return false;
}

void blocked_by(const Variant& v, const Position& p, int from, std::vector<int>& out) {
    const Cell& c = p.cells[static_cast<std::size_t>(from)];
    if (c.empty()) return;
    const int forward = (c.color == WHITE) ? 1 : -1;
    for (const Offset& o : v.types[static_cast<std::size_t>(c.type)].blocks) {
        const int x = from % v.width + o.dx, y = from / v.width + o.dy * forward;
        if (on_board(v, x, y)) out.push_back(y * v.width + x);
    }
}

// Ebenso rueckwaerts; abwehren kann nur die andere Farbe (das eigene Team haelt
// nichts auf).
bool is_warded(const Variant& v, const Position& p, int sq, Color side, int mover, int ignored) {
    if (!v.has_wards) return false;
    const int tx = v.file_of[static_cast<std::size_t>(sq)], ty = v.rank_of[static_cast<std::size_t>(sq)];
    const int color = side == WHITE ? BLACK : WHITE; // wer abwehrt
    for (const Variant::ZoneRule& r : v.ward_rules) {
        const int x = tx - r.dx, y = color == WHITE ? ty - r.dy : ty + r.dy; // Sicht der Abwehr-Figur
        if (!on_board(v, x, y)) continue;
        const int from = y * v.width + x;
        if (from == mover || from == ignored) continue;
        const Cell& c = p.cells[static_cast<std::size_t>(from)];
        if (c.type == r.type && c.color == color) return true;
    }
    return false;
}

bool is_closed(const Variant& v, const Position& p, int sq, Color side, int mover, int ignored) {
    return is_blocked(v, p, sq, mover, ignored) || is_warded(v, p, sq, side, mover, ignored);
}

void warded_by(const Variant& v, const Position& p, int from, std::vector<int>& out) {
    const Cell& c = p.cells[static_cast<std::size_t>(from)];
    if (c.empty()) return;
    const int forward = (c.color == WHITE) ? 1 : -1;
    for (const Offset& o : v.types[static_cast<std::size_t>(c.type)].wards) {
        const int x = from % v.width + o.dx, y = from / v.width + o.dy * forward;
        if (on_board(v, x, y)) out.push_back(y * v.width + x);
    }
}

namespace {

// Liegt `sq` in der Sperr- (ward = false) bzw. Abwehrzone der Figur auf `from`?
bool covers(const Variant& v, const Position& p, int from, int sq, bool ward) {
    if (from < 0 || from >= v.width * v.height) return false;
    const Cell& c = p.cells[static_cast<std::size_t>(from)];
    if (c.empty()) return false;
    const PieceType& t = v.types[static_cast<std::size_t>(c.type)];
    const int dx = v.file_of[static_cast<std::size_t>(sq)] - v.file_of[static_cast<std::size_t>(from)];
    const int ty = v.rank_of[static_cast<std::size_t>(sq)], ay = v.rank_of[static_cast<std::size_t>(from)];
    const int dy = c.color == WHITE ? ty - ay : ay - ty; // Sicht der Figur
    if (std::abs(dx) >= kMaxSize || std::abs(dy) >= kMaxSize) return false;
    return (ward ? t.ward_lut : t.block_lut).test(static_cast<std::size_t>(lut_index(dx, dy)));
}

} // namespace

void Zones::build(const Variant& v, const Position& p) {
    active = v.has_blocks || v.has_wards;
    if (!active) return;
    const int squares = v.width * v.height;
    std::fill_n(blocks_.begin(), squares, uint16_t(0));
    std::fill_n(wards_[0].begin(), squares, uint16_t(0));
    std::fill_n(wards_[1].begin(), squares, uint16_t(0));
    for_each_piece(p, squares, [&](int from) {
        const Cell& c = p.cells[static_cast<std::size_t>(from)];
        if (!(v.zone_mask >> c.type & 1u)) return;
        const PieceType& t = v.types[static_cast<std::size_t>(c.type)];
        const int x = v.file_of[static_cast<std::size_t>(from)], y = v.rank_of[static_cast<std::size_t>(from)];
        const int forward = c.color == WHITE ? 1 : -1;
        for (const Offset& o : t.block_set) {
            const int nx = x + o.dx, ny = y + o.dy * forward;
            if (on_board(v, nx, ny)) ++blocks_[static_cast<std::size_t>(ny * v.width + nx)];
        }
        for (const Offset& o : t.ward_set) {
            const int nx = x + o.dx, ny = y + o.dy * forward;
            if (on_board(v, nx, ny)) ++wards_[c.color][static_cast<std::size_t>(ny * v.width + nx)];
        }
    });
}

// Alle Sperrer zaehlen, die ausgenommenen wieder abziehen
bool Zones::blocked(const Variant& v, const Position& p, int sq, int mover, int ignored) const {
    if (!active) return false;
    int count = blocks_[static_cast<std::size_t>(sq)];
    if (count == 0) return false;
    count -= covers(v, p, mover, sq, false);
    if (ignored != mover) count -= covers(v, p, ignored, sq, false);
    return count > 0;
}

bool Zones::warded(const Variant& v, const Position& p, int sq, Color side, int mover, int ignored) const {
    if (!active) return false;
    const int color = side == WHITE ? BLACK : WHITE; // wer abwehrt
    int count = wards_[color][static_cast<std::size_t>(sq)];
    if (count == 0) return false;
    auto enemy_covers = [&](int from) {
        return from >= 0 && from < v.width * v.height && p.cells[static_cast<std::size_t>(from)].type >= 0 &&
               p.cells[static_cast<std::size_t>(from)].color == color && covers(v, p, from, sq, true);
    };
    count -= enemy_covers(mover);
    if (ignored != mover) count -= enemy_covers(ignored);
    return count > 0;
}

namespace {

// Mit Sperr- oder Abwehrfeldern, vom Ziel aus rueckwaerts wie unten: Ein Feld,
// das fuer den Angreifer gesperrt ist, greift er nicht an; durch gesperrte oder
// leere abgewehrte Felder kommt er gleitend nicht, und auf ein leeres
// abgewehrtes darf er auch nicht. closed(feld, angreifer): ist das (leere) Feld
// fuer diesen Angreifer zu?
template <class Closed>
bool is_attacked_zoned(const Variant& v, const Position& p, int sq, Color by, Closed&& closed) {
    const std::size_t target = static_cast<std::size_t>(sq);
    const bool empty_target = p.cells[target].empty();
    auto open = [&](int from) { return !(empty_target && closed(sq, from)); };
    const int tx = v.file_of[target], ty = v.rank_of[target];
    const int forward = (by == WHITE) ? 1 : -1;
    for (const Offset& o : v.capture_offsets) {
        if (o.dx == 0 && o.dy == 0) continue;
        const int x = tx - o.dx, y = ty - o.dy * forward;
        if (!on_board(v, x, y)) continue;
        const int from = y * v.width + x;
        const Cell& c = p.cells[static_cast<std::size_t>(from)];
        if (c.type >= 0 && c.color == by &&
            v.types[static_cast<std::size_t>(c.type)].capture_jump_lut.test(
                static_cast<std::size_t>(lut_index(o.dx, o.dy))) &&
            open(from))
            return true;
    }
    const int steps[kDirs] = {v.width, v.width + 1, 1, 1 - v.width, -v.width, -v.width - 1, -1, v.width - 1};
    for (int d = 0; d < kDirs; ++d) {
        const std::size_t from_view = v.ray_view[by][static_cast<std::size_t>(d)];
        const int limit = std::min<int>(v.ray_limit[by][static_cast<std::size_t>(d)],
                                        v.to_edge[target][static_cast<std::size_t>(d)]);
        int at = sq;
        for (int k = 1; k <= limit; ++k) {
            at += steps[d];
            const Cell& c = p.cells[static_cast<std::size_t>(at)];
            if (c.type < 0) continue;
            if (c.color == by && v.types[static_cast<std::size_t>(c.type)].slide_capture[from_view] >= k) {
                // die leeren Felder dazwischen muessen fuer diesen Angreifer offen sein
                bool clear = true;
                for (int j = 1; j < k && clear; ++j) clear = !closed(sq + j * steps[d], at);
                if (clear && open(at)) return true;
            }
            break; // dahinter kommt niemand durch
        }
    }
    return false;
}

} // namespace

bool is_attacked(const Variant& v, const Position& p, int sq, Color by, const Zones& zones) {
    if (!(v.has_blocks || v.has_wards) || !zones.active) return is_attacked(v, p, sq, by);
    return is_attacked_zoned(v, p, sq, by, [&](int s, int from) { return zones.closed(v, p, s, by, from); });
}

// Vom Ziel aus rueckwaerts: Wo koennte ein Springer stehen, und wer steht
// auf jeder Geraden als Erster? Das sieht nur wenige Felder an statt aller.
bool is_attacked(const Variant& v, const Position& p, int sq, Color by) {
    if (v.has_blocks || v.has_wards)
        return is_attacked_zoned(v, p, sq, by, [&](int s, int from) { return is_closed(v, p, s, by, from); });
    const std::size_t target = static_cast<std::size_t>(sq);
    const int tx = v.file_of[target], ty = v.rank_of[target];
    const int forward = (by == WHITE) ? 1 : -1;
    for (const Offset& o : v.capture_offsets) {
        const int x = tx - o.dx, y = ty - o.dy * forward;
        if (!on_board(v, x, y)) continue;
        const Cell& c = p.cells[static_cast<std::size_t>(y * v.width + x)];
        if (c.type >= 0 && c.color == by &&
            v.types[static_cast<std::size_t>(c.type)].capture_jump_lut.test(
                static_cast<std::size_t>(lut_index(o.dx, o.dy))))
            return true;
    }
    const int steps[kDirs] = {v.width, v.width + 1, 1, 1 - v.width, -v.width, -v.width - 1, -1, v.width - 1};
    for (int d = 0; d < kDirs; ++d) {
        const std::size_t from_view = v.ray_view[by][static_cast<std::size_t>(d)];
        const int limit = std::min<int>(v.ray_limit[by][static_cast<std::size_t>(d)],
                                        v.to_edge[target][static_cast<std::size_t>(d)]);
        int at = sq;
        for (int k = 1; k <= limit; ++k) {
            at += steps[d];
            const Cell& c = p.cells[static_cast<std::size_t>(at)];
            if (c.type < 0) continue;
            if (c.color == by && v.types[static_cast<std::size_t>(c.type)].slide_capture[from_view] >= k) return true;
            break;
        }
    }
    return false;
}

bool in_check(const Variant& v, const Position& p, Color c) {
    const int squares = v.width * v.height;
    for (int sq = 0; sq < squares; ++sq) {
        const Cell& cell = p.cells[static_cast<std::size_t>(sq)];
        if (cell.type >= 0 && cell.color == c && (v.royal_mask >> cell.type & 1u) && is_attacked(v, p, sq, other(c)))
            return true;
    }
    return false;
}

void attack_squares(const Variant& v, const Position& p, int from, std::vector<int>& out, bool own_pieces_block) {
    Zones zones;
    zones.build(v, p);
    attack_squares(v, p, from, out, own_pieces_block, zones);
}

void attack_squares(const Variant& v, const Position& p, int from, std::vector<int>& out, bool own_pieces_block,
                    const Zones& zones) {
    if ((v.has_blocks || v.has_wards) && !zones.active) { // nicht ausgerechnet: hier nachholen
        attack_squares(v, p, from, out, own_pieces_block);
        return;
    }
    const Cell me = p.cells[static_cast<std::size_t>(from)];
    if (me.empty()) return;
    const PieceType& t = v.types[static_cast<std::size_t>(me.type)];
    const int x = from % v.width, y = from / v.width;
    const int forward = (me.color == WHITE) ? 1 : -1;
    std::bitset<kMaxSquares> seen;
    // Die Waende fuer diese Figur: LEERE Felder, die eine andere Figur sperrt
    // (fuer beide Teams) oder die eine gegnerische Figur abwehrt. Dort darf
    // sie weder hin, noch endet ihre Linie dahinter - springen darueber geht.
    auto walled = [&](int sq) {
        return zones.active && p.cells[static_cast<std::size_t>(sq)].empty() &&
               zones.closed(v, p, sq, me.color, from);
    };
    auto push = [&](int sq) {
        if (walled(sq)) return;
        if (!seen.test(static_cast<std::size_t>(sq))) {
            seen.set(static_cast<std::size_t>(sq));
            out.push_back(sq);
        }
    };
    for (int d = 0; d < kDirs; ++d) {
        for (int k = 1; k <= t.slide_capture[static_cast<std::size_t>(d)]; ++k) {
            const int nx = x + k * kDirDx[d], ny = y + k * kDirDy[d] * forward;
            if (!on_board(v, nx, ny)) break;
            if (walled(ny * v.width + nx)) break; // kein Durchkommen
            push(ny * v.width + nx);
            const Cell& there = p.cells[static_cast<std::size_t>(ny * v.width + nx)];
            if (there.empty()) continue;
            // auch eine eigene Figur, die geschlagen werden kann, beendet die Linie
            const bool own_target = t.captures_own && !v.types[static_cast<std::size_t>(there.type)].royal;
            if (own_pieces_block || there.color != me.color || own_target) break; // dahinter nichts
        }
    }
    for (const Jump& j : t.jumps) {
        const int nx = x + j.dx, ny = y + j.dy * forward;
        if (j.capture && on_board(v, nx, ny)) push(ny * v.width + nx);
    }
}

void pseudo_moves(const Variant& v, const Position& p, int from, std::vector<Move>& out) {
    Zones zones;
    zones.build(v, p);
    pseudo_moves(v, p, from, out, zones, false);
}

void pseudo_moves(const Variant& v, const Position& p, int from, std::vector<Move>& out, const Zones& zones,
                  bool noisy_only) {
    const bool zoned = v.has_blocks || v.has_wards;
    if (zoned && !zones.active) { // nicht ausgerechnet: hier nachholen
        Zones built;
        built.build(v, p);
        pseudo_moves(v, p, from, out, built, noisy_only);
        return;
    }
    const Cell me = p.cells[static_cast<std::size_t>(from)];
    if (me.empty() || me.color != p.side) return;
    const PieceType& t = v.types[static_cast<std::size_t>(me.type)];
    const int x = v.file_of[static_cast<std::size_t>(from)], y = v.rank_of[static_cast<std::size_t>(from)];
    const int forward = (me.color == WHITE) ? 1 : -1;
    const int last_rank = (me.color == WHITE) ? v.height - 1 : 0;

    // Verschiedene Regeln koennen dasselbe Zielfeld erreichen (z.B. Gleiten 1
    // und Sprung nach vorn) - jeder Zug soll nur einmal erscheinen.
    std::bitset<kMaxSquares> seen_normal;
    bool seen_ep = false;
    // Die Waende fuer diese Figur: LEERE Felder, die eine andere Figur sperrt
    // (fuer beide Teams) oder die eine gegnerische Figur abwehrt. Dort darf
    // sie weder hin, noch endet ihre Linie dahinter - springen darueber geht.
    auto walled = [&](int sq) {
        return zoned && p.cells[static_cast<std::size_t>(sq)].empty() && zones.closed(v, p, sq, me.color, from);
    };

    const bool plain = t.on_move.when == Change::Never && t.on_capture.when == Change::Never;

    auto push = [&](int to, Kind kind) {
        if (walled(to)) return;
        Move m;
        m.from = from;
        m.to = to;
        m.kind = kind;
        // Die Bauernumwandlung geht vor: auf der letzten Reihe gelten nur ihre Ziele.
        if (t.pawn && t.promotion && v.rank_of[static_cast<std::size_t>(to)] == last_rank &&
            !v.promotion_targets.empty()) {
            for (int target : v.promotion_targets) {
                m.promo = target;
                out.push_back(m);
            }
            return;
        }
        // Als was die Figur ankommen darf: -1 = unveraendert. Eine Pflicht beim
        // Schlagen geht allem vor; sonst stehen die erlaubten zur Wahl.
        const bool capture = kind == Kind::EnPassant || !p.cells[static_cast<std::size_t>(to)].empty();
        if (plain) { // die meisten Figuren verwandeln sich nie
            if (!noisy_only || capture) out.push_back(m);
            return;
        }
        int results[2 * kMaxTypes + 1];
        int count = 0;
        uint32_t listed = 0; // jede Verwandlung nur einmal
        auto add = [&](int result) {
            if (result >= 0) {
                if (listed >> result & 1u) return;
                listed |= 1u << result;
            }
            results[count++] = result;
        };
        auto add_change = [&](const Transform& change) { for_each_target(t, change, add); };
        if (capture && t.on_capture.when == Change::Forced) {
            add_change(t.on_capture);
        } else {
            if (t.on_move.when != Change::Forced) add(-1);
            add_change(t.on_move);
            if (capture && t.on_capture.when == Change::Optional) add_change(t.on_capture);
        }
        for (int i = 0; i < count; ++i) {
            if (noisy_only && !capture && results[i] < 0) continue; // sicher ruhig
            m.promo = results[i];
            out.push_back(m);
        }
    };
    // Darf die Figur diese besetzte Zelle schlagen?
    auto may_take = [&](const Cell& target) {
        if (target.color != me.color) return true;
        return t.captures_own && !v.types[static_cast<std::size_t>(target.type)].royal;
    };
    auto push_normal = [&](int to) {
        if (!seen_normal.test(static_cast<std::size_t>(to))) {
            seen_normal.set(static_cast<std::size_t>(to));
            push(to, Kind::Normal);
        }
    };
    // En passant: ein Schlagzug auf das uebersprungene (leere) Feld.
    auto try_en_passant = [&](int to) {
        if (seen_ep || !t.pawn || !t.en_passant || to != p.ep_square || p.ep_victim < 0) return;
        const Cell& victim = p.cells[static_cast<std::size_t>(p.ep_victim)];
        if (victim.empty() || victim.color == me.color) return;
        if (walled(to)) return; // das uebersprungene Feld ist gesperrt oder abgewehrt
        seen_ep = true;
        push(to, Kind::EnPassant);
    };

    // 0) Evolution: auf dem eigenen Feld zur neuen Figur (immer ruhig)
    if (!noisy_only) for_each_target(t, t.evolve, [&](int target) {
        Move m;
        m.from = m.to = from;
        m.promo = target;
        m.kind = Kind::Evolve;
        out.push_back(m);
    });

    // 1) Doppelschritt zuerst, damit er einen gleich aussehenden Normalzug
    //    ersetzt (nur der Doppelschritt erlaubt danach en passant). Er gilt
    //    in jeder Vorwaerts-Richtung, in die die Figur einen Schritt ziehen
    //    darf - so funktioniert auch z.B. ein diagonal ziehender Bauer.
    if (t.pawn && t.double_step && !me.moved) {
        for (int sx = -1; sx <= 1; ++sx) {
            const int dir = direction_index(sx, 1);
            bool step_allowed = t.slide_move[static_cast<std::size_t>(dir)] >= 1;
            for (const Jump& j : t.jumps)
                if (j.move && j.dx == sx && j.dy == 1) step_allowed = true;
            if (!step_allowed) continue;
            const int mx = x + sx, my = y + forward, nx = x + 2 * sx, ny = y + 2 * forward;
            if (!on_board(v, mx, my) || !on_board(v, nx, ny)) continue;
            const int mid = my * v.width + mx, to = ny * v.width + nx;
            if (!p.cells[static_cast<std::size_t>(mid)].empty() || !p.cells[static_cast<std::size_t>(to)].empty() ||
                walled(mid) || walled(to))
                continue;
            seen_normal.set(static_cast<std::size_t>(to));
            push(to, Kind::Double);
        }
    }

    // 2) Gleiten
    for (int d = 0; d < kDirs; ++d) {
        const int max_move = t.slide_move[static_cast<std::size_t>(d)];
        const int max_capture = t.slide_capture[static_cast<std::size_t>(d)];
        // Richtung auf dem Brett: fuer Schwarz oben und unten vertauscht
        const int board = me.color == WHITE ? d : (4 - d + kDirs) % kDirs;
        const int reach = std::min<int>(std::max(max_move, max_capture),
                                        v.to_edge[static_cast<std::size_t>(from)][static_cast<std::size_t>(board)]);
        const int step = kDirDy[board] * v.width + kDirDx[board];
        for (int k = 1; k <= reach; ++k) {
            const int to = from + k * step;
            if (walled(to)) break; // gesperrt oder abgewehrt: weder dorthin noch hindurch
            const Cell& target = p.cells[static_cast<std::size_t>(to)];
            if (target.empty()) {
                if (k <= max_move) push_normal(to);
                if (k <= max_capture) try_en_passant(to);
                continue;
            }
            if (k <= max_capture && may_take(target)) push_normal(to);
            break; // blockiert
        }
    }

    // 3) Spruenge
    for (const Jump& j : t.jumps) {
        const int nx = x + j.dx, ny = y + j.dy * forward;
        if (!on_board(v, nx, ny)) continue;
        const int to = ny * v.width + nx;
        if (walled(to)) continue; // dorthin springt niemand (darueber schon)
        const Cell& target = p.cells[static_cast<std::size_t>(to)];
        if (target.empty()) {
            if (j.move) push_normal(to);
            if (j.capture) try_en_passant(to);
        } else if (j.capture && may_take(target)) {
            push_normal(to);
        }
    }

    // 4) Rochade: Koenig und Partner noch nie gezogen, dazwischen alles frei,
    //    Koenig weder im Schach noch ueber bedrohte Felder. Der Partner
    //    landet auf dem zuletzt ueberquerten Feld. (Immer ruhig.)
    if (t.royal && !me.moved && !noisy_only) {
        const Color enemy = other(me.color);
        bool checked_origin = false, origin_attacked = false;
        for (int d : {-1, 1}) {
            int rx = x + d;
            while (rx >= 0 && rx < v.width && p.cells[static_cast<std::size_t>(y * v.width + rx)].empty()) rx += d;
            if (rx < 0 || rx >= v.width) continue;
            const Cell& partner = p.cells[static_cast<std::size_t>(y * v.width + rx)];
            if (partner.color != me.color || partner.moved ||
                !v.types[static_cast<std::size_t>(partner.type)].castle_partner)
                continue;
            // Steht der Partner genau dort, wo der Koenig hin will, springt er
            // einfach daneben (der Koenig nimmt sein Feld ein).
            if (std::abs(rx - x) < v.castle_step) continue;
            if (!checked_origin) {
                checked_origin = true;
                origin_attacked = is_attacked(v, p, from, enemy, zones);
            }
            if (origin_attacked) break;
            bool safe = true;
            for (int k = 1; k <= v.castle_step && safe; ++k)
                safe = !is_attacked(v, p, y * v.width + x + k * d, enemy, zones);
            if (!safe) continue;
            Move m;
            m.from = from;
            m.to = y * v.width + x + v.castle_step * d;
            m.kind = Kind::Castle;
            m.partner_from = y * v.width + rx;
            m.partner_to = m.to - d;
            // Der Weg zwischen beiden und beide Zielfelder muessen offen sein; die
            // zwei, die ziehen, sperren dabei nicht
            const Color side = static_cast<Color>(me.color);
            bool walled_in = zones.closed(v, p, m.to, side, from, m.partner_from) ||
                             zones.closed(v, p, m.partner_to, side, from, m.partner_from);
            for (int s = x + d; s != rx && !walled_in; s += d)
                walled_in = zones.closed(v, p, y * v.width + s, side, from, m.partner_from);
            if (walled_in) continue;
            out.push_back(m);
        }
    }
}

Position apply_move(const Variant& v, const Position& p, const Move& m) {
    Position next = p;
    Cell mover = next.cells[static_cast<std::size_t>(m.from)];
    if (m.kind == Kind::Evolve) { // nichts zieht, nur die Figur aendert sich
        mover.type = static_cast<int8_t>(m.promo);
        mover.moved = 1;
        next.cells[static_cast<std::size_t>(m.from)] = mover;
        next.ep_square = next.ep_victim = -1;
        next.halfmove = 0;
        if (next.side == BLACK) ++next.fullmove;
        next.side = other(next.side);
        return next;
    }
    // Bei der Rochade kann auf dem Zielfeld der eigene Partner stehen - kein Schlag.
    const bool is_capture = (m.kind != Kind::Castle && !next.cells[static_cast<std::size_t>(m.to)].empty()) ||
                            m.kind == Kind::EnPassant;
    const bool is_pawn = v.types[static_cast<std::size_t>(mover.type)].pawn;
    mover.moved = 1;

    next.cells[static_cast<std::size_t>(m.from)] = Cell{};
    next.ep_square = -1;
    next.ep_victim = -1;

    if (m.kind == Kind::EnPassant) next.cells[static_cast<std::size_t>(p.ep_victim)] = Cell{};
    if (m.kind == Kind::Castle) {
        Cell partner = next.cells[static_cast<std::size_t>(m.partner_from)];
        partner.moved = 1;
        next.cells[static_cast<std::size_t>(m.partner_from)] = Cell{};
        next.cells[static_cast<std::size_t>(m.partner_to)] = partner;
    }
    if (m.promo >= 0) mover.type = static_cast<int8_t>(m.promo);
    next.cells[static_cast<std::size_t>(m.to)] = mover;

    // Wandelt sich die Figur mit dem Doppelschritt um (nur auf winzigen
    // Brettern moeglich), ist sie kein Bauer mehr -> kein en passant.
    if (m.kind == Kind::Double && m.promo < 0) {
        const int fx = m.from % v.width, fy = m.from / v.width;
        const int tx = m.to % v.width, ty = m.to / v.width;
        next.ep_square = (fy + ty) / 2 * v.width + (fx + tx) / 2;
        next.ep_victim = m.to;
    }

    // Eine Verwandlung laesst sich wie ein Bauernzug nie zuruecknehmen.
    next.halfmove = (is_pawn || is_capture || m.promo >= 0) ? 0 : p.halfmove + 1;
    if (p.side == BLACK) next.fullmove = p.fullmove + 1;
    next.side = other(p.side);
    return next;
}

namespace {

void legal_from(const Variant& v, const Position& p, int from, std::vector<Move>& out, const Zones& zones,
                std::vector<Move>& pseudo) {
    pseudo.clear();
    pseudo_moves(v, p, from, pseudo, zones);
    for (const Move& m : pseudo)
        if (!in_check(v, apply_move(v, p, m), p.side)) out.push_back(m);
}

} // namespace

void legal_moves_from(const Variant& v, const Position& p, int from, std::vector<Move>& out) {
    Zones zones;
    zones.build(v, p);
    std::vector<Move> pseudo;
    legal_from(v, p, from, out, zones, pseudo);
}

// Die Zonen der Stellung nur einmal fuer alle Figuren ausrechnen
std::vector<Move> legal_moves(const Variant& v, const Position& p) {
    std::vector<Move> out, pseudo;
    Zones zones;
    zones.build(v, p);
    const int squares = v.width * v.height;
    for (int sq = 0; sq < squares; ++sq) {
        const Cell& c = p.cells[static_cast<std::size_t>(sq)];
        if (c.type >= 0 && c.color == p.side) legal_from(v, p, sq, out, zones, pseudo);
    }
    return out;
}

Status status(const Variant& v, const Position& p) {
    const int squares = v.width * v.height;
    bool has_piece = false;
    std::vector<Move> moves, pseudo;
    Zones zones;
    zones.build(v, p);
    for (int sq = 0; sq < squares; ++sq) {
        const Cell& c = p.cells[static_cast<std::size_t>(sq)];
        if (c.empty() || c.color != p.side) continue;
        has_piece = true;
        legal_from(v, p, sq, moves, zones, pseudo);
        if (!moves.empty()) return Status::Ongoing;
    }
    if (!has_piece) return Status::NoPieces;
    return in_check(v, p, p.side) ? Status::Checkmate : Status::Stalemate;
}

uint64_t perft(const Variant& v, const Position& p, int depth) {
    if (depth == 0) return 1;
    const std::vector<Move> moves = legal_moves(v, p);
    if (depth == 1) return moves.size();
    uint64_t nodes = 0;
    for (const Move& m : moves) nodes += perft(v, apply_move(v, p, m), depth - 1);
    return nodes;
}

} // namespace vmg
