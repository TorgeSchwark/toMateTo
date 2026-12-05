// Tests des allgemeinen Zuggenerators:
//  1) Perft von Standardschach gegen die veroeffentlichten Referenzzahlen
//     (chessprogramming.org "Perft Results", Stellungen 1-5). Das deckt
//     Rochade, en passant, Umwandlung, Fesselungen und Doppelschach ab.
//  2) Gezielte Tests fuer das, was es im Standardschach nicht gibt.

#include <algorithm>
#include <cstdio>
#include <cstring>
#include <random>
#include <set>
#include <string>
#include <vector>

#include "../src/movegen.h"
#include "../src/standard.h"

using namespace vmg;

namespace {

int failures = 0;

void check(bool ok, const std::string& what) {
    if (!ok) {
        std::printf("FAIL: %s\n", what.c_str());
        ++failures;
    }
}

std::set<int> targets(const Variant& v, const Position& p, int from, Kind kind = Kind::Normal) {
    std::vector<Move> moves;
    legal_moves_from(v, p, from, moves);
    std::set<int> out;
    for (const Move& m : moves)
        if (m.kind == kind) out.insert(m.to);
    return out;
}

void put(const Variant& v, Position& p, int type, Color c, int x, int y, bool moved = false) {
    p.cells[static_cast<std::size_t>(y * v.width + x)] =
        Cell{static_cast<int8_t>(type), c, static_cast<uint8_t>(moved)};
}

PieceType slide(std::initializer_list<int> dirs, int move_range, int capture_range) {
    PieceType t;
    for (int d : dirs) {
        t.slide_move[static_cast<std::size_t>(d)] = move_range;
        t.slide_capture[static_cast<std::size_t>(d)] = capture_range;
    }
    return t;
}

void test_perft(int max_depth_limit) {
    struct Case {
        const char* fen;
        std::vector<unsigned long long> expected; // Tiefe 1, 2, ...
    };
    const std::vector<Case> cases = {
        {"rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", {20, 400, 8902, 197281, 4865609}},
        {"r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1", {48, 2039, 97862, 4085603}},
        {"8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1", {14, 191, 2812, 43238, 674624}},
        {"r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1", {6, 264, 9467, 422333}},
        {"rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8", {44, 1486, 62379, 2103487}},
    };
    for (const Case& c : cases) {
        Position p;
        std::string error;
        check(parse_fen(c.fen, p, error), std::string("parse ") + c.fen + " " + error);
        for (std::size_t d = 1; d <= c.expected.size() && static_cast<int>(d) <= max_depth_limit; ++d) {
            const unsigned long long nodes = perft(standard_chess(), p, static_cast<int>(d));
            std::printf("  perft(%zu) = %llu (expected %llu) %s\n", d, nodes, c.expected[d - 1],
                        nodes == c.expected[d - 1] ? "ok" : "MISMATCH");
            check(nodes == c.expected[d - 1], std::string("perft ") + c.fen);
        }
        std::fflush(stdout);
    }
}

void test_limited_and_asymmetric_slides() {
    Variant v;
    v.width = v.height = 8;
    PieceType t;                    // vorwaerts max. 3, rechts max. 1, rueckwaerts unbegrenzt
    t.slide_move[0] = 3;
    t.slide_move[2] = 1;
    t.slide_move[4] = 7;
    v.types = {t};
    v.finalize();
    Position p;
    put(v, p, 0, WHITE, 3, 3);
    check(targets(v, p, 27) == std::set<int>{35, 43, 51, 28, 19, 11, 3}, "limited slide, white");
    // Schwarz spiegelt vorwaerts/rueckwaerts, nicht links/rechts.
    Position q;
    q.side = BLACK;
    put(v, q, 0, BLACK, 3, 3);
    check(targets(v, q, 27) == std::set<int>{19, 11, 3, 28, 35, 43, 51, 59}, "limited slide, black mirrored");
}

void test_jump_ignores_blockers_and_modes() {
    Variant v;
    v.width = v.height = 5;
    PieceType jumper;
    jumper.jumps = {{0, 2, true, false}, {2, 2, false, true}}; // nur ziehen / nur schlagen
    PieceType wall = slide({}, 0, 0);
    v.types = {jumper, wall};
    v.finalize();
    Position p;
    put(v, p, 0, WHITE, 0, 0);
    put(v, p, 1, WHITE, 0, 1); // Blocker direkt davor
    check(targets(v, p, 0) == std::set<int>{10}, "jump over a blocker, capture-only square empty -> no move");
    put(v, p, 1, BLACK, 2, 2);
    check(targets(v, p, 0) == std::set<int>({10, 12}), "capture-only jump captures an enemy");
    put(v, p, 1, BLACK, 0, 2);
    check(targets(v, p, 0) == std::set<int>({12}), "move-only jump cannot capture");
    check(is_attacked(v, p, 12, WHITE) && !is_attacked(v, p, 10, WHITE), "attacks follow capture rules only");
}

void test_blocked_slider_attack() {
    Variant v;
    v.width = v.height = 16;
    v.types = {slide({2}, 15, 5), slide({}, 0, 0)}; // nach rechts: ziehen 15, schlagen nur bis 5
    v.finalize();
    Position p;
    put(v, p, 0, WHITE, 0, 0);
    check(is_attacked(v, p, 5, WHITE) && !is_attacked(v, p, 6, WHITE), "capture range limits attacks");
    put(v, p, 1, BLACK, 3, 0);
    check(!is_attacked(v, p, 4, WHITE) && is_attacked(v, p, 3, WHITE), "blocker stops attacks");
    check(targets(v, p, 0) == std::set<int>{1, 2, 3}, "slide stops at a capture");
}

// Koenig + Turm auf einem 10 Felder breiten Brett, Koenig zieht 3 (wie Capablanca).
void test_castling_wide_board() {
    Variant v;
    v.width = 10;
    v.height = 8;
    v.castle_step = 3;
    PieceType king = slide({0, 1, 2, 3, 4, 5, 6, 7}, 1, 1);
    king.royal = true;
    PieceType rook = slide({0, 2, 4, 6}, 15, 15);
    rook.castle_partner = true;
    v.types = {king, rook};
    v.finalize();
    Position p;
    put(v, p, 0, WHITE, 5, 0);
    put(v, p, 1, WHITE, 0, 0);
    put(v, p, 1, WHITE, 9, 0);
    put(v, p, 0, BLACK, 5, 7);
    check(targets(v, p, 5, Kind::Castle) == std::set<int>{8, 2}, "castle both sides with step 3");
    std::vector<Move> moves;
    legal_moves_from(v, p, 5, moves);
    for (const Move& m : moves) {
        if (m.kind != Kind::Castle) continue;
        const Position after = apply_move(v, p, m);
        const int partner_x = m.to == 8 ? 7 : 3;
        check(after.cells[static_cast<std::size_t>(partner_x)].type == 1, "partner lands next to the king");
    }
    // Bedrohtes Durchgangsfeld verbietet nur diese Seite.
    put(v, p, 1, BLACK, 7, 5);
    check(targets(v, p, 5, Kind::Castle) == std::set<int>{2}, "no castling through an attacked square");
    // Schon gezogener Turm: keine Rochade.
    put(v, p, 1, WHITE, 0, 0, true);
    check(targets(v, p, 5, Kind::Castle).empty(), "moved partner cannot castle");
    // Partner genau auf dem Zielfeld des Koenigs: er springt daneben.
    Position near;
    put(v, near, 0, WHITE, 5, 0);
    put(v, near, 1, WHITE, 2, 0);
    put(v, near, 0, BLACK, 5, 7);
    check(targets(v, near, 5, Kind::Castle) == std::set<int>{2}, "partner on the king's target square");
    std::vector<Move> swaps;
    legal_moves_from(v, near, 5, swaps);
    for (const Move& m : swaps) {
        if (m.kind != Kind::Castle) continue;
        const Position after = apply_move(v, near, m);
        check(after.cells[2].type == 0 && after.cells[3].type == 1 && after.cells[5].empty() && after.halfmove == 1,
              "king takes the partner's square, partner steps beside it");
    }
}

// Berolina-Bauer (zieht diagonal, schlaegt gerade): Doppelschritt diagonal,
// en passant auf das uebersprungene Feld.
void test_generalized_pawn() {
    Variant v;
    v.width = v.height = 8;
    PieceType pawn;
    pawn.pawn = pawn.double_step = pawn.en_passant = pawn.promotion = true;
    pawn.slide_move[1] = pawn.slide_move[7] = 1;
    pawn.slide_capture[0] = 1;
    PieceType queen = slide({0, 1, 2, 3, 4, 5, 6, 7}, 7, 7);
    v.types = {pawn, queen};
    v.finalize();
    Position p;
    put(v, p, 0, WHITE, 3, 1);
    put(v, p, 0, BLACK, 5, 4); // schlaegt gerade: von f5 nach f4
    check(targets(v, p, 11, Kind::Double) == std::set<int>{25, 29}, "diagonal double step");
    std::vector<Move> moves;
    legal_moves_from(v, p, 11, moves);
    Position after = p;
    for (const Move& m : moves)
        if (m.kind == Kind::Double && m.to == 29) after = apply_move(v, p, m);
    check(after.ep_square == 20 && after.ep_victim == 29, "ep square is the skipped square");

    Position q = after; // Schwarz schlaegt e3? Der Bauer auf e5 schlaegt gerade nach vorn (-y).
    q.cells[static_cast<std::size_t>(4 * 8 + 5)] = Cell{};
    put(v, q, 0, BLACK, 4, 3);
    const auto ep = targets(v, q, 3 * 8 + 4, Kind::EnPassant);
    check(ep == std::set<int>{20}, "en passant capture onto the skipped square");

    // Umwandlung: letzte Reihe, Ziele = alle Nicht-Koenige/Nicht-Bauern.
    Position r;
    put(v, r, 0, WHITE, 0, 6, true);
    std::vector<Move> promo;
    legal_moves_from(v, r, 48, promo);
    check(promo.size() == 1 && promo[0].promo == 1, "promotion to the only eligible piece");
    check(apply_move(v, r, promo[0]).cells[static_cast<std::size_t>(promo[0].to)].type == 1, "piece changes type");
}

void test_multiple_kings_and_status() {
    Variant v;
    v.width = v.height = 5;
    PieceType king = slide({0, 1, 2, 3, 4, 5, 6, 7}, 1, 1);
    king.royal = true;
    PieceType rook = slide({0, 2, 4, 6}, 15, 15);
    v.types = {king, rook};
    v.finalize();
    Position p;
    put(v, p, 0, WHITE, 0, 0);
    put(v, p, 0, WHITE, 4, 0);
    put(v, p, 1, BLACK, 4, 3); // bedroht den zweiten Koenig entlang der Linie
    check(in_check(v, p, WHITE), "any attacked king means check");
    std::vector<Move> moves = legal_moves(v, p);
    for (const Move& m : moves) check(!in_check(v, apply_move(v, p, m), WHITE), "no move leaves a king in check");
    check(targets(v, p, 0).empty(), "the other king may not move while one king stays attacked");

    Position mate; // Ecke, zwei Tuerme
    put(v, mate, 0, WHITE, 0, 0);
    put(v, mate, 1, BLACK, 4, 0);
    put(v, mate, 1, BLACK, 4, 1);
    check(status(v, mate) == Status::Checkmate, "checkmate detected");
    Position none;
    put(v, none, 1, BLACK, 4, 4);
    check(status(v, none) == Status::NoPieces, "side without pieces detected");
}

// attack_squares (fuer die rote Markierung) muss genau zu is_attacked (fuer
// Schach und Matt) passen: ein Feld ist bedroht, wenn es in der Schlagmenge
// irgendeiner Figur der Farbe liegt. Geprueft in vielen zufaelligen
// Stellungen mit zufaellig erfundenen Figuren auf verschiedenen Brettern.
void test_attacks_match_is_attacked() {
    std::mt19937 rng(20261127);
    auto roll = [&](int lo, int hi) { return std::uniform_int_distribution<int>(lo, hi)(rng); };
    long compared = 0, mismatches = 0, line_mismatches = 0;
    for (int round = 0; round < 3000; ++round) {
        Variant v;
        const bool standard = round % 3 == 0;
        if (standard) {
            v = standard_chess();
        } else {
            v.width = roll(3, vmg::kMaxSize);
            v.height = roll(3, vmg::kMaxSize);
            for (int t = roll(1, 4); t > 0; --t) {
                PieceType type;
                for (int d = 0; d < kDirs; ++d) {
                    if (roll(0, 3) == 0) type.slide_move[static_cast<std::size_t>(d)] = roll(1, 15);
                    if (roll(0, 3) == 0) type.slide_capture[static_cast<std::size_t>(d)] = roll(1, 15);
                }
                for (int j = roll(0, 4); j > 0; --j) {
                    const int dx = roll(-4, 4), dy = roll(-4, 4);
                    if (dx || dy) type.jumps.push_back(Jump{dx, dy, roll(0, 1) == 1, roll(0, 1) == 1});
                }
                v.types.push_back(type);
            }
            v.finalize();
        }
        Position p;
        const int squares = v.width * v.height;
        for (int sq = 0; sq < squares; ++sq)
            if (roll(0, 3) == 0)
                p.cells[static_cast<std::size_t>(sq)] =
                    Cell{static_cast<int8_t>(roll(0, static_cast<int>(v.types.size()) - 1)),
                         roll(0, 1) ? WHITE : BLACK, 1};
        for (Color color : {WHITE, BLACK}) {
            std::set<int> covered;
            for (int from = 0; from < squares; ++from) {
                const Cell& c = p.cells[static_cast<std::size_t>(from)];
                if (c.empty() || c.color != color) continue;
                std::vector<int> list;
                attack_squares(v, p, from, list);
                check(std::set<int>(list.begin(), list.end()).size() == list.size(), "no square listed twice");
                covered.insert(list.begin(), list.end());

                // Schlaglinien (eigene Figuren durchsichtig) muessen genau dem
                // entsprechen, was die Figur koennte, wenn alle anderen eigenen
                // Figuren vom Brett genommen waeren.
                std::vector<int> lines, alone;
                attack_squares(v, p, from, lines, false);
                Position stripped = p;
                for (int sq = 0; sq < squares; ++sq) {
                    Cell& other_cell = stripped.cells[static_cast<std::size_t>(sq)];
                    if (sq != from && !other_cell.empty() && other_cell.color == color) other_cell = Cell{};
                }
                attack_squares(v, stripped, from, alone);
                if (std::set<int>(lines.begin(), lines.end()) != std::set<int>(alone.begin(), alone.end()) ||
                    std::set<int>(lines.begin(), lines.end()).size() != lines.size())
                    ++line_mismatches;
            }
            for (int sq = 0; sq < squares; ++sq, ++compared)
                if (is_attacked(v, p, sq, color) != (covered.count(sq) == 1)) ++mismatches;
        }
    }
    std::printf("attack squares vs. is_attacked: %ld squares compared, %ld mismatches\n", compared, mismatches);
    check(mismatches == 0, "attack_squares agrees with is_attacked");
    std::printf("capture lines vs. board without own pieces: %ld mismatches\n", line_mismatches);
    check(line_mismatches == 0, "capture lines ignore exactly the own pieces");
}

// Die Dame in der Grundstellung: ihre Linien gehen durch die eigenen Figuren
// und enden erst an einem Gegner (d7) oder am Brettrand.
void test_queen_lines_in_start_position() {
    const Position p = start_position(standard_chess());
    std::vector<int> lines, real;
    attack_squares(standard_chess(), p, 3, lines, false);
    attack_squares(standard_chess(), p, 3, real);
    check(std::set<int>(lines.begin(), lines.end()) ==
              std::set<int>({11, 19, 27, 35, 43, 51, 12, 21, 30, 39, 4, 5, 6, 7, 2, 1, 0, 10, 17, 24}),
          "queen lines pass own pieces and stop at the enemy pawn on d7");
    check(std::set<int>(real.begin(), real.end()) == std::set<int>({2, 4, 10, 11, 12}),
          "real attacks stop at the first piece");
}

void test_attack_squares_examples() {
    Variant v;
    v.width = v.height = 5;
    PieceType pawn;                 // zieht vorwaerts, schlaegt schraeg
    pawn.slide_move[0] = 1;
    pawn.slide_capture[1] = pawn.slide_capture[7] = 1;
    PieceType rook = slide({0, 2}, 15, 15);
    v.types = {pawn, rook};
    v.finalize();
    Position p;
    put(v, p, 0, BLACK, 2, 3);
    std::vector<int> out;
    attack_squares(v, p, 17, out);
    check(std::set<int>(out.begin(), out.end()) == std::set<int>({11, 13}),
          "empty squares count, move-only squares do not, black is mirrored");
    put(v, p, 1, WHITE, 0, 0);
    put(v, p, 0, WHITE, 0, 2); // eigene Figur: gedeckt, dahinter Schluss
    out.clear();
    attack_squares(v, p, 0, out);
    check(std::set<int>(out.begin(), out.end()) == std::set<int>({5, 10, 1, 2, 3, 4}),
          "defended own piece included, nothing behind it");
}

// ---- erweiterte Regeln: Sperrfelder, Verwandlung, eigene Figuren schlagen ----

// Alle erlaubten Zuege einer Figur als (Zielfeld, kommt an als).
std::set<std::pair<int, int>> arrivals(const Variant& v, const Position& p, int from) {
    std::vector<Move> moves;
    legal_moves_from(v, p, from, moves);
    std::set<std::pair<int, int>> out;
    for (const Move& m : moves) out.insert({m.to, m.promo});
    check(out.size() == moves.size(), "no move listed twice");
    return out;
}

std::set<int> all_targets(const Variant& v, const Position& p, int from) {
    std::set<int> out;
    for (const auto& a : arrivals(v, p, from)) out.insert(a.first);
    return out;
}

bool has(const std::set<int>& set, int value) { return set.count(value) == 1; }

Move the_move(const Variant& v, const Position& p, int from, int to, int promo = -1) {
    std::vector<Move> moves;
    legal_moves_from(v, p, from, moves);
    for (const Move& m : moves)
        if (m.to == to && m.promo == promo) return m;
    check(false, "expected move " + std::to_string(from) + "-" + std::to_string(to) + " is legal");
    return Move{from, to, promo};
}

int at(int x, int y) { return y * 8 + x; } // alle Beispiele auf 8x8

Variant board8(std::vector<PieceType> types) {
    Variant v;
    v.width = v.height = 8;
    v.types = std::move(types);
    v.finalize();
    return v;
}

PieceType king_type() {
    PieceType t = slide({0, 1, 2, 3, 4, 5, 6, 7}, 1, 1);
    t.royal = true;
    return t;
}

PieceType rook_type() { return slide({0, 2, 4, 6}, 7, 7); }

PieceType knight_type() {
    PieceType t;
    for (const auto& [dx, dy] : {std::pair{1, 2}, {2, 1}, {2, -1}, {1, -2}, {-1, -2}, {-2, -1}, {-2, 1}, {-1, 2}})
        t.jumps.push_back(Jump{dx, dy, true, true});
    return t;
}

std::vector<Offset> ring() {
    return {{0, 1}, {1, 1}, {1, 0}, {1, -1}, {0, -1}, {-1, -1}, {-1, 0}, {-1, 1}};
}

void test_capture_own_pieces() {
    PieceType eater = rook_type();
    eater.captures_own = true;
    PieceType hopper = knight_type();
    hopper.captures_own = true;
    hopper.jumps.push_back(Jump{0, 1, true, false}); // nur ziehen: schlaegt auch Eigene nicht
    const Variant v = board8({king_type(), rook_type(), eater, hopper});
    Position p;
    put(v, p, 0, WHITE, 4, 0);
    put(v, p, 0, BLACK, 4, 7);
    put(v, p, 2, WHITE, 0, 0);
    put(v, p, 1, WHITE, 0, 2); // eigener Turm auf a3
    std::set<int> t = all_targets(v, p, at(0, 0));
    check(has(t, at(0, 2)) && !has(t, at(0, 3)), "own piece can be taken, nothing behind it");
    check(has(t, at(3, 0)) && !has(t, at(4, 0)), "never the own king");
    Position after = apply_move(v, p, the_move(v, p, at(0, 0), at(0, 2)));
    int pieces = 0;
    for (const Cell& c : after.cells) pieces += !c.empty();
    check(pieces == 3 && after.cells[static_cast<std::size_t>(at(0, 2))].type == 2, "the own piece is gone");
    check(after.halfmove == 0 && after.side == BLACK, "taking an own piece is a capture and uses the turn");
    // ein normaler Turm darf das nicht
    check(!has(all_targets(v, p, at(0, 2)), at(0, 0)), "a normal piece cannot take own pieces");
    // Sprung: nur wo er auch Gegner schlagen darf
    Position j;
    put(v, j, 3, WHITE, 2, 2);
    put(v, j, 1, WHITE, 3, 4);
    put(v, j, 1, WHITE, 2, 3);
    t = all_targets(v, j, at(2, 2));
    check(has(t, at(3, 4)) && !has(t, at(2, 3)), "jumps take own pieces only where they capture");
    // gefesselt: der Fresser darf die Linie nicht verlassen, auch nicht, um
    // daneben eine eigene Figur zu schlagen
    Position pinned;
    put(v, pinned, 0, WHITE, 4, 0);
    put(v, pinned, 2, WHITE, 4, 2);
    put(v, pinned, 1, WHITE, 6, 2); // eigener Turm daneben
    put(v, pinned, 1, BLACK, 4, 6);
    t = all_targets(v, pinned, at(4, 2));
    check(has(t, at(4, 6)) && !has(t, at(6, 2)), "taking an own piece must not expose the king");
    // wer den eigenen Schutzschild schlaegt, steht danach selbst dort
    Position shield;
    put(v, shield, 0, WHITE, 4, 0);
    put(v, shield, 2, WHITE, 0, 4);
    put(v, shield, 1, WHITE, 4, 4); // deckt den Koenig
    put(v, shield, 1, BLACK, 4, 6);
    check(has(all_targets(v, shield, at(0, 4)), at(4, 4)), "taking the own shield is fine: the eater shields now");
    // ein Koenig mit dieser Eigenschaft befreit sich aus dem Grundreihenmatt
    PieceType hungry_king = king_type();
    hungry_king.captures_own = true;
    const Variant k = board8({hungry_king, rook_type()});
    Position mate;
    put(k, mate, 0, WHITE, 7, 0);
    for (int x : {5, 6, 7}) put(k, mate, 1, WHITE, x, 1);
    put(k, mate, 1, BLACK, 0, 0);
    put(k, mate, 0, BLACK, 0, 7);
    check(!has(all_targets(k, mate, at(7, 0)), at(6, 0)), "still on the checked rank");
    check(has(all_targets(k, mate, at(7, 0)), at(6, 1)) && status(k, mate) == Status::Ongoing,
          "the king escapes onto an own piece");
}

void test_transform_on_capture() {
    PieceType optional_one = rook_type();
    optional_one.on_capture = {Change::Optional, 3};
    PieceType forced_one = rook_type();
    forced_one.on_capture = {Change::Forced, 3};
    forced_one.captures_own = true;
    const Variant v = board8({king_type(), optional_one, forced_one, knight_type()});
    Position p;
    put(v, p, 0, WHITE, 7, 0);
    put(v, p, 0, BLACK, 7, 7);
    put(v, p, 1, WHITE, 0, 0);
    put(v, p, 3, BLACK, 0, 3);
    std::set<std::pair<int, int>> a = arrivals(v, p, at(0, 0));
    check(a.count({at(0, 3), -1}) && a.count({at(0, 3), 3}), "optional: capture with or without transforming");
    check(a.count({at(0, 1), -1}) && !a.count({at(0, 1), 3}), "no transformation without a capture");
    Position changed = apply_move(v, p, the_move(v, p, at(0, 0), at(0, 3), 3));
    const Cell& arrived = changed.cells[static_cast<std::size_t>(at(0, 3))];
    check(arrived.type == 3 && arrived.color == WHITE && arrived.moved, "arrives as the new piece");
    Position stays = apply_move(v, p, the_move(v, p, at(0, 0), at(0, 3), -1));
    check(stays.cells[static_cast<std::size_t>(at(0, 3))].type == 1, "or stays what it was");
    // die neue Figur zieht nach ihren eigenen Regeln
    changed.side = WHITE;
    check(has(all_targets(v, changed, at(0, 3)), at(1, 5)) && !has(all_targets(v, changed, at(0, 3)), at(0, 5)),
          "the new piece moves by its own rules");
    // Pflicht, auch beim Schlagen einer EIGENEN Figur
    Position own;
    put(v, own, 0, WHITE, 7, 0);
    put(v, own, 2, WHITE, 0, 0);
    put(v, own, 1, WHITE, 0, 2);
    a = arrivals(v, own, at(0, 0));
    check(a.count({at(0, 2), 3}) && !a.count({at(0, 2), -1}), "forced: taking an own piece transforms");
    check(a.count({at(0, 1), -1}), "quiet moves stay normal");
    Position ate = apply_move(v, own, the_move(v, own, at(0, 0), at(0, 2), 3));
    check(ate.cells[static_cast<std::size_t>(at(0, 2))].type == 3 && ate.halfmove == 0, "own capture and transform");

    // auch en passant ist ein Schlag
    PieceType pawn = slide({0}, 1, 0);
    pawn.slide_capture[1] = pawn.slide_capture[7] = 1;
    pawn.pawn = pawn.double_step = pawn.en_passant = true;
    pawn.on_capture = {Change::Forced, 2};
    const Variant e = board8({king_type(), pawn, knight_type()});
    Position q;
    put(e, q, 0, WHITE, 7, 0);
    put(e, q, 0, BLACK, 7, 7);
    put(e, q, 1, WHITE, 3, 4);
    put(e, q, 1, BLACK, 4, 6);
    q.side = BLACK;
    q = apply_move(e, q, the_move(e, q, at(4, 6), at(4, 4)));
    std::vector<Move> moves;
    legal_moves_from(e, q, at(3, 4), moves);
    int en_passant = 0;
    for (const Move& m : moves)
        if (m.kind == Kind::EnPassant) {
            ++en_passant;
            check(m.promo == 2, "en passant triggers the forced transformation");
        }
    check(en_passant == 1, "exactly one en passant move");
}

void test_transform_on_move() {
    PieceType forced_one = rook_type();
    forced_one.on_move = {Change::Forced, 3};
    PieceType optional_one = rook_type();
    optional_one.on_move = {Change::Optional, 3};
    PieceType both = rook_type();
    both.on_move = {Change::Optional, 3};
    both.on_capture = {Change::Optional, 4};
    PieceType capture_wins = rook_type();
    capture_wins.on_move = {Change::Forced, 3};
    capture_wins.on_capture = {Change::Forced, 4};
    const Variant v =
        board8({king_type(), forced_one, optional_one, knight_type(), slide({1, 3, 5, 7}, 7, 7), both, capture_wins});
    auto lone = [&](int type) {
        Position p;
        put(v, p, 0, WHITE, 7, 0);
        put(v, p, 0, BLACK, 7, 7);
        put(v, p, type, WHITE, 0, 0);
        put(v, p, 3, BLACK, 0, 3);
        return p;
    };
    for (const auto& a : arrivals(v, lone(1), at(0, 0))) check(a.second == 3, "forced: every move transforms");
    std::set<std::pair<int, int>> a = arrivals(v, lone(2), at(0, 0));
    check(a.count({at(0, 1), -1}) && a.count({at(0, 1), 3}) && a.count({at(0, 3), -1}) && a.count({at(0, 3), 3}),
          "optional: every move with or without");
    a = arrivals(v, lone(5), at(0, 0));
    check(a.count({at(0, 3), -1}) && a.count({at(0, 3), 3}) && a.count({at(0, 3), 4}), "capture offers all three");
    check(a.count({at(0, 1), -1}) && a.count({at(0, 1), 3}) && !a.count({at(0, 1), 4}), "quiet move offers two");
    a = arrivals(v, lone(6), at(0, 0));
    check(a.count({at(0, 3), 4}) && !a.count({at(0, 3), 3}) && !a.count({at(0, 3), -1}),
          "a forced transformation on capture goes first");
    check(a.count({at(0, 1), 3}) && !a.count({at(0, 1), -1}), "and the move rule applies to quiet moves");
    Position p = lone(1);
    p.halfmove = 7;
    check(apply_move(v, p, the_move(v, p, at(0, 0), at(0, 1), 3)).halfmove == 0,
          "a transformation cannot be undone: the quiet-move counter starts again");

    // Bauernumwandlung geht vor; ein verwandelter Doppelschritt erlaubt kein en passant
    PieceType pawn = slide({0}, 1, 0);
    pawn.pawn = pawn.double_step = pawn.en_passant = pawn.promotion = true;
    pawn.on_move = {Change::Forced, 2};
    PieceType walker = slide({0}, 1, 1);
    const Variant w = board8({king_type(), pawn, walker, rook_type()});
    Position last;
    put(w, last, 0, WHITE, 7, 0);
    put(w, last, 0, BLACK, 7, 7);
    put(w, last, 1, WHITE, 0, 6, true);
    std::set<int> results;
    for (const auto& r : arrivals(w, last, at(0, 6))) results.insert(r.second);
    check(results == std::set<int>({2, 3}), "on the last rank only the promotion targets count");
    Position start;
    put(w, start, 0, WHITE, 7, 0);
    put(w, start, 0, BLACK, 7, 7);
    put(w, start, 1, WHITE, 3, 1);
    Position jumped = apply_move(w, start, the_move(w, start, at(3, 1), at(3, 3), 2));
    check(jumped.ep_square == -1, "no en passant against a piece that stopped being a pawn");
}

void test_transform_rules_are_checked() {
    auto verdict = [](std::vector<PieceType> types) {
        Variant v;
        v.width = v.height = 8;
        v.types = std::move(types);
        v.finalize();
        return v.validate();
    };
    PieceType a = rook_type(), b = rook_type(), c = rook_type();
    a.on_capture = {Change::Optional, 1};
    b.on_move = {Change::Forced, 2};
    check(verdict({a, b, c}).empty(), "a chain of transformations is fine");
    c.on_capture = {Change::Optional, 0};
    check(verdict({a, b, c}) == "transformations must not lead back", "a circle of three is refused");
    PieceType x = rook_type(), y = rook_type();
    x.on_move = {Change::Optional, 1};
    y.on_move = {Change::Optional, 0};
    check(verdict({x, y}) == "transformations must not lead back", "there and back is refused");
    PieceType self = rook_type();
    self.on_capture = {Change::Forced, 0};
    check(verdict({self}) == "transformations must not lead back", "into itself is refused");
    PieceType king = king_type();
    king.on_move = {Change::Optional, 1};
    check(verdict({king, rook_type()}) == "kings cannot be transformed from or into", "no transforming kings");
    PieceType crown = rook_type();
    crown.on_capture = {Change::Optional, 1};
    check(verdict({crown, king_type()}) == "kings cannot be transformed from or into", "nobody becomes a king");
    PieceType lost = rook_type();
    lost.on_move = {Change::Optional, 5};
    check(verdict({lost}) == "bad transformation target", "target must exist");
    PieceType centre = rook_type();
    centre.blocks = {{0, 0}};
    check(verdict({centre}) == "bad block offset", "a piece cannot block its own square");
}

// Sperr- und Abwehrfelder wirken nur, solange sie leer sind. Sperrfeld: zu fuer
// beide Teams. Abwehrfeld: zu fuer Gegner, offen fuer das eigene Team.
void test_blocked_squares() {
    PieceType guard = slide({0, 1, 2, 3, 4, 5, 6, 7}, 1, 1);
    guard.blocks = ring();
    const Variant v = board8({king_type(), rook_type(), guard, knight_type()});
    for (const Color owner : {BLACK, WHITE}) { // fuer beide Teams gleich
        Position p;
        put(v, p, 0, WHITE, 7, 0);
        put(v, p, 0, BLACK, 7, 7);
        put(v, p, 1, WHITE, 0, 0);
        put(v, p, 2, owner, 1, 3); // b4
        const std::set<int> t = all_targets(v, p, at(0, 0));
        check(has(t, at(0, 1)) && !has(t, at(0, 2)) && !has(t, at(0, 5)), "no moving onto or through an empty blocked square");
        check(!is_attacked(v, p, at(0, 5), WHITE), "and nothing is attacked behind it");
        std::vector<int> attacked;
        attack_squares(v, p, at(0, 0), attacked);
        check(std::find(attacked.begin(), attacked.end(), at(0, 2)) == attacked.end(), "not shown as attacked");
        Position inside = p;
        put(v, inside, 1, BLACK, 0, 2);
        check(has(all_targets(v, inside, at(0, 0)), at(0, 2)) && is_attacked(v, inside, at(0, 2), WHITE),
              "a piece standing in the zone is not protected");
        Position jump;
        put(v, jump, 3, WHITE, 1, 0);
        put(v, jump, 2, owner, 1, 3);
        const std::set<int> j = all_targets(v, jump, at(1, 0));
        check(!has(j, at(0, 2)) && !has(j, at(2, 2)) && has(j, at(3, 1)), "no jumping onto an empty blocked square");
    }
    // ein Koenig in der Zone steht ganz normal im Schach
    Position king;
    put(v, king, 0, WHITE, 4, 0);
    put(v, king, 2, WHITE, 3, 1);
    put(v, king, 1, BLACK, 4, 1); // steht schon in der Zone, direkt vor dem Koenig
    put(v, king, 0, BLACK, 0, 7);
    check(in_check(v, king, WHITE), "a king in a zone is not protected");
}

void test_defence_squares() {
    PieceType defender = slide({0, 1, 2, 3, 4, 5, 6, 7}, 1, 1);
    defender.wards = ring();
    const Variant v = board8({king_type(), rook_type(), defender, knight_type()});
    Position p; // weisser Turm a1, schwarzer Verteidiger b4
    put(v, p, 0, WHITE, 7, 0);
    put(v, p, 0, BLACK, 7, 7);
    put(v, p, 1, WHITE, 0, 0);
    put(v, p, 2, BLACK, 1, 3);
    std::set<int> t = all_targets(v, p, at(0, 0));
    check(has(t, at(0, 1)) && !has(t, at(0, 2)) && !has(t, at(0, 5)), "enemies neither enter nor pass");
    check(!is_attacked(v, p, at(0, 4), WHITE), "attack test agrees");
    Position own = p;
    own.cells[static_cast<std::size_t>(at(1, 3))].color = WHITE;
    t = all_targets(v, own, at(0, 0));
    check(has(t, at(0, 2)) && has(t, at(0, 4)) && has(t, at(0, 7)), "the own team enters and passes");
    check(is_attacked(v, own, at(0, 4), WHITE), "and attacks there");
    Position inside = p;
    put(v, inside, 1, BLACK, 0, 2);
    check(has(all_targets(v, inside, at(0, 0)), at(0, 2)), "a piece standing in the defence can be taken");
    Position jump;
    put(v, jump, 3, WHITE, 1, 0);
    put(v, jump, 2, BLACK, 1, 3);
    check(!has(all_targets(v, jump, at(1, 0)), at(2, 2)), "no jumping onto an enemy's empty defence");
    jump.cells[static_cast<std::size_t>(at(1, 3))].color = WHITE;
    check(has(all_targets(v, jump, at(1, 0)), at(2, 2)), "but onto an own one");
    Position wall;
    put(v, wall, 0, WHITE, 0, 0);
    put(v, wall, 0, BLACK, 7, 7);
    put(v, wall, 1, BLACK, 0, 7);
    check(in_check(v, wall, WHITE), "rook gives check along the a-file");
    put(v, wall, 2, WHITE, 1, 3);
    check(!in_check(v, wall, WHITE), "an own empty defence stops the check");
}

void test_zone_special_moves() {
    PieceType spot; // genau das Feld davor
    spot.blocks = {{0, 1}};
    PieceType screen; // dasselbe als Abwehr
    screen.wards = {{0, 1}};
    PieceType pawn = slide({0}, 1, 0);
    pawn.slide_capture[1] = pawn.slide_capture[7] = 1;
    pawn.pawn = pawn.double_step = pawn.en_passant = true;
    PieceType rook = rook_type();
    rook.castle_partner = true;
    const Variant v = board8({king_type(), rook, spot, pawn, screen});
    Position p;
    put(v, p, 3, WHITE, 3, 1);
    put(v, p, 2, BLACK, 3, 3); // sperrt d3
    check(targets(v, p, at(3, 1), Kind::Double).empty(), "no double step through a blocked square");
    for (const Color owner : {WHITE, BLACK}) {
        Position q;
        put(v, q, 3, WHITE, 3, 1);
        put(v, q, 4, owner, 3, owner == WHITE ? 1 + 0 : 3);
        if (owner == BLACK)
            check(targets(v, q, at(3, 1), Kind::Double).empty(), "no double step through an enemy defence");
    }
    auto castles = [&](int type, Color owner, int x) {
        Position q;
        put(v, q, 0, WHITE, 4, 0);
        put(v, q, 1, WHITE, 7, 0);
        put(v, q, 0, BLACK, 0, 7);
        put(v, q, type, owner, x, 1); // Schwarz zeigt nach unten, Weiss steht dafuer darunter nicht
        return targets(v, q, at(4, 0), Kind::Castle).size();
    };
    check(castles(2, BLACK, 5) == 0, "not onto or through a blocked square");
    check(castles(4, BLACK, 6) == 0, "not into an enemy defence");
    check(castles(2, BLACK, 3) == 1, "a zone elsewhere does not matter");
}

void test_evolution() {
    PieceType seed = slide({0}, 1, 1);
    seed.evolve = {Change::Optional, 2};
    const Variant v = board8({king_type(), seed, rook_type()});
    check(v.validate().empty(), "evolution is accepted");
    Position p;
    put(v, p, 0, WHITE, 7, 0);
    put(v, p, 0, BLACK, 7, 7);
    put(v, p, 1, WHITE, 0, 0);
    const std::vector<Move> m = targets(v, p, at(0, 0), Kind::Evolve).size() ? legal_moves(v, p) : std::vector<Move>{};
    int found = 0;
    for (const Move& move : m)
        if (move.kind == Kind::Evolve) {
            ++found;
            const Position n = apply_move(v, p, move);
            check(n.cells[static_cast<std::size_t>(at(0, 0))].type == 2 && n.side == BLACK && n.halfmove == 0,
                  "it changes on its square and the turn passes");
        }
    check(found == 1, "exactly one way to evolve");
    PieceType back = rook_type();
    back.evolve = {Change::Optional, 1};
    check(board8({king_type(), seed, back}).validate() == "transformations must not lead back", "no way back");
}

// "beliebig": die neue Figur beim Zug waehlen
void test_free_choice_transform() {
    PieceType chooser = slide({0}, 1, 1);
    chooser.on_move = {Change::Optional, kAnyTarget};
    PieceType pawn = slide({0}, 1, 0);
    pawn.pawn = true;
    PieceType second_chooser = rook_type(), leading = rook_type();
    second_chooser.on_capture = {Change::Optional, kAnyTarget};
    leading.on_move = {Change::Optional, 2}; // fuehrt zur zweiten "beliebig"-Figur
    // 0 Koenig, 1 Waehler, 2 zweiter Waehler, 3 Turm, 4 Springer, 5 fuehrt zu 2, 6 Bauer
    const Variant v = board8({king_type(), chooser, second_chooser, rook_type(), knight_type(), leading, pawn});
    check(v.validate().empty(), "free choice is accepted");
    check(v.types[1].any_targets == std::vector<int>({3, 4}),
          "no king, no pawn, not itself, nothing leading back to a free choice");
    Position p;
    put(v, p, 0, WHITE, 7, 0);
    put(v, p, 0, BLACK, 7, 7);
    put(v, p, 1, WHITE, 0, 0);
    const std::set<std::pair<int, int>> a = arrivals(v, p, at(0, 0));
    check(a == std::set<std::pair<int, int>>({{at(0, 1), -1}, {at(0, 1), 3}, {at(0, 1), 4}}),
          "move as it is or as any of the choices");
    const Position changed = apply_move(v, p, the_move(v, p, at(0, 0), at(0, 1), 4));
    check(changed.cells[static_cast<std::size_t>(at(0, 1))].type == 4 && changed.halfmove == 0, "arrives as chosen");
    PieceType forced = slide({0}, 1, 1);
    forced.on_move = {Change::Forced, kAnyTarget};
    const Variant f = board8({king_type(), forced, rook_type()});
    Position q;
    put(f, q, 0, WHITE, 7, 0);
    put(f, q, 0, BLACK, 7, 7);
    put(f, q, 1, WHITE, 0, 0);
    check(arrivals(f, q, at(0, 0)) == std::set<std::pair<int, int>>({{at(0, 1), 2}}), "forced: must choose");
    PieceType lonely = rook_type();
    lonely.on_move = {Change::Optional, kAnyTarget};
    check(board8({king_type(), lonely}).validate() == "nothing to transform into", "there must be a choice");
}

} // namespace

int main(int argc, char** argv) {
    // "--quick" laesst die tiefsten Perft-Stufen weg (z.B. auf dem Pi).
    const bool quick = argc > 1 && std::strcmp(argv[1], "--quick") == 0;
    std::printf("perft (standard chess through the generalized generator):\n");
    test_perft(quick ? 3 : 5);
    test_limited_and_asymmetric_slides();
    test_jump_ignores_blockers_and_modes();
    test_blocked_slider_attack();
    test_castling_wide_board();
    test_generalized_pawn();
    test_multiple_kings_and_status();
    test_attack_squares_examples();
    test_queen_lines_in_start_position();
    test_attacks_match_is_attacked();
    test_capture_own_pieces();
    test_transform_on_capture();
    test_transform_on_move();
    test_transform_rules_are_checked();
    test_blocked_squares();
    test_zone_special_moves();
    test_evolution();
    test_defence_squares();
    test_free_choice_transform();
    std::printf(failures ? "%d FAILURES\n" : "ALL MOVEGEN TESTS PASSED\n", failures);
    return failures ? 1 : 0;
}
