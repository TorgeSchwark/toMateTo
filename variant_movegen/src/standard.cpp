#include "standard.h"

#include <cctype>
#include <cstdlib>
#include <sstream>

#include "movegen.h"

namespace vmg {

namespace {

constexpr const char* kLetters = "KQRBNP"; // Reihenfolge wie StandardType

PieceType slider(std::initializer_list<int> dirs, int range) {
    PieceType t;
    for (int d : dirs) t.slide_move[static_cast<std::size_t>(d)] = t.slide_capture[static_cast<std::size_t>(d)] = range;
    return t;
}

Variant build_standard() {
    Variant v;
    v.width = v.height = 8;
    v.castle_step = 2;

    PieceType king = slider({0, 1, 2, 3, 4, 5, 6, 7}, 1);
    king.royal = true;
    PieceType queen = slider({0, 1, 2, 3, 4, 5, 6, 7}, 7);
    PieceType rook = slider({0, 2, 4, 6}, 7);
    rook.castle_partner = true;
    PieceType bishop = slider({1, 3, 5, 7}, 7);
    PieceType knight;
    for (auto [dx, dy] : {std::pair{1, 2}, {2, 1}, {2, -1}, {1, -2}, {-1, -2}, {-2, -1}, {-2, 1}, {-1, 2}})
        knight.jumps.push_back(Jump{dx, dy, true, true});
    PieceType pawn;
    pawn.pawn = pawn.double_step = pawn.en_passant = pawn.promotion = true;
    pawn.slide_move[0] = 1;                       // N: nur ziehen
    pawn.slide_capture[1] = pawn.slide_capture[7] = 1; // NO/NW: nur schlagen

    v.types = {king, queen, rook, bishop, knight, pawn};
    const int back[8] = {ST_ROOK, ST_KNIGHT, ST_BISHOP, ST_QUEEN, ST_KING, ST_BISHOP, ST_KNIGHT, ST_ROOK};
    for (int x = 0; x < 8; ++x) {
        v.white_start.push_back({back[x], x, 0});
        v.white_start.push_back({ST_PAWN, x, 1});
    }
    v.finalize();
    return v;
}

} // namespace

const Variant& standard_chess() {
    static const Variant v = build_standard();
    return v;
}

bool parse_fen(const std::string& fen, Position& out, std::string& error) {
    std::istringstream in(fen);
    std::string placement, side, castling = "-", ep = "-";
    int halfmove = 0, fullmove = 1;
    if (!(in >> placement >> side)) {
        error = "invalid fen";
        return false;
    }
    in >> castling >> ep >> halfmove >> fullmove;

    Position p;
    int x = 0, y = 7;
    int kings[2] = {0, 0};
    int count = 0;
    for (char c : placement) {
        if (c == '/') {
            if (x != 8 || y == 0) { error = "invalid fen"; return false; }
            x = 0;
            --y;
        } else if (c >= '1' && c <= '8') {
            x += c - '0';
            if (x > 8) { error = "invalid fen"; return false; }
        } else {
            const char upper = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
            int type = -1;
            for (int i = 0; i < 6; ++i)
                if (kLetters[i] == upper) type = i;
            if (type < 0 || x >= 8) { error = "invalid fen"; return false; }
            const Color color = std::isupper(static_cast<unsigned char>(c)) ? WHITE : BLACK;
            if (type == ST_KING) ++kings[color];
            if (type == ST_PAWN && (y == 0 || y == 7)) { error = "pawn on back rank"; return false; }
            // "moved": Bauern ausserhalb der Grundreihe gelten als gezogen;
            // Koenig/Turm zunaechst als gezogen, Rochaderechte heben das auf.
            const bool pawn_home = type == ST_PAWN && y == (color == WHITE ? 1 : 6);
            p.cells[static_cast<std::size_t>(y * 8 + x)] =
                Cell{static_cast<int8_t>(type), color, static_cast<uint8_t>(pawn_home ? 0 : 1)};
            ++x;
            if (++count > 32) { error = "too many pieces"; return false; }
        }
    }
    if (x != 8 || y != 0 || kings[WHITE] != 1 || kings[BLACK] != 1) { error = "invalid fen"; return false; }
    if (side != "w" && side != "b") { error = "invalid fen"; return false; }
    p.side = side == "w" ? WHITE : BLACK;

    if (castling != "-") {
        for (char c : castling) {
            const bool white = std::isupper(static_cast<unsigned char>(c));
            const char kind = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
            if (kind != 'K' && kind != 'Q') { error = "invalid castling"; return false; }
            const int rank = white ? 0 : 7;
            const Color color = white ? WHITE : BLACK;
            Cell& king = p.cells[static_cast<std::size_t>(rank * 8 + 4)];
            Cell& rook = p.cells[static_cast<std::size_t>(rank * 8 + (kind == 'K' ? 7 : 0))];
            if (!king.empty() && king.type == ST_KING && king.color == color && !rook.empty() &&
                rook.type == ST_ROOK && rook.color == color) {
                king.moved = 0;
                rook.moved = 0;
            }
        }
    }

    if (ep != "-") {
        if (ep.size() != 2 || ep[0] < 'a' || ep[0] > 'h' || (ep[1] != '3' && ep[1] != '6')) {
            error = "invalid en passant square";
            return false;
        }
        const int file = ep[0] - 'a', rank = ep[1] - '1';
        const int victim_rank = rank == 2 ? 3 : 4;
        const Cell& victim = p.cells[static_cast<std::size_t>(victim_rank * 8 + file)];
        const Color victim_color = rank == 2 ? WHITE : BLACK;
        if (!victim.empty() && victim.type == ST_PAWN && victim.color == victim_color && victim_color != p.side &&
            p.cells[static_cast<std::size_t>(rank * 8 + file)].empty()) {
            p.ep_square = rank * 8 + file;
            p.ep_victim = victim_rank * 8 + file;
        }
    }
    p.halfmove = halfmove < 0 ? 0 : halfmove;
    p.fullmove = fullmove < 1 ? 1 : fullmove;

    // Die Seite, die NICHT am Zug ist, darf nicht im Schach stehen - sonst
    // koennte der Koenig geschlagen werden (und die Engine abstuerzen).
    if (in_check(standard_chess(), p, other(p.side))) {
        error = "side not to move is in check";
        return false;
    }
    out = p;
    return true;
}

std::string to_fen(const Position& p) {
    std::ostringstream out;
    for (int y = 7; y >= 0; --y) {
        int empty = 0;
        for (int x = 0; x < 8; ++x) {
            const Cell& c = p.cells[static_cast<std::size_t>(y * 8 + x)];
            if (c.empty()) {
                ++empty;
                continue;
            }
            if (empty) { out << empty; empty = 0; }
            char letter = kLetters[c.type];
            if (c.color == BLACK) letter = static_cast<char>(std::tolower(static_cast<unsigned char>(letter)));
            out << letter;
        }
        if (empty) out << empty;
        if (y) out << '/';
    }
    out << (p.side == WHITE ? " w " : " b ");

    std::string rights;
    auto unmoved = [&](int sq, int type, Color color) {
        const Cell& c = p.cells[static_cast<std::size_t>(sq)];
        return !c.empty() && c.type == type && c.color == color && !c.moved;
    };
    if (unmoved(4, ST_KING, WHITE)) {
        if (unmoved(7, ST_ROOK, WHITE)) rights += 'K';
        if (unmoved(0, ST_ROOK, WHITE)) rights += 'Q';
    }
    if (unmoved(60, ST_KING, BLACK)) {
        if (unmoved(63, ST_ROOK, BLACK)) rights += 'k';
        if (unmoved(56, ST_ROOK, BLACK)) rights += 'q';
    }
    out << (rights.empty() ? "-" : rights) << ' ';

    // Das en-passant-Feld nur nennen, wenn das Schlagen wirklich moeglich ist -
    // sonst wuerden gleiche Stellungen (Stellungswiederholung) verschieden
    // aussehen.
    bool ep_possible = false;
    if (p.ep_square >= 0) {
        for (const Move& m : legal_moves(standard_chess(), p))
            if (m.kind == Kind::EnPassant) ep_possible = true;
    }
    if (ep_possible)
        out << static_cast<char>('a' + p.ep_square % 8) << static_cast<char>('1' + p.ep_square / 8);
    else
        out << '-';
    out << ' ' << p.halfmove << ' ' << p.fullmove;
    return out.str();
}

std::string to_uci(const Move& m) {
    std::string s;
    for (int sq : {m.from, m.to}) {
        s += static_cast<char>('a' + sq % 8);
        s += static_cast<char>('1' + sq / 8);
    }
    if (m.promo >= 0) s += static_cast<char>(std::tolower(static_cast<unsigned char>(kLetters[m.promo])));
    return s;
}

} // namespace vmg
