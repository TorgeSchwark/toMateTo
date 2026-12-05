#include "games.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <sstream>

#include "standard.h"

namespace gnn {

namespace {

int uniform(std::mt19937_64& rng, int lo, int hi) { return std::uniform_int_distribution<int>(lo, hi)(rng); }
bool chance(std::mt19937_64& rng, double p) { return std::uniform_real_distribution<double>(0, 1)(rng) < p; }
template <class T>
T pick(std::mt19937_64& rng, std::initializer_list<T> values) {
    return *(values.begin() + uniform(rng, 0, static_cast<int>(values.size()) - 1));
}

// Gleiten in zufaelligen Richtungen, links/rechts gespiegelt.
void add_slides(std::mt19937_64& rng, vmg::PieceType& t, bool move, bool capture, int max_range) {
    static const int mirrored[5][2] = {{0, 0}, {1, 7}, {2, 6}, {3, 5}, {4, 4}};
    bool any = false;
    const bool one_range = chance(rng, 0.75);
    const int shared = chance(rng, 0.55) ? max_range : uniform(rng, 1, std::min(3, max_range));
    // Haeufige, "saubere" Muster bevorzugen
    std::array<bool, 5> use{};
    const int pattern = uniform(rng, 0, 5);
    if (pattern == 0) use = {true, false, true, false, true};        // gerade
    else if (pattern == 1) use = {false, true, false, true, false};  // diagonal
    else if (pattern == 2) use = {true, true, true, true, true};     // alle
    else
        for (bool& u : use) u = chance(rng, 0.4);
    while (!any)
        for (int g = 0; g < 5; ++g) {
            if (!use[static_cast<std::size_t>(g)] && !(pattern > 2 && chance(rng, 0.05))) continue;
            any = true;
            const int range = one_range ? shared : (chance(rng, 0.4) ? max_range : uniform(rng, 1, std::min(3, max_range)));
            for (int d : mirrored[g]) {
                if (move) t.slide_move[static_cast<std::size_t>(d)] = range;
                if (capture) t.slide_capture[static_cast<std::size_t>(d)] = range;
            }
        }
}

void add_jumps(std::mt19937_64& rng, vmg::PieceType& t, bool move, bool capture, int orbits) {
    static const int shapes[9][2] = {{0, 1}, {1, 1}, {0, 2}, {1, 2}, {2, 2}, {0, 3}, {1, 3}, {2, 3}, {3, 3}};
    static const int far_shapes[5][2] = {{0, 4}, {0, 5}, {1, 4}, {2, 4}, {3, 4}}; // z.B. selbst erfundene Drachen
    for (int o = 0; o < orbits; ++o) {
        const bool far = chance(rng, 0.1);
        const auto& s = far ? far_shapes[uniform(rng, 0, 4)] : shapes[chance(rng, 0.35) ? 3 : uniform(rng, 0, 8)];
        const bool forward_only = chance(rng, 0.15);
        for (int sx : {1, -1})
            for (int sy : {1, -1})
                for (int swap = 0; swap < 2; ++swap) {
                    const int dx = (swap ? s[1] : s[0]) * sx, dy = (swap ? s[0] : s[1]) * sy;
                    if (forward_only && dy < 0) continue;
                    auto it = std::find_if(t.jumps.begin(), t.jumps.end(),
                                           [&](const vmg::Jump& j) { return j.dx == dx && j.dy == dy; });
                    if (it == t.jumps.end()) t.jumps.push_back(vmg::Jump{dx, dy, move, capture});
                    else {
                        it->move |= move;
                        it->capture |= capture;
                    }
                }
    }
}

vmg::PieceType random_piece(std::mt19937_64& rng, int max_range) {
    vmg::PieceType t;
    const int kind = uniform(rng, 0, 99);
    if (kind < 40) {
        add_slides(rng, t, true, true, max_range);
    } else if (kind < 65) {
        add_jumps(rng, t, true, true, chance(rng, 0.7) ? 1 : 2);
    } else if (kind < 88) {
        add_slides(rng, t, true, true, chance(rng, 0.6) ? 1 : 2);
        add_jumps(rng, t, true, true, 1);
    } else {
        // zieht anders, als sie schlaegt
        if (chance(rng, 0.5)) add_slides(rng, t, true, false, max_range);
        else add_jumps(rng, t, true, false, 1);
        if (chance(rng, 0.5)) add_slides(rng, t, false, true, uniform(rng, 1, max_range));
        else add_jumps(rng, t, false, true, 1);
    }
    return t;
}

vmg::PieceType random_pawn(std::mt19937_64& rng) {
    vmg::PieceType t;
    t.pawn = true;
    const int kind = uniform(rng, 0, 99);
    auto slide = [&](int dir, bool move, bool capture) {
        if (move) t.slide_move[static_cast<std::size_t>(dir)] = 1;
        if (capture) t.slide_capture[static_cast<std::size_t>(dir)] = 1;
    };
    if (kind < 60) { // wie im Schach
        slide(0, true, false);
        slide(1, false, true);
        slide(7, false, true);
    } else if (kind < 75) { // Berolina
        slide(1, true, false);
        slide(7, true, false);
        slide(0, false, true);
    } else if (kind < 87) { // zieht und schlaegt vorwaerts
        slide(0, true, true);
        if (chance(rng, 0.5)) { slide(2, true, false); slide(6, true, false); }
    } else { // "Soldat": vorwaerts und seitwaerts
        slide(0, true, true);
        slide(2, true, true);
        slide(6, true, true);
    }
    t.double_step = chance(rng, 0.65);
    t.en_passant = t.double_step && chance(rng, 0.6);
    t.promotion = chance(rng, 0.9);
    return t;
}

bool playable(const vmg::Variant& v) {
    if (!v.validate().empty()) return false;
    const vmg::Position p = vmg::start_position(v);
    if (vmg::in_check(v, p, vmg::WHITE) || vmg::in_check(v, p, vmg::BLACK)) return false;
    return vmg::legal_moves(v, p).size() >= 3;
}

// Standardschach mit zufaellig entfernten Figuren, damit das Netz auch
// gewoehnliches Schach und seine Endspiele gut kennt.
vmg::Variant thinned_standard(std::mt19937_64& rng) {
    vmg::Variant v = vmg::standard_chess();
    const double remove = chance(rng, 0.35) ? 0.0 : std::uniform_real_distribution<double>(0.0, 0.7)(rng);
    std::vector<vmg::Placement> kept;
    for (const vmg::Placement& s : v.white_start)
        if (v.types[static_cast<std::size_t>(s.type)].royal || !chance(rng, remove)) kept.push_back(s);
    v.white_start = kept;
    v.finalize();
    return v;
}

} // namespace

vmg::Variant random_variant(uint64_t seed) {
    std::mt19937_64 rng(seed * 0x9E3779B97F4A7C15ULL + 0x1234567);
    for (int attempt = 0; attempt < 200; ++attempt) {
        if (chance(rng, 0.12)) {
            vmg::Variant v = thinned_standard(rng);
            if (playable(v)) return v;
            continue;
        }
        vmg::Variant v;
        if (chance(rng, 0.14)) { // grosse Bretter bis 14, wie sie der Editor erlaubt
            v.width = pick(rng, {10, 11, 12, 12, 13, 14});
            v.height = pick(rng, {10, 11, 12, 12, 13, 14});
        } else {
            v.width = pick(rng, {5, 6, 7, 8, 8, 8, 8, 9, 10});
            v.height = pick(rng, {6, 7, 8, 8, 8, 8, 9, 10});
        }
        v.castle_step = 2;
        const int max_range = std::max(v.width, v.height) - 1;

        vmg::PieceType king;
        king.royal = true;
        for (int d = 0; d < vmg::kDirs; ++d)
            king.slide_move[static_cast<std::size_t>(d)] = king.slide_capture[static_cast<std::size_t>(d)] = 1;
        if (chance(rng, 0.08)) add_jumps(rng, king, true, true, 1);
        v.types.push_back(king);

        const int others = uniform(rng, 2, 6);
        for (int i = 0; i < others; ++i) {
            vmg::PieceType t = random_piece(rng, max_range);
            if (t.slide_move[2] > 1 && chance(rng, 0.45)) t.castle_partner = true;
            else if (chance(rng, 0.05)) t.castle_partner = true;
            v.types.push_back(t);
        }
        const bool pawns = chance(rng, 0.82);
        if (pawns) v.types.push_back(random_pawn(rng));
        const int pawn_type = static_cast<int>(v.types.size()) - 1;

        // Grundreihe: ein Koenig, sonst zufaellige Figuren
        const int king_file = std::clamp(v.width / 2 + uniform(rng, -2, 2), 0, v.width - 1);
        const double density = std::uniform_real_distribution<double>(0.6, 1.0)(rng);
        int officers = 0;
        for (int x = 0; x < v.width; ++x) {
            if (x == king_file) v.white_start.push_back({0, x, 0});
            else if (chance(rng, density)) {
                v.white_start.push_back({uniform(rng, 1, others), x, 0});
                ++officers;
            }
        }
        const double pawn_density = std::uniform_real_distribution<double>(0.55, 1.0)(rng);
        for (int x = 0; x < v.width; ++x) {
            if (pawns && chance(rng, pawn_density)) v.white_start.push_back({pawn_type, x, 1});
            else if (!pawns && v.height >= 8 && chance(rng, 0.25)) v.white_start.push_back({uniform(rng, 1, others), x, 1});
        }
        if (officers < 2) continue;
        v.finalize();
        if (playable(v)) return v;
    }
    return vmg::standard_chess();
}

// Dieselbe Variante mit erweiterten Regeln: Sperrfelder, Verwandlungen und
// Figuren, die eigene schlagen duerfen.
bool extend_variant(vmg::Variant& v, std::mt19937_64& rng) {
    auto uniform = [&](int lo, int hi) { return std::uniform_int_distribution<int>(lo, hi)(rng); };
    std::vector<int> free;
    for (std::size_t i = 0; i < v.types.size(); ++i)
        if (!v.types[i].royal && !v.types[i].pawn) free.push_back(static_cast<int>(i));
    if (free.empty()) return false;
    auto any = [&] { return free[static_cast<std::size_t>(uniform(0, static_cast<int>(free.size()) - 1))]; };
    v.types[static_cast<std::size_t>(any())].captures_own = true;
    vmg::PieceType& guard = v.types[static_cast<std::size_t>(any())];
    const int n = uniform(1, 4);
    for (int i = 0; i < n; ++i) {
        vmg::Offset o{uniform(-2, 2), uniform(-2, 2)};
        if (o.dx || o.dy) guard.blocks.push_back(o);
    }
    vmg::PieceType& defender = v.types[static_cast<std::size_t>(any())];
    const int wards = uniform(1, 6);
    for (int i = 0; i < wards; ++i) {
        vmg::Offset o{uniform(-2, 2), uniform(-2, 2)};
        if (o.dx || o.dy) defender.wards.push_back(o);
    }
    if (free.size() >= 3 && uniform(0, 2) == 0) {
        vmg::PieceType& chooser = v.types[static_cast<std::size_t>(free[1])];
        chooser.on_move = {vmg::Change::Optional, vmg::kAnyTarget};
    }
    if (free.size() >= 2) {
        const int a = free.front(), b = free.back();
        v.types[static_cast<std::size_t>(a)].on_capture = {uniform(0, 1) ? vmg::Change::Forced : vmg::Change::Optional, b};
        if (uniform(0, 1)) v.types[static_cast<std::size_t>(a)].on_move = {vmg::Change::Optional, b};
    }
    v.finalize();
    return v.validate().empty();
}

std::string variant_to_text(const vmg::Variant& v) {
    std::ostringstream out;
    out << "variant " << v.width << ' ' << v.height << ' ' << v.castle_step << ' ' << v.types.size();
    for (const vmg::PieceType& t : v.types) {
        out << " type " << t.royal << ' ' << t.castle_partner << ' ' << t.pawn << ' ' << t.double_step << ' '
            << t.en_passant << ' ' << t.promotion;
        for (int r : t.slide_move) out << ' ' << r;
        for (int r : t.slide_capture) out << ' ' << r;
        out << ' ' << t.jumps.size();
        for (const vmg::Jump& j : t.jumps) out << ' ' << j.dx << ' ' << j.dy << ' ' << j.move << ' ' << j.capture;
    }
    out << " start " << v.white_start.size();
    for (const vmg::Placement& s : v.white_start) out << ' ' << s.type << ' ' << s.x << ' ' << s.y;
    // Erweiterte Regeln, nur wenn benutzt (Format wie bei vmg_cli; Abwehr-
    // felder als eigener Abschnitt, damit aeltere Texte gleich bleiben)
    auto extended = [](const vmg::PieceType& t) {
        return t.captures_own || t.on_capture.when != vmg::Change::Never || t.on_move.when != vmg::Change::Never ||
               !t.blocks.empty();
    };
    const auto count = std::count_if(v.types.begin(), v.types.end(), extended);
    if (count > 0) {
        out << " extend " << count;
        for (std::size_t i = 0; i < v.types.size(); ++i) {
            const vmg::PieceType& t = v.types[i];
            if (!extended(t)) continue;
            out << ' ' << i << ' ' << t.captures_own;
            for (const vmg::Transform* change : {&t.on_capture, &t.on_move})
                out << ' ' << static_cast<int>(change->when) << ' ' << change->to;
            out << ' ' << t.blocks.size();
            for (const vmg::Offset& o : t.blocks) out << ' ' << o.dx << ' ' << o.dy;
        }
    }
    const auto warding = std::count_if(v.types.begin(), v.types.end(),
                                       [](const vmg::PieceType& t) { return !t.wards.empty(); });
    if (warding > 0) {
        out << " ward " << warding;
        for (std::size_t i = 0; i < v.types.size(); ++i) {
            if (v.types[i].wards.empty()) continue;
            out << ' ' << i << ' ' << v.types[i].wards.size();
            for (const vmg::Offset& o : v.types[i].wards) out << ' ' << o.dx << ' ' << o.dy;
        }
    }
    auto evolving = [](const vmg::PieceType& t) { return t.evolve.when != vmg::Change::Never; };
    const auto evolutions = std::count_if(v.types.begin(), v.types.end(), evolving);
    if (evolutions > 0) {
        out << " evolve " << evolutions;
        for (std::size_t i = 0; i < v.types.size(); ++i)
            if (evolving(v.types[i])) out << ' ' << i << ' ' << v.types[i].evolve.to;
    }
    return out.str();
}

bool variant_from_text(const std::string& text, vmg::Variant& out, std::string& error) {
    std::istringstream in(text);
    std::string word;
    error = "invalid variant text";
    if (!(in >> word)) return false;
    if (word == "standard") {
        out = vmg::standard_chess();
        error.clear();
        return true;
    }
    auto number = [&](int lo, int hi, int& value) { return static_cast<bool>(in >> value) && value >= lo && value <= hi; };
    vmg::Variant v;
    int types = 0;
    if (word != "variant" || !number(vmg::kMinSize, vmg::kMaxSize, v.width) ||
        !number(vmg::kMinSize, vmg::kMaxSize, v.height) || !number(2, vmg::kMaxSize - 1, v.castle_step) ||
        !number(1, vmg::kMaxTypes, types))
        return false;
    for (int i = 0; i < types; ++i) {
        vmg::PieceType t;
        int flags[6];
        if (!(in >> word) || word != "type") return false;
        for (int& f : flags)
            if (!number(0, 1, f)) return false;
        t.royal = flags[0];
        t.castle_partner = flags[1];
        t.pawn = flags[2];
        t.double_step = flags[3];
        t.en_passant = flags[4];
        t.promotion = flags[5];
        for (int& r : t.slide_move)
            if (!number(0, vmg::kMaxSize - 1, r)) return false;
        for (int& r : t.slide_capture)
            if (!number(0, vmg::kMaxSize - 1, r)) return false;
        int jumps = 0;
        if (!number(0, vmg::kLutWidth * vmg::kLutWidth, jumps)) return false;
        for (int j = 0; j < jumps; ++j) {
            vmg::Jump jump;
            int m = 0, c = 0;
            if (!number(1 - vmg::kMaxSize, vmg::kMaxSize - 1, jump.dx) || !number(1 - vmg::kMaxSize, vmg::kMaxSize - 1, jump.dy) || !number(0, 1, m) || !number(0, 1, c))
                return false;
            jump.move = m;
            jump.capture = c;
            t.jumps.push_back(jump);
        }
        v.types.push_back(t);
    }
    int count = 0;
    if (!(in >> word) || word != "start" || !number(0, vmg::kMaxSquares, count)) return false;
    for (int i = 0; i < count; ++i) {
        vmg::Placement s;
        if (!number(0, types - 1, s.type) || !number(0, v.width - 1, s.x) || !number(0, v.height - 1, s.y)) return false;
        v.white_start.push_back(s);
    }
    // Nie stillschweigend ueberlesen: wer die erweiterten Regeln nicht
    // versteht, wuerde verbotene Zuege spielen.
    bool more = static_cast<bool>(in >> word);
    if (more && word == "extend") {
        int extended = 0;
        if (!number(0, types, extended)) return false;
        for (int i = 0; i < extended; ++i) {
            int index = 0, own = 0, blocks = 0;
            if (!number(0, types - 1, index) || !number(0, 1, own)) return false;
            vmg::PieceType& t = v.types[static_cast<std::size_t>(index)];
            t.captures_own = own;
            for (vmg::Transform* change : {&t.on_capture, &t.on_move}) {
                int when = 0;
                if (!number(0, 2, when) || !number(vmg::kAnyTarget, types - 1, change->to)) return false;
                change->when = static_cast<vmg::Change>(when);
            }
            if (!number(0, vmg::kLutWidth * vmg::kLutWidth, blocks)) return false;
            for (int b = 0; b < blocks; ++b) {
                vmg::Offset o;
                if (!number(1 - vmg::kMaxSize, vmg::kMaxSize - 1, o.dx) || !number(1 - vmg::kMaxSize, vmg::kMaxSize - 1, o.dy)) return false;
                t.blocks.push_back(o);
            }
        }
        more = static_cast<bool>(in >> word);
    }
    if (more && word == "ward") {
        int warding = 0;
        if (!number(0, types, warding)) return false;
        for (int i = 0; i < warding; ++i) {
            int index = 0, wards = 0;
            if (!number(0, types - 1, index) || !number(0, vmg::kLutWidth * vmg::kLutWidth, wards)) return false;
            for (int b = 0; b < wards; ++b) {
                vmg::Offset o;
                if (!number(1 - vmg::kMaxSize, vmg::kMaxSize - 1, o.dx) || !number(1 - vmg::kMaxSize, vmg::kMaxSize - 1, o.dy)) return false;
                v.types[static_cast<std::size_t>(index)].wards.push_back(o);
            }
        }
        more = static_cast<bool>(in >> word);
    }
    if (more && word == "wardpass") {
        int passes = 0;
        if (!number(0, types, passes)) return false;
        for (int i = 0; i < passes; ++i) {
            int index = 0;
            if (!number(0, types - 1, index)) return false;
            // veraltet: eigene Figuren kommen heute immer durch die eigene Abwehr
        }
        more = static_cast<bool>(in >> word);
    }
    if (more && word == "evolve") {
        int evolutions = 0;
        if (!number(0, types, evolutions)) return false;
        for (int i = 0; i < evolutions; ++i) {
            int index = 0;
            if (!number(0, types - 1, index)) return false;
            vmg::PieceType& t = v.types[static_cast<std::size_t>(index)];
            t.evolve.when = vmg::Change::Optional;
            if (!number(vmg::kAnyTarget, types - 1, t.evolve.to)) return false;
        }
        more = static_cast<bool>(in >> word);
    }
    if (more) return false;
    v.finalize();
    error = v.validate();
    if (!error.empty()) return false;
    out = v;
    return true;
}

bool random_opening(const VariantTables& t, int plies, std::mt19937_64& rng, vmg::Position& p,
                    std::vector<uint64_t>& history) {
    p = vmg::start_position(t.v);
    history.clear();
    for (int i = 0; i < plies; ++i) {
        const std::vector<vmg::Move> moves = vmg::legal_moves(t.v, p);
        if (moves.empty()) return false;
        history.push_back(position_hash(t, p));
        p = vmg::apply_move(t.v, p, moves[static_cast<std::size_t>(uniform(rng, 0, static_cast<int>(moves.size()) - 1))]);
    }
    return vmg::status(t.v, p) == vmg::Status::Ongoing;
}

double play_game(const VariantTables& t, vmg::Position p, std::vector<uint64_t> history, const GameSetup& setup,
                 std::mt19937_64& rng, std::vector<RecordedPosition>* record) {
    auto white_result = [](vmg::Color winner) { return winner == vmg::WHITE ? 1.0 : 0.0; };
    setup.white->clear();
    if (setup.black != setup.white) setup.black->clear();
    int decided_for_white = 0; // aufeinanderfolgende eindeutige Bewertungen (+/-)
    for (int ply = 0; ply < setup.max_plies; ++ply) {
        if (setup.plies_played) *setup.plies_played = ply;
        const vmg::Status status = vmg::status(t.v, p);
        if (status == vmg::Status::Checkmate || status == vmg::Status::NoPieces) return white_result(vmg::other(p.side));
        if (status == vmg::Status::Stalemate) return 0.5;
        const uint64_t key = position_hash(t, p);
        if (p.halfmove >= 100 || std::count(history.begin(), history.end(), key) >= 2) return 0.5;

        Searcher& mover = p.side == vmg::WHITE ? *setup.white : *setup.black;
        const SearchResult result = mover.search(p, setup.limits, history);
        vmg::Move move = result.best;
        // auch wenn gleich zufaellig gezogen wird: gelernt wird der Zug der Suche
        if (setup.policy_record && result.found && std::abs(result.score) < 3000)
            setup.policy_record->push_back({p, result.best});
        const bool random = setup.random_move > 0 && chance(rng, setup.random_move);
        if (random) {
            const std::vector<vmg::Move> moves = vmg::legal_moves(t.v, p);
            move = moves[static_cast<std::size_t>(uniform(rng, 0, static_cast<int>(moves.size()) - 1))];
        }
        if (setup.adjudicate_score > 0) {
            const int white_score = p.side == vmg::WHITE ? result.score : -result.score;
            if (white_score > setup.adjudicate_score) decided_for_white = std::max(decided_for_white, 0) + 1;
            else if (white_score < -setup.adjudicate_score) decided_for_white = std::min(decided_for_white, 0) - 1;
            else decided_for_white = 0;
            if (decided_for_white >= 5) return 1.0;
            if (decided_for_white <= -5) return 0.0;
        }
        if (record && std::abs(result.score) < 3000 && !vmg::in_check(t.v, p, p.side)) {
            // Nur "ruhige" Stellungen: das Netz bewertet in der Suche auch nur solche.
            const bool capture = (result.best.kind != vmg::Kind::Evolve && result.best.kind != vmg::Kind::Castle && !p.cells[static_cast<std::size_t>(result.best.to)].empty()) ||
                                 result.best.kind == vmg::Kind::EnPassant || result.best.promo >= 0;
            if (!capture) record->push_back({p, result.score});
        }
        history.push_back(key);
        p = vmg::apply_move(t.v, p, move);
    }
    return 0.5;
}

} // namespace gnn
