// vmg_cli: Zuggenerator als Programm. Liest EINE Anfrage (Worte, durch
// Leerraum getrennt) von stdin und schreibt eine JSON-Antwort. Die Website
// startet es pro Anfrage; dadurch ist es ohne Serverneustart austauschbar.
//
//   standard                                  eingebautes Standardschach
//   fen <6 FEN-Felder>                        Stellung (nur nach "standard")
//   move <uci>                                einen Zug ausfuehren (nur Standard)
//   variant <w> <h> <castle_step> <ntypes>    eigene Variante, danach je Typ:
//     type <royal> <castle> <pawn> <double> <ep> <promo>
//          <8x slide_move> <8x slide_capture> <njumps> (<dx> <dy> <move> <capture>)*
//   start <n> (<type> <x> <y>)*               Aufstellung von Weiss (nach "variant")
//   extend <n> (<type> <captures_own> <capture_when> <capture_to>
//          <move_when> <move_to> <nblocks> (<dx> <dy>)*)*
//                                             erweiterte Regeln einzelner Typen
//                                             (when: 0 nie, 1 freiwillig, 2 Pflicht;
//                                             to -2: beliebig, beim Zug gewaehlt)
//   ward <n> (<type> <nwards> (<dx> <dy>)*)*  Abwehrfelder (wirken nur leer, nur gegen Gegner)
//   wardpass <n> <type>*                      veraltet, wird gelesen und ignoriert
//   evolve <n> (<type> <to>)*                 Verwandeln statt ziehen (to -2: beliebig)
//   history <n> (<from> <to> <promo> <kind>)* Partieverlauf, jeder Zug wird geprueft
//   perft <tiefe>                             nur Knoten zaehlen (Tests)
//   go                                        Antwort ausgeben (Ende der Anfrage)
//
// Es werden nur Zahlen und feste Woerter gelesen, nie Namen oder Freitext.

#include <cstdio>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

#include "movegen.h"
#include "standard.h"

using namespace vmg;

