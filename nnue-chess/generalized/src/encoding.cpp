#include "encoding.h"

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <functional>

namespace gnn {

namespace {

int sign(int a) { return (a > 0) - (a < 0); }

int direction_index(int ux, int uy) {
    for (int d = 0; d < vmg::kDirs; ++d)
        if (vmg::kDirDx[d] == ux && vmg::kDirDy[d] == uy) return d;
    return -1;
}

// Weiter geht es auf diesem Brett in dieser Richtung nie.
int board_limit(const vmg::Variant& v, int dir) {
    const bool dx = vmg::kDirDx[dir] != 0, dy = vmg::kDirDy[dir] != 0;
    if (dx && dy) return std::min(v.width, v.height) - 1;
    return (dx ? v.width : v.height) - 1;
}

} // namespace

bool VariantTables::reaches(int type, int dx, int dy, bool capture) const {
    const vmg::PieceType& piece = v.types[static_cast<std::size_t>(type)];
    for (const vmg::Jump& j : piece.jumps)
        if (j.dx == dx && j.dy == dy && (capture ? j.capture : j.move)) return true;
    if ((dx == 0 && dy == 0) || (dx != 0 && dy != 0 && std::abs(dx) != std::abs(dy))) return false;
    const int dir = direction_index(sign(dx), sign(dy));
    const int range = capture ? piece.slide_capture[static_cast<std::size_t>(dir)]
                              : piece.slide_move[static_cast<std::size_t>(dir)];
    return std::max(std::abs(dx), std::abs(dy)) <= range;
}

bool VariantTables::moved_matters(int type) const {
    const vmg::PieceType& piece = v.types[static_cast<std::size_t>(type)];
    return piece.royal || piece.castle_partner || (piece.pawn && piece.double_step);
}

VariantTables::VariantTables(const vmg::Variant& variant, bool extended) : v(variant) {
    v.finalize();
    width = v.width;
    height = v.height;
    types = static_cast<int>(v.types.size());
    squares = width * height;
    offsets = (2 * width - 1) * (2 * height - 1);

    mobility_move.assign(static_cast<std::size_t>(types * squares), 0.0f);
    mobility_capture.assign(static_cast<std::size_t>(types * squares), 0.0f);
    average_mobility.assign(static_cast<std::size_t>(types), 0.0f);
    type_desc.resize(static_cast<std::size_t>(types));
    value.assign(static_cast<std::size_t>(types), 0);
    square_bonus.assign(static_cast<std::size_t>(types * squares), 0);

    std::vector<std::vector<int>> edges(static_cast<std::size_t>(squares));
    for (int t = 0; t < types; ++t) {
        const vmg::PieceType& piece = v.types[static_cast<std::size_t>(t)];
        // Alle Verbindungen auf dem leeren Brett
        double forward = 0, backward = 0, total_edges = 0, sum_move = 0, sum_capture = 0;
        float most = 0;
        for (int sq = 0; sq < squares; ++sq) {
            edges[static_cast<std::size_t>(sq)].clear();
            const int x = sq % width, y = sq / width;
            int moves = 0, captures = 0;
            for (int to = 0; to < squares; ++to) {
                if (to == sq) continue;
                const int dx = to % width - x, dy = to / width - y;
                const bool m = reaches(t, dx, dy, false), c = reaches(t, dx, dy, true);
                moves += m;
                captures += c;
                if (m || c) {
                    edges[static_cast<std::size_t>(sq)].push_back(to);
                    total_edges += 1;
                    forward += dy > 0;
                    backward += dy < 0;
                }
            }
            mobility_move[static_cast<std::size_t>(t * squares + sq)] = static_cast<float>(moves);
            mobility_capture[static_cast<std::size_t>(t * squares + sq)] = static_cast<float>(captures);
            sum_move += moves;
            sum_capture += captures;
            most = std::max(most, static_cast<float>(std::max(moves, captures)));
        }
        const double avg_move = sum_move / squares, avg_capture = sum_capture / squares;
        const double mobility = (avg_move + avg_capture) / 2.0;
        average_mobility[static_cast<std::size_t>(t)] = static_cast<float>(mobility);

        // Welchen Anteil des Bretts kann die Figur ueberhaupt erreichen?
        // (Laeufer: nur seine Farbe; Bauer: nur nach vorne)
        double reachable = 0;
        std::vector<char> seen(static_cast<std::size_t>(squares));
        std::vector<int> stack;
        for (int start = 0; start < squares; ++start) {
            std::fill(seen.begin(), seen.end(), 0);
            seen[static_cast<std::size_t>(start)] = 1;
            stack.assign(1, start);
            int count = 1;
            while (!stack.empty()) {
                const int sq = stack.back();
                stack.pop_back();
                for (int to : edges[static_cast<std::size_t>(sq)])
                    if (!seen[static_cast<std::size_t>(to)]) {
                        seen[static_cast<std::size_t>(to)] = 1;
                        stack.push_back(to);
                        ++count;
                    }
            }
            reachable += static_cast<double>(count) / squares;
        }
        reachable /= squares;

        auto& d = type_desc[static_cast<std::size_t>(t)];
        d.fill(0.0f);
        int at = 0;
        for (int dir = 0; dir < vmg::kDirs; ++dir) {
            const int limit = board_limit(v, dir);
            const int m = std::min(piece.slide_move[static_cast<std::size_t>(dir)], limit);
            const int c = std::min(piece.slide_capture[static_cast<std::size_t>(dir)], limit);
            d[static_cast<std::size_t>(at++)] = m / 8.0f;
            d[static_cast<std::size_t>(at++)] = c / 8.0f;
            d[static_cast<std::size_t>(at++)] = (m > 1 && m == limit) ? 1.0f : 0.0f;
            d[static_cast<std::size_t>(at++)] = (c > 1 && c == limit) ? 1.0f : 0.0f;
        }
        const int grid = at; // 7x7 Sprungfelder um die Figur, je ziehen/schlagen
        at += 98;
        // Weitere Spruenge: je Himmelsrichtung gezaehlt (verallgemeinert besser
        // als einzelne, selten benutzte Felder).
        int far_move[vmg::kDirs] = {}, far_capture[vmg::kDirs] = {}, farthest = 0;
        for (const vmg::Jump& j : piece.jumps) {
            if (std::abs(j.dx) <= 3 && std::abs(j.dy) <= 3) {
                const int cell = (j.dy + 3) * 7 + (j.dx + 3);
                if (j.move) d[static_cast<std::size_t>(grid + 2 * cell)] = 1.0f;
                if (j.capture) d[static_cast<std::size_t>(grid + 2 * cell + 1)] = 1.0f;
            } else {
                const int sector = direction_index(sign(j.dx), sign(j.dy));
                far_move[sector] += j.move;
                far_capture[sector] += j.capture;
                farthest = std::max({farthest, std::abs(j.dx), std::abs(j.dy)});
            }
        }
        for (int sector = 0; sector < vmg::kDirs; ++sector) {
            d[static_cast<std::size_t>(at++)] = far_move[sector] / 4.0f;
            d[static_cast<std::size_t>(at++)] = far_capture[sector] / 4.0f;
        }
        d[static_cast<std::size_t>(at++)] = farthest / 15.0f;
        d[static_cast<std::size_t>(at++)] = static_cast<float>(avg_move / 16.0);
        d[static_cast<std::size_t>(at++)] = static_cast<float>(avg_capture / 16.0);
        d[static_cast<std::size_t>(at++)] = static_cast<float>(reachable);
        d[static_cast<std::size_t>(at++)] = static_cast<float>(total_edges > 0 ? forward / total_edges : 0);
        d[static_cast<std::size_t>(at++)] = static_cast<float>(total_edges > 0 ? backward / total_edges : 0);
        d[static_cast<std::size_t>(at++)] = most / 32.0f;
        for (bool flag : {piece.royal, piece.castle_partner, piece.pawn, piece.double_step, piece.en_passant,
                          piece.promotion})
            d[static_cast<std::size_t>(at++)] = flag ? 1.0f : 0.0f;
        d[static_cast<std::size_t>(at++)] = width / 16.0f;
        d[static_cast<std::size_t>(at++)] = height / 16.0f;
        d[static_cast<std::size_t>(at++)] = squares / 256.0f;
        d[static_cast<std::size_t>(at++)] = v.castle_step / 4.0f;
        static_assert(32 + 98 + 17 + 6 + 6 + 4 == kTypeDimBase);

        // Handwert aus der Beweglichkeit. An Standardschach geeicht: Springer
        // 300, Laeufer (nur eine Farbe!) etwa 300, Dame etwa 900.
        if (piece.royal) value[static_cast<std::size_t>(t)] = 0;
        else if (piece.pawn) value[static_cast<std::size_t>(t)] = 100;
        else
            value[static_cast<std::size_t>(t)] = static_cast<int>(std::clamp(
                300.0 * std::pow(std::max(mobility, 0.25), 0.75) * std::sqrt(reachable) / 3.47, 60.0, 2500.0));
        for (int sq = 0; sq < squares; ++sq) {
            const double here = (mobility_move[static_cast<std::size_t>(t * squares + sq)] +
                                 mobility_capture[static_cast<std::size_t>(t * squares + sq)]) / 2.0;
            double bonus = 0;
            if (piece.pawn) {
                // Vorruecken lohnt sich, mit Umwandlung deutlich mehr.
                const double progress = static_cast<double>(sq / width) / (height - 1);
                bonus = (piece.promotion ? 120.0 : 25.0) * progress * progress * progress;
            } else if (!piece.royal) {
                bonus = std::clamp(5.0 * (here - mobility), -40.0, 40.0);
            }
            square_bonus[static_cast<std::size_t>(t * squares + sq)] = static_cast<int>(std::lround(bonus));
        }
    }
    if (extended) apply_extended_rules();
    piece_score.assign(static_cast<std::size_t>(2 * types * squares), 0);
    for (int color = 0; color < 2; ++color)
        for (int t = 0; t < types; ++t)
            for (int sq = 0; sq < squares; ++sq) {
                const int view = color == vmg::WHITE ? sq : (height - 1 - sq / width) * width + sq % width;
                piece_score[static_cast<std::size_t>((color * types + t) * squares + sq)] =
                    value[static_cast<std::size_t>(t)] + square_bonus[static_cast<std::size_t>(t * squares + view)];
            }
    for (int t = 0; t < types; ++t)
        if (moved_matters(t)) moved_mask |= 1u << t;
}

namespace {
constexpr int kZoneShelter = 80; // Koenig in einer Sperrzone: dort kommt kaum jemand an ihn heran
}

// Wert und Beschreibung fuer Verwandlungen, Sperrfelder und das Schlagen
// eigener Figuren. Ohne diese Regeln aendert sich nichts.
void VariantTables::apply_extended_rules() {
    const std::vector<int> by_movement = value;
    // Sperr- oder Abwehrfelder, die im Mittel auf dem Brett liegen (und die direkt daneben)
    auto zone = [&](const std::vector<vmg::Offset>& offsets, int& adjacent) {
        adjacent = 0;
        double total = 0;
        for (const vmg::Offset& o : offsets) {
            const int across = std::max(0, width - std::abs(o.dx)), along = std::max(0, height - std::abs(o.dy));
            total += static_cast<double>(across * along) / squares;
            adjacent += std::abs(o.dx) <= 1 && std::abs(o.dy) <= 1;
        }
        return total;
    };
    // Was eine Figur unter allen ihren Regeln wert ist. Verwandlungen fuehren
    // nie im Kreis (validate), die Zielfigur wird also zuerst bewertet.
    std::vector<int> worth(static_cast<std::size_t>(types), -1);
    std::function<int(int)> worth_of;
    // Wohin eine Verwandlung fuehrt: bei "beliebig" zur besten Wahl
    auto target_worth = [&](const vmg::PieceType& piece, const vmg::Transform& change) {
        if (change.to != vmg::kAnyTarget) return worth_of(change.to);
        int best = 0;
        for (int target : piece.any_targets) best = std::max(best, worth_of(target));
        return best;
    };
    worth_of = [&](int type) -> int {
        int& known = worth[static_cast<std::size_t>(type)];
        if (known >= 0) return known;
        const vmg::PieceType& piece = v.types[static_cast<std::size_t>(type)];
        const double base = by_movement[static_cast<std::size_t>(type)];
        known = static_cast<int>(base);
        if (piece.royal) return known;
        double total = base;
        if (piece.on_move.when != vmg::Change::Never) {
            // Pflicht: nach dem ersten Zug ist sie die andere Figur. Freiwillig:
            // nur der Gewinn zaehlt.
            const double other = target_worth(piece, piece.on_move);
            total += piece.on_move.when == vmg::Change::Forced ? 0.65 * (other - base)
                                                              : 0.6 * std::max(0.0, other - base);
        }
        if (piece.on_capture.when != vmg::Change::Never) {
            const double other = target_worth(piece, piece.on_capture);
            total += piece.on_capture.when == vmg::Change::Forced ? 0.4 * (other - base)
                                                                 : 0.35 * std::max(0.0, other - base);
        }
        // Evolution kostet einen Zug, ist aber nie Pflicht
        if (piece.evolve.when != vmg::Change::Never)
            total += 0.5 * std::max(0.0, target_worth(piece, piece.evolve) - base);
        if (piece.captures_own) total += 0.04 * base + 5;
        int adjacent = 0;
        const double blocked = zone(piece.blocks, adjacent);
        if (blocked > 0) total += 20.0 * std::sqrt(blocked);
        // Abwehr haelt nur Gegner auf und ist deshalb mehr wert als eine Sperre fuer alle
        const double warded = zone(piece.wards, adjacent);
        if (warded > 0) total += 35.0 * std::sqrt(warded);
        known = static_cast<int>(std::lround(std::clamp(total, 20.0, 3500.0)));
        return known;
    };
    for (int type = 0; type < types; ++type) {
        const vmg::PieceType& piece = v.types[static_cast<std::size_t>(type)];
        if (!piece.royal) value[static_cast<std::size_t>(type)] = worth_of(type);
        // die zusaetzlichen Netz-Eingaben (ohne erweiterte Regeln alle 0)
        float* d = type_desc[static_cast<std::size_t>(type)].data() + kTypeDimBase;
        const int base = by_movement[static_cast<std::size_t>(type)];
        auto gain = [&](const vmg::Transform& change) {
            return std::clamp((target_worth(piece, change) - base) / 900.0f, -3.0f, 3.0f);
        };
        d[0] = piece.captures_own ? 1.0f : 0.0f;
        if (piece.on_move.when != vmg::Change::Never) {
            d[1] = 1.0f;
            d[2] = piece.on_move.when == vmg::Change::Forced ? 1.0f : 0.0f;
            d[3] = gain(piece.on_move);
        }
        if (piece.evolve.when != vmg::Change::Never && piece.on_move.when == vmg::Change::Never) {
            d[1] = 1.0f; // fuer das Netz wie eine freiwillige Verwandlung beim Ziehen
            d[3] = gain(piece.evolve);
        }
        if (piece.on_capture.when != vmg::Change::Never) {
            d[4] = 1.0f;
            d[5] = piece.on_capture.when == vmg::Change::Forced ? 1.0f : 0.0f;
            d[6] = gain(piece.on_capture);
        }
        int adjacent = 0;
        d[7] = static_cast<float>(std::min(4.0, zone(piece.blocks, adjacent) / 8.0));
        d[8] = adjacent / 8.0f;
        d[9] = static_cast<float>(std::min(4.0, zone(piece.wards, adjacent) / 8.0));
        d[10] = adjacent / 8.0f;
        d[11] = piece.any_targets.size() / 8.0f; // so viele Figuren stehen bei "beliebig" zur Wahl
        static_assert(kExtensionDim == 12);
    }
    shelter = false; // besetzte Felder schuetzt keine Zone mehr
}

void VariantTables::square_features(int type, int view_square, bool moved, float* out) const {
    const int x = view_square % width, y = view_square / width;
    const float fx = width > 1 ? 2.0f * x / (width - 1) - 1.0f : 0.0f;
    const float fy = height > 1 ? 2.0f * y / (height - 1) - 1.0f : 0.0f;
    const vmg::PieceType& piece = v.types[static_cast<std::size_t>(type)];
    int i = 0;
    out[i++] = fx;
    out[i++] = std::fabs(fx);
    out[i++] = static_cast<float>(y) / (height - 1);
    out[i++] = std::min(1.0f, (height - 1 - y) / 8.0f);
    out[i++] = std::min(1.0f, y / 8.0f);
    out[i++] = 1.0f - std::max(std::fabs(fx), std::fabs(fy));
    out[i++] = std::min({x, width - 1 - x, y, height - 1 - y}) / 4.0f;
    out[i++] = mobility_move[static_cast<std::size_t>(type * squares + view_square)] / 16.0f;
    out[i++] = mobility_capture[static_cast<std::size_t>(type * squares + view_square)] / 16.0f;
    out[i++] = moved ? 1.0f : 0.0f;
    out[i++] = static_cast<float>((x + y) & 1);
    out[i++] = (piece.pawn && piece.double_step && !moved) ? 1.0f : 0.0f;
    static_assert(kSquareDim == 12);
}

void VariantTables::relation_features(int type, int dx, int dy, int relation, float* out) const {
    const int distance = std::max(std::abs(dx), std::abs(dy));
    int i = 0;
    out[i++] = dx / 8.0f;
    out[i++] = dy / 8.0f;
    out[i++] = std::abs(dx) / 8.0f;
    out[i++] = std::abs(dy) / 8.0f;
    out[i++] = distance / 8.0f;
    out[i++] = distance <= 1 ? 1.0f : 0.0f;
    out[i++] = (dx == 0 || dy == 0 || std::abs(dx) == std::abs(dy)) ? 1.0f : 0.0f;
    out[i++] = reaches(type, dx, dy, true) ? 1.0f : 0.0f;
    out[i++] = reaches(type, dx, dy, false) ? 1.0f : 0.0f;
    out[i++] = relation == kEnemyKing ? 1.0f : 0.0f;
    out[i++] = relation == kOwnKing ? 1.0f : 0.0f;
    static_assert(kRelDim == 11);
}

PieceFeature piece_feature(const VariantTables& t, const vmg::Cell& c, int sq, const RoyalSquares& royals) {
    const int x = t.v.file_of[static_cast<std::size_t>(sq)];
    // Besitzer-Sicht: fuer Schwarz gespiegelt - unabhaengig davon, wer zieht.
    auto view_y = [&](int square) {
        const int rank = t.v.rank_of[static_cast<std::size_t>(square)];
        return c.color == vmg::WHITE ? rank : t.height - 1 - rank;
    };
    const int y = view_y(sq);
    auto nearest = [&](int color, bool skip_self) -> int16_t {
        int best = -1, best_distance = 1000, best_index = 0;
        for (int i = 0; i < royals.count[color]; ++i) {
            const int king = royals.square[color][i];
            if (skip_self && king == sq) continue;
            const int dx = t.v.file_of[static_cast<std::size_t>(king)] - x, dy = view_y(king) - y;
            const int distance = std::max(std::abs(dx), std::abs(dy)) * 64 + std::abs(dx);
            if (distance < best_distance) {
                best_distance = distance;
                best = king;
                best_index = t.offset_index(dx, dy);
            }
        }
        return best < 0 ? int16_t(-1) : static_cast<int16_t>(best_index);
    };
    PieceFeature f;
    f.side = c.color;
    f.type = static_cast<uint8_t>(c.type);
    f.square = static_cast<uint16_t>(y * t.width + x);
    f.moved = (c.moved && t.moved_matters(c.type)) ? 1 : 0;
    f.enemy_king = nearest(1 - c.color, false);
    f.own_king = nearest(c.color, true);
    return f;
}

void extract_features(const VariantTables& t, const vmg::Position& p, std::vector<PieceFeature>& out,
                      float* globals) {
    out.clear();
    RoyalSquares royals;
    int counts[2] = {0, 0};
    for (int sq = 0; sq < t.squares; ++sq) {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
        if (!c.empty() && t.v.types[static_cast<std::size_t>(c.type)].royal &&
            royals.count[c.color] < vmg::kMaxRoyalsPerSide * 4)
            royals.square[c.color][royals.count[c.color]++] = sq;
    }
    for (int sq = 0; sq < t.squares; ++sq) {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
        if (c.empty()) continue;
        PieceFeature f = piece_feature(t, c, sq, royals);
        f.side = c.color == p.side ? 0 : 1; // Seite am Zug zuerst
        out.push_back(f);
        ++counts[f.side];
    }
    globals[0] = t.width / 16.0f;
    globals[1] = t.height / 16.0f;
    globals[2] = counts[0] / 32.0f;
    globals[3] = counts[1] / 32.0f;
    globals[4] = royals.count[p.side] ? 1.0f : 0.0f;
    globals[5] = royals.count[vmg::other(p.side)] ? 1.0f : 0.0f;
    static_assert(kGlobalDim == 6);
}

int handcrafted_eval(const VariantTables& t, const vmg::Position& p) {
    int score = 0;
    for (int sq = 0; sq < t.squares; ++sq) {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
        if (c.empty()) continue;
        const int worth = t.piece_score[static_cast<std::size_t>((c.color * t.types + c.type) * t.squares + sq)];
        score += c.color == p.side ? worth : -worth;
    }
    if (t.shelter) {
        for (int sq = 0; sq < t.squares; ++sq) {
            const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
            // gesperrt durch irgendeine andere Figur: dort kann der Koenig
            // (ausser von der sperrenden Figur selbst) nicht geschlagen werden
            if (!c.empty() && (t.v.royal_mask >> c.type & 1u) && vmg::is_blocked(t.v, p, sq, sq))
                score += c.color == p.side ? kZoneShelter : -kZoneShelter;
        }
    }
    return score;
}

int rules_eval(const VariantTables& t, const vmg::Position& p) {
    int score = handcrafted_eval(t, p);
    if ((t.wall_mobility == 0 && t.wall_protect == 0 && t.wall_ward == 0) || !(t.v.has_blocks || t.v.has_wards)) return score;
    static thread_local std::vector<int> reach;
    int mobility[2] = {0, 0}, protect[2] = {0, 0}, wards[2] = {0, 0}, sliders[2] = {0, 0};
    static thread_local std::vector<int> zone;
    vmg::Zones zones; // einmal fuer alle Figuren
    if (t.wall_mobility) zones.build(t.v, p);
    for (int sq = 0; sq < t.squares; ++sq) {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
        if (c.empty()) continue;
        const vmg::PieceType& type = t.v.types[static_cast<std::size_t>(c.type)];
        if (t.wall_ward) {
            int far = 0;
            for (int d = 0; d < vmg::kDirs; ++d) far += type.slide_move[static_cast<std::size_t>(d)] > 2;
            if (far >= 2 && !type.royal && !type.pawn) ++sliders[c.color];
            if (!type.wards.empty()) {
                zone.clear();
                vmg::warded_by(t.v, p, sq, zone);
                for (int z : zone) wards[c.color] += p.cells[static_cast<std::size_t>(z)].empty();
            }
        }
        if (t.wall_protect && !type.royal && !type.pawn && vmg::is_blocked(t.v, p, sq, sq))
            protect[c.color] += t.value[static_cast<std::size_t>(c.type)];
        if (t.wall_mobility && !type.royal && !type.pawn) {
            reach.clear();
            vmg::attack_squares(t.v, p, sq, reach, true, zones);
            int free = 0;
            for (int target : reach) {
                const vmg::Cell& there = p.cells[static_cast<std::size_t>(target)];
                if (there.empty() || there.color != c.color) ++free;
            }
            mobility[c.color] += free;
        }
    }
    const int me = p.side, other = 1 - p.side;
    score += t.wall_mobility * (mobility[me] - mobility[other]);
    score += t.wall_protect * (protect[me] - protect[other]) / 100;
    score += t.wall_ward * (wards[me] * sliders[other] - wards[other] * sliders[me]);
    return score;
}

} // namespace gnn