namespace {

constexpr int kMaxHistory = 2000;

[[noreturn]] void fail(const std::string& message) {
    std::printf("{\"ok\":false,\"error\":\"%s\"}\n", message.c_str());
    std::exit(0);
}

long read_int(long lo, long hi) {
    long value = 0;
    if (!(std::cin >> value) || value < lo || value > hi) fail("bad request");
    return value;
}

PieceType read_type() {
    std::string word;
    if (!(std::cin >> word) || word != "type") fail("bad request");
    PieceType t;
    t.royal = read_int(0, 1);
    t.castle_partner = read_int(0, 1);
    t.pawn = read_int(0, 1);
    t.double_step = read_int(0, 1);
    t.en_passant = read_int(0, 1);
    t.promotion = read_int(0, 1);
    for (int d = 0; d < kDirs; ++d) t.slide_move[static_cast<std::size_t>(d)] = static_cast<int>(read_int(0, kMaxSize - 1));
    for (int d = 0; d < kDirs; ++d)
        t.slide_capture[static_cast<std::size_t>(d)] = static_cast<int>(read_int(0, kMaxSize - 1));
    const long jumps = read_int(0, kLutWidth * kLutWidth);
    for (long i = 0; i < jumps; ++i) {
        Jump j;
        j.dx = static_cast<int>(read_int(-(kMaxSize - 1), kMaxSize - 1));
        j.dy = static_cast<int>(read_int(-(kMaxSize - 1), kMaxSize - 1));
        j.move = read_int(0, 1);
        j.capture = read_int(0, 1);
        t.jumps.push_back(j);
    }
    return t;
}

void read_extension(Variant& v) {
    PieceType& t = v.types[static_cast<std::size_t>(read_int(0, static_cast<long>(v.types.size()) - 1))];
    t.captures_own = read_int(0, 1);
    for (Transform* change : {&t.on_capture, &t.on_move}) {
        change->when = static_cast<Change>(read_int(0, 2));
        change->to = static_cast<int>(read_int(kAnyTarget, kMaxTypes - 1));
    }
    const long blocks = read_int(0, kLutWidth * kLutWidth);
    t.blocks.clear();
    for (long i = 0; i < blocks; ++i) {
        Offset o;
        o.dx = static_cast<int>(read_int(-(kMaxSize - 1), kMaxSize - 1));
        o.dy = static_cast<int>(read_int(-(kMaxSize - 1), kMaxSize - 1));
        t.blocks.push_back(o);
    }
}

void read_ward(Variant& v) {
    PieceType& t = v.types[static_cast<std::size_t>(read_int(0, static_cast<long>(v.types.size()) - 1))];
    const long wards = read_int(0, kLutWidth * kLutWidth);
    t.wards.clear();
    for (long i = 0; i < wards; ++i) {
        Offset o;
        o.dx = static_cast<int>(read_int(-(kMaxSize - 1), kMaxSize - 1));
        o.dy = static_cast<int>(read_int(-(kMaxSize - 1), kMaxSize - 1));
        t.wards.push_back(o);
    }
}

const char* status_name(Status s) {
    switch (s) {
        case Status::Checkmate: return "checkmate";
        case Status::Stalemate: return "stalemate";
        case Status::NoPieces: return "no_pieces";
        default: return "ongoing";
    }
}

void print_state(const Variant& v, const Position& p, bool standard, const std::string& applied) {
    std::ostringstream out;
    out << "{\"ok\":true,\"width\":" << v.width << ",\"height\":" << v.height << ",\"turn\":\""
        << (p.side == WHITE ? 'w' : 'b') << "\",\"check\":" << (in_check(v, p, p.side) ? "true" : "false")
        << ",\"check_w\":" << (in_check(v, p, WHITE) ? "true" : "false")
        << ",\"check_b\":" << (in_check(v, p, BLACK) ? "true" : "false") << ",\"status\":\""
        << status_name(status(v, p)) << "\"";

    out << ",\"cells\":[";
    for (int sq = 0; sq < v.width * v.height; ++sq) {
        const Cell& c = p.cells[static_cast<std::size_t>(sq)];
        if (sq) out << ',';
        if (c.empty()) out << "null";
        else out << '[' << int(c.type) << ',' << int(c.color) << ',' << int(c.moved) << ']';
    }
    out << "]";

    // Felder bedrohter Koenige (zum Markieren)
    out << ",\"royals_in_check\":[";
    bool first = true;
    for (int sq = 0; sq < v.width * v.height; ++sq) {
        const Cell& c = p.cells[static_cast<std::size_t>(sq)];
        if (!c.empty() && v.types[static_cast<std::size_t>(c.type)].royal &&
            is_attacked(v, p, sq, other(static_cast<Color>(c.color)))) {
            out << (first ? "" : ",") << sq;
            first = false;
        }
    }
    out << "]";

    const std::vector<Move> legal = legal_moves(v, p);
    out << ",\"legal\":[";
    for (std::size_t i = 0; i < legal.size(); ++i) {
        const Move& m = legal[i];
        if (i) out << ',';
        out << '[' << m.from << ',' << m.to << ',' << m.promo << ',' << int(m.kind) << ',' << m.partner_from << ','
            << m.partner_to << ']';
    }
    out << "]";

    // Sperr- und Abwehrfelder: je Figur die Felder, die sie gerade schuetzt
    // (nur Anzeige; Abwehrfelder wirken, solange sie leer sind).
    std::vector<int> zone;
    for (const bool wards : {false, true}) {
        out << (wards ? ",\"wards\":{" : ",\"zones\":{");
        first = true;
        for (int sq = 0; sq < v.width * v.height; ++sq) {
            zone.clear();
            if (wards) warded_by(v, p, sq, zone);
            else blocked_by(v, p, sq, zone);
            if (zone.empty()) continue;
            out << (first ? "" : ",") << '"' << sq << "\":[";
            for (std::size_t i = 0; i < zone.size(); ++i) out << (i ? "," : "") << zone[i];
            out << ']';
            first = false;
        }
        out << "}";
    }

    // Reichweite der Seite, die NICHT am Zug ist (nur Anzeige; Schach egal).
    Position flipped = p;
    flipped.side = other(p.side);
    flipped.ep_square = flipped.ep_victim = -1;
    out << ",\"reach\":[";
    first = true;
    std::vector<Move> reach;
    for (int sq = 0; sq < v.width * v.height; ++sq) {
        reach.clear();
        pseudo_moves(v, flipped, sq, reach);
        int previous = -1;
        for (const Move& m : reach) {
            if (m.to == previous) continue; // Umwandlungen nur einmal
            previous = m.to;
            out << (first ? "" : ",") << '[' << m.from << ',' << m.to << ']';
            first = false;
        }
    }
    out << "]";

    // Je Figur (beider Farben): "attacks" = wo sie jetzt wirklich schlagen
    // kann, "lines" = ihre Schlaglinien, die eigene Figuren nicht aufhalten.
    std::vector<int> attacked;
    for (const bool own_pieces_block : {true, false}) {
        out << (own_pieces_block ? ",\"attacks\":{" : ",\"lines\":{");
        first = true;
        for (int sq = 0; sq < v.width * v.height; ++sq) {
            attacked.clear();
            attack_squares(v, p, sq, attacked, own_pieces_block);
            if (attacked.empty()) continue;
            out << (first ? "" : ",") << '"' << sq << "\":[";
            for (std::size_t i = 0; i < attacked.size(); ++i) out << (i ? "," : "") << attacked[i];
            out << ']';
            first = false;
        }
        out << "}";
    }

    if (standard) {
        out << ",\"fen\":\"" << to_fen(p) << "\",\"legal_uci\":[";
        for (std::size_t i = 0; i < legal.size(); ++i) out << (i ? "," : "") << '"' << to_uci(legal[i]) << '"';
        out << "]";
    }
    if (!applied.empty()) out << ",\"move\":\"" << applied << "\"";
    out << "}";
    std::puts(out.str().c_str());
}

} // namespace

int main() {
    std::ios::sync_with_stdio(false);
    Variant custom;
    bool standard = false, have_variant = false, have_position = false;
    Position pos;
    std::string applied;
    int perft_depth = -1;

    auto variant = [&]() -> const Variant& { return standard ? standard_chess() : custom; };
    auto ensure_position = [&]() {
        if (!have_variant) fail("bad request");
        if (!have_position) {
            if (standard) pos = start_position(standard_chess());
            else {
                const std::string problem = custom.validate();
                if (!problem.empty()) fail(problem);
                pos = start_position(custom);
            }
            have_position = true;
        }
    };

    std::string command;
    while (std::cin >> command) {
        if (command == "standard") {
            standard = have_variant = true;
        } else if (command == "variant") {
            custom.width = static_cast<int>(read_int(kMinSize, kMaxSize));
            custom.height = static_cast<int>(read_int(kMinSize, kMaxSize));
            custom.castle_step = static_cast<int>(read_int(2, kMaxSize - 1));
            const long types = read_int(1, kMaxTypes);
            for (long i = 0; i < types; ++i) custom.types.push_back(read_type());
            custom.finalize();
            have_variant = true;
        } else if (command == "start") {
            const long n = read_int(0, kMaxSquares);
            for (long i = 0; i < n; ++i) {
                Placement s;
                s.type = static_cast<int>(read_int(0, kMaxTypes - 1));
                s.x = static_cast<int>(read_int(0, kMaxSize - 1));
                s.y = static_cast<int>(read_int(0, kMaxSize - 1));
                custom.white_start.push_back(s);
            }
        } else if (command == "extend") {
            // nur fuer eigene Spiele und bevor eine Stellung daraus wird
            if (standard || !have_variant || have_position) fail("bad request");
            const long n = read_int(0, kMaxTypes);
            for (long i = 0; i < n; ++i) read_extension(custom);
            custom.finalize();
        } else if (command == "ward") {
            if (standard || !have_variant || have_position) fail("bad request");
            const long n = read_int(0, kMaxTypes);
            for (long i = 0; i < n; ++i) read_ward(custom);
            custom.finalize();
        } else if (command == "evolve") {
            if (standard || !have_variant || have_position) fail("bad request");
            const long n = read_int(0, kMaxTypes);
            for (long i = 0; i < n; ++i) {
                PieceType& t = custom.types[static_cast<std::size_t>(read_int(0, static_cast<long>(custom.types.size()) - 1))];
                t.evolve.when = Change::Optional;
                t.evolve.to = static_cast<int>(read_int(kAnyTarget, static_cast<long>(custom.types.size()) - 1));
            }
            custom.finalize();
        } else if (command == "wardpass") {
            if (standard || !have_variant || have_position) fail("bad request");
            const long n = read_int(0, kMaxTypes);
            for (long i = 0; i < n; ++i)
                read_int(0, static_cast<long>(custom.types.size()) - 1); // veraltet, ohne Wirkung
            custom.finalize();
        } else if (command == "fen") {
            if (!standard) fail("fen needs standard");
            std::string fen, field;
            for (int i = 0; i < 6; ++i) {
                if (!(std::cin >> field)) fail("invalid fen");
                fen += field + " ";
            }
            std::string error;
            if (!parse_fen(fen, pos, error)) fail(error);
            have_position = true;
        } else if (command == "move") {
            if (!standard) fail("move needs standard");
            ensure_position();
            std::string uci;
            if (!(std::cin >> uci)) fail("bad request");
            bool found = false;
            for (const Move& m : legal_moves(standard_chess(), pos)) {
                if (to_uci(m) == uci) {
                    pos = apply_move(standard_chess(), pos, m);
                    applied = uci;
                    found = true;
                    break;
                }
            }
            if (!found) fail("illegal move");
        } else if (command == "history") {
            ensure_position();
            const long n = read_int(0, kMaxHistory);
            std::vector<Move> candidates;
            for (long i = 0; i < n; ++i) {
                Move wanted;
                wanted.from = static_cast<int>(read_int(0, kMaxSquares - 1));
                wanted.to = static_cast<int>(read_int(0, kMaxSquares - 1));
                wanted.promo = static_cast<int>(read_int(-1, kMaxTypes - 1));
                wanted.kind = static_cast<Kind>(read_int(0, 4));
                if (wanted.from >= variant().width * variant().height) fail("illegal move");
                // Nur die Zuege dieser einen Figur erzeugen - auch lange
                // Partien auf grossen Brettern bleiben so schnell.
                candidates.clear();
                legal_moves_from(variant(), pos, wanted.from, candidates);
                bool found = false;
                for (const Move& m : candidates) {
                    if (m.same_as(wanted)) {
                        pos = apply_move(variant(), pos, m);
                        found = true;
                        break;
                    }
                }
                if (!found) fail("illegal move");
            }
        } else if (command == "perft") {
            perft_depth = static_cast<int>(read_int(0, 7));
        } else if (command == "go") {
            break;
        } else {
            fail("bad request");
        }
    }

    ensure_position();
    if (perft_depth >= 0) {
        std::printf("{\"ok\":true,\"nodes\":%llu}\n",
                    static_cast<unsigned long long>(perft(variant(), pos, perft_depth)));
        return 0;
    }
    print_state(variant(), pos, standard, applied);
    return 0;
}
