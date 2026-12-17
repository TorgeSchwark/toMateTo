// Raetsel "Gewinne Material" fuer beliebige Spielregeln - auf einem starken
// Rechner, nie auf dem Pi (website/puzzle_build.py ruft es auf).
//
// Ein Raetsel ist eine Stellung, in der die Seite am Zug durch genau EINEN Zug
// echtes Material gewinnt: am Ende der Loesung ist wirklich geschlagen worden
// (nicht nur "die Bewertung ist besser"), und der Gewinn haelt, auch wenn man
// tiefer rechnet. Gesucht wird mit einer Suche, die NUR Material zaehlt (plus
// Ruhesuche fuer Schlagfolgen) - so ist "gewinnt eine Figur" genau messbar:
//
//   * die Suche bis Tiefe D (Standard 5 Halbzuege) gewinnt mindestens `gain`
//     Centibauern Material, eine Suche bis Tiefe 1 (nur Schlagen) nicht -
//     sonst haengt einfach eine Figur und es ist keine Taktik
//   * der zweitbeste Zug gewinnt hoechstens gain/2 und ist klar schlechter
//   * dasselbe gilt noch bei Tiefe D + verify (Nachpruefung)
//   * die Loesung: Zug des Loesers, beste Verteidigung (nach Material, bei
//     Gleichstand die natuerlichste nach der Handbewertung), Zug des Loesers ...
//     Jeder weitere Zug des Loesers ist wieder der einzige gute. Sie endet,
//     sobald der Gewinn geschlagen ist und haelt (Gegner am Zug, Suche bis
//     Tiefe 3 holt ihn nicht zurueck).
// Dazu die Motive (Gabel, Spiess, Fesselung, Abzug, Opfer ...), aus den
// Zugregeln abgelesen - das funktioniert auch mit erfundenen Figuren.
//
//   puzzles [--games N] [--count N] [--minutes M] [--seed S] [--depth D]
//           [--verify V] [--gain CP] [--max-moves K] [--share P] [--nodes N]
//           [--early R] [--early-depth D] [--hold-depth H] [--validate]
//           [--check] [--values]
//   stdin Zeile 1: die Spielregeln (Format von vmg_cli, wie bei play)
//   --check: danach je Zeile "history N (von nach umwandlung art)..." - je eine
//            Antwortzeile {"found":true,...} oder {"found":false,"reason":".."}
//   sonst:   (Zeilen "history ..." nach den Regeln: schon vorhandene Raetsel, die nicht noch
//            einmal gefunden werden sollen)
//            Partien schwacher Stufen spielen und darin suchen; je Fund eine
//            Zeile {"start":[[..]],"solution":[[..]],"alternatives":[..],
//            "gain":cp,"themes":[..],"legal":n,"pieces":n,"solver_moves":k,
//            "rating":r}
//   --values: Figurenwerte und Gewinnschwelle zeigen

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <iostream>
#include <map>
#include <random>
#include <sstream>
#include <string>
#include <unordered_set>
#include <vector>

#include "games.h"
#include "levels.h"
#include "search.h"

using namespace gnn;

namespace {

constexpr int kMaxHistory = 2000;

[[noreturn]] void fail(const std::string& message) {
    std::printf("{\"ok\":false,\"error\":\"%s\"}\n", message.c_str());
    std::exit(0);
}

bool is_mate(int score) { return std::abs(score) > kMate - 1000; }

std::string move_text(const vmg::Move& m) {
    return "[" + std::to_string(m.from) + "," + std::to_string(m.to) + "," + std::to_string(m.promo) + "," +
           std::to_string(static_cast<int>(m.kind)) + "]";
}

std::string moves_text(const std::vector<vmg::Move>& moves) {
    std::string out = "[";
    for (std::size_t i = 0; i < moves.size(); ++i) out += (i ? "," : "") + move_text(moves[i]);
    return out + "]";
}

// Partie nachspielen (wie play.cpp): jeder Zug muss erlaubt sein.
bool replay(const VariantTables& tables, const std::string& line, vmg::Position& position,
            std::vector<uint64_t>& history, std::vector<vmg::Move>& moves, std::string& error) {
    position = vmg::start_position(tables.v);
    history.clear();
    moves.clear();
    std::istringstream in(line);
    std::string word;
    int count = 0;
    if (in >> word) {
        if (word != "history" || !(in >> count) || count < 0 || count > kMaxHistory) {
            error = "bad history";
            return false;
        }
    }
    for (int i = 0; i < count; ++i) {
        int from = 0, to = 0, promo = 0, kind = 0;
        if (!(in >> from >> to >> promo >> kind)) {
            error = "bad history";
            return false;
        }
        bool found = false;
        for (const vmg::Move& m : vmg::legal_moves(tables.v, position)) {
            if (m.from == from && m.to == to && m.promo == promo && static_cast<int>(m.kind) == kind) {
                history.push_back(position_hash(tables, position));
                position = vmg::apply_move(tables.v, position, m);
                moves.push_back(m);
                found = true;
                break;
            }
        }
        if (!found) {
            error = "illegal move in history";
            return false;
        }
    }
    return true;
}

// Material aus Sicht von `side` (Koenige zaehlen nicht).
int material(const VariantTables& t, const vmg::Position& p, vmg::Color side) {
    int sum = 0;
    for (int sq = 0; sq < t.squares; ++sq) {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
        if (c.empty()) continue;
        const int v = t.value[static_cast<std::size_t>(c.type)];
        sum += c.color == side ? v : -v;
    }
    return sum;
}

// Abtausch auf EINEM Feld (statisch, aber mit den echten Regeln): die Seite am Zug darf auf `square` schlagen oder
// aufhoeren, dann die andere ebenso. Wert (Material) aus Sicht der Seite am Zug in `p`.
int exchange_on(const VariantTables& t, const vmg::Position& p, int square, int depth = 0) {
    int best = material(t, p, p.side); // aufhoeren
    if (depth >= 40 || p.cells[static_cast<std::size_t>(square)].empty()) return best;
    for (const vmg::Move& m : vmg::legal_moves(t.v, p)) {
        if (m.to != square || m.kind == vmg::Kind::Castle) continue;
        best = std::max(best, -exchange_on(t, vmg::apply_move(t.v, p, m), square, depth + 1));
    }
    return best;
}

// Rueckschlag-Pruefung am Ende einer Loesung (Gegner am Zug in `p`): jeder Gegnerzug, danach hoechstens der Abtausch auf
// seinem Zielfeld. Der kleinste Wert aus Sicht des Loesers. Bewusst KEINE anderen Schlaege: ein Gewinn, der erst durch
// eine spaetere Gabel o. ae. entsteht, sieht der Spieler nicht - er gehoert dann in die Loesung (sonst "Rueckschlag!").
int material_after_replies(const VariantTables& t, const vmg::Position& p) {
    const vmg::Color solver = vmg::other(p.side);
    int worst = material(t, p, solver);
    for (const vmg::Move& r : vmg::legal_moves(t.v, p)) {
        const vmg::Position q = vmg::apply_move(t.v, p, r);
        const bool changes = r.kind == vmg::Kind::EnPassant || r.kind == vmg::Kind::Evolve || r.promo >= 0 ||
                             (r.kind != vmg::Kind::Castle && !p.cells[static_cast<std::size_t>(r.to)].empty());
        worst = std::min(worst, changes ? exchange_on(t, q, r.to) : material(t, q, solver));
    }
    return worst;
}

struct MaterialEvaluator : Evaluator {
    explicit MaterialEvaluator(const VariantTables& tables) : t(tables) {}
    int evaluate(const vmg::Position& p) override { return material(t, p, p.side); }
    const VariantTables& t;
};

// Fuer exakte Werte bei fester Tiefe: nichts, was Zweige auslaesst oder kuerzt.
SearchOptions material_options() {
    SearchOptions o;
    o.see = o.history = o.qtt = true;
    return o;
}

struct Settings {
    int depth = 5;
    int verify = 2;
    int gain = 0; // 0 = aus den Figurenwerten
    int max_moves = 4;
    // Vorfilter: nach einer billigen Suche bis Tiefe `early_depth` muss schon ein Teil des Gewinns sichtbar sein
    // (Anteil `early` von gain; 0 = aus). Die allermeisten Stellungen haben gar keine Taktik - die sollen nicht
    // die volle Tiefe kosten.
    int early_depth = 3;
    double early = 0.0;
    int hold_depth = 5; // so tief (Halbzuege) wird geprueft, ob der Gewinn am Ende der Loesung bleibt
    // Qualitaet mit der vollen Engine (good_puzzle): Tiefe, Knotengrenze je Suche, und wie viel die zweitbeste
    // Moeglichkeit hoechstens wert sein darf (sonst ist die Stellung auch ohne die Loesung gewonnen)
    int quality_depth = 9;
    uint64_t quality_nodes = 1'200'000;
    int quality_limit = 150;
    int quality_margin = 0; // so viel muss die Loesung besser sein als jeder andere Zug (0 = halber Gewinn)
    bool quality_only = false; // --validate: nur die Qualitaetspruefung (Material schon geprueft)
    // Unabhaengige Gegenprobe (class Plain): Halbzuege nach dem Ende der Loesung, Tiefe der Eindeutigkeitsprobe
    // und Knotengrenze je Teilpruefung (bei Ueberschreitung: "unknown" - gilt wie durchgefallen)
    int plain_forced = 5;
    int plain_hold = 4;
    bool explain = false;
    int plain_unique = 5;
    double plain_unique_seconds = 20; // Zeit fuer den tiefen Durchgang der Eindeutigkeitspruefung
    int plain_unique_floor = 3;       // reicht sie nicht, gilt ein flacherer, aber vollstaendiger Durchgang
    uint64_t plain_nodes = 60'000'000;
    double plain_seconds = 120; // je Teilpruefung; danach "unknown"
    bool plain_slow = false;    // die einfache, langsame Fassung (zum Vergleichen)
    // Matt-Raetsel als Beifang: Stellungen, in denen die Suche ein erzwungenes Matt sieht (--mates)
    bool mates = false;
    bool mate1 = true; // mit --mates auch Matt in 1 (jeder Zug, der sofort matt setzt, loest)
    bool only_mates = false; // --only-mates: gar nicht erst nach Materialgewinn suchen
    int max_mate_in = 3;
    uint64_t mate_nodes = 30'000'000;
    double mate_seconds = 40;
    uint64_t nodes = 6'000'000;
    double seconds = 30.0;
};

struct Puzzle {
    std::vector<vmg::Move> solution;
    std::vector<std::vector<vmg::Move>> alternatives;
    int gain = 0;
    int legal = 0;
    int pieces = 0;
    int solver_moves = 0;
    int rating = 0;
    std::vector<std::string> themes;
    bool mate = false; // Matt-Raetsel (statt Material)
};

// Gewinnschwelle: etwa eine leichte Figur. 85 % des billigsten Nicht-Bauern,
// mindestens 200 - so zaehlt ein Bauer nie als "Figur gewonnen". Figuren, die
// kaum mehr als ein Bauer wert sind (unter 200), zaehlen dabei nicht.
int default_gain(const VariantTables& t) {
    int cheapest = 0;
    for (int type = 0; type < t.types; ++type) {
        const vmg::PieceType& piece = t.v.types[static_cast<std::size_t>(type)];
        if (piece.royal || piece.pawn) continue;
        const int v = t.value[static_cast<std::size_t>(type)];
        if (v < 200) continue;
        cheapest = cheapest ? std::min(cheapest, v) : v;
    }
    return std::max(200, static_cast<int>(std::lround(0.85 * (cheapest ? cheapest : 300))));
}

// ---------------------------------------------------------------- Unabhaengige Gegenprobe
// Eine zweite, bewusst einfache Pruefung, die NICHT die Suche der Engine benutzt: Alpha-Beta ohne Tabellen,
// ohne Kuerzungen, ohne Verlaufswerte - nur Material und eine Ruhesuche, die jede Materialaenderung (Schlag,
// Umwandlung, Verwandlung) ausspielt; wer im Schach steht, muss alle Zuege pruefen. Gemeinsam mit der Engine ist
// nur die Zugerzeugung der Regeln. Sehen beide Pruefungen den Gewinn, ist er echt - die einfache hat das letzte Wort.
class PlainSlow {
public:
    static constexpr int kInf = 1'000'000;
    static constexpr int kMaxQuiet = 30; // so tief hoechstens ausspielen (Schlagfolgen sind viel kuerzer)

    PlainSlow(const VariantTables& tables, uint64_t node_limit) : t_(tables), limit_(node_limit) {}

    void begin() {
        nodes_ = 0;
        aborted_ = false;
    }
    bool aborted() const { return aborted_; }
    uint64_t nodes() const { return nodes_; }

    // Wert fuer die Seite am Zug (Material, Mattwerte). `depth` Halbzuege voll, danach Ruhesuche.
    // `hints`: die Zuege der Loesung ab dieser Stellung - nur fuer die Reihenfolge, das Ergebnis aendern sie nicht.
    int search(const vmg::Position& p, int depth, int alpha, int beta, int ply,
               const std::vector<vmg::Move>* hints = nullptr) {
        if (aborted_ || ++nodes_ > limit_) {
            aborted_ = true;
            return 0;
        }
        if (depth <= 0) return quiesce(p, alpha, beta, ply, 0);
        const std::vector<vmg::Move> moves = vmg::legal_moves(t_.v, p);
        if (moves.empty()) return terminal(p, ply);
        const int before = material(t_, p, p.side);
        std::vector<vmg::Position> kids;
        std::vector<std::pair<int, std::size_t>> order;
        kids.reserve(moves.size());
        order.reserve(moves.size());
        for (std::size_t i = 0; i < moves.size(); ++i) {
            kids.push_back(vmg::apply_move(t_.v, p, moves[i]));
            int key = material(t_, kids.back(), p.side) - before;
            if (hints && ply >= 1 && ply <= static_cast<int>(hints->size()) &&
                moves[i].same_as((*hints)[static_cast<std::size_t>(ply - 1)]))
                key += 1 << 20;
            order.emplace_back(-key, i);
        }
        std::sort(order.begin(), order.end());
        int best = -kInf;
        for (const auto& [key, i] : order) {
            const int score = -search(kids[i], depth - 1, -beta, -alpha, ply + 1, hints);
            if (aborted_) return 0;
            best = std::max(best, score);
            alpha = std::max(alpha, score);
            if (alpha >= beta) break;
        }
        return best;
    }

    int quiesce(const vmg::Position& p, int alpha, int beta, int ply, int qply) {
        if (aborted_ || ++nodes_ > limit_) {
            aborted_ = true;
            return 0;
        }
        const int stand = material(t_, p, p.side);
        const bool check = vmg::in_check(t_.v, p, p.side);
        int best = -kInf;
        if (!check || qply >= kMaxQuiet) {
            if (qply >= kMaxQuiet || stand >= beta) return stand;
            best = stand;
            alpha = std::max(alpha, stand);
        }
        const std::vector<vmg::Move> moves = vmg::legal_moves(t_.v, p);
        if (moves.empty()) return terminal(p, ply);
        std::vector<vmg::Position> kids;
        std::vector<std::pair<int, std::size_t>> order;
        for (const vmg::Move& m : moves) {
            vmg::Position child = vmg::apply_move(t_.v, p, m);
            const int delta = material(t_, child, p.side) - stand;
            if (delta == 0 && !check) continue; // nichts geschlagen, nichts verwandelt
            order.emplace_back(-delta, kids.size());
            kids.push_back(std::move(child));
        }
        std::sort(order.begin(), order.end());
        for (const auto& [key, i] : order) {
            const int score = -quiesce(kids[i], -beta, -alpha, ply + 1, qply + 1);
            if (aborted_) return 0;
            best = std::max(best, score);
            alpha = std::max(alpha, score);
            if (alpha >= beta) break;
        }
        return best;
    }

private:
    int terminal(const vmg::Position& p, int ply) const {
        const vmg::Status s = vmg::status(t_.v, p);
        return (s == vmg::Status::Checkmate || s == vmg::Status::NoPieces) ? -(kMate - ply) : 0;
    }

    const VariantTables& t_;
    uint64_t limit_;
    uint64_t nodes_ = 0;
    bool aborted_ = false;
};

// Schnelle Fassung derselben Pruefung (Standard). Gleiche Regeln und gleiche Werte wie PlainSlow (oben) - nur weniger
// Arbeit, damit auch Bretter mit 60-100 Zuegen je Stellung in Sekunden statt Minuten geprueft werden:
//  - Zuege werden erst gespielt, wenn sie drankommen: ein Abbruch spart den Rest, die Legalitaet ebenso;
//  - die Ruhesuche erzeugt nur Zuege, die Material aendern koennen (Schlag, Umwandlung, Verwandlung);
//  - die Zugreihenfolge (Schlagwert, Killerzuege, Verlauf) aendert nur die Geschwindigkeit, nie den Wert.
// `--slow` rechnet mit PlainSlow; beide muessen dieselben Urteile fallen (website/tests/test_puzzle_checks.py).
class Plain {
public:
    static constexpr int kInf = 1'000'000;
    static constexpr int kMaxQuiet = 30;
    static constexpr int kMaxPly = 64;

    Plain(const VariantTables& tables, uint64_t node_limit, double seconds)
        : t_(tables), limit_(node_limit), seconds_(seconds), default_limit_(node_limit), default_seconds_(seconds),
          history_(static_cast<std::size_t>(tables.squares) * static_cast<std::size_t>(tables.squares), 0) {
        reset_heuristics();
    }

    void reset_heuristics() {
        std::fill(history_.begin(), history_.end(), 0);
        for (auto& k : killers_) k = {-1, -1};
    }
    void begin() {
        nodes_ = 0;
        aborted_ = false;
        started_ = std::chrono::steady_clock::now();
    }
    // Neues Budget (Knoten, Sekunden) fuer die folgenden Durchgaenge; 0 = wie beim Bau
    void budget(uint64_t nodes, double seconds) {
        limit_ = nodes > 0 ? nodes : default_limit_;
        seconds_ = seconds > 0 ? seconds : default_seconds_;
    }
    bool aborted() const { return aborted_; }
    uint64_t nodes() const { return nodes_; }

    // Wert fuer die Seite am Zug (Material, Mattwerte). `depth` Halbzuege voll, danach Ruhesuche.
    // `hints`: die Zuege der Loesung ab dieser Stellung - nur fuer die Reihenfolge.
    int search(const vmg::Position& p, int depth, int alpha, int beta, int ply,
               const std::vector<vmg::Move>* hints = nullptr) {
        if (tick()) return 0;
        if (depth <= 0) return quiesce(p, alpha, beta, ply, 0);
        std::vector<vmg::Move> moves;
        pseudo_all(p, moves);
        std::vector<std::pair<int, int>> order(moves.size());
        const vmg::Move* hint =
            (hints && ply >= 1 && ply <= static_cast<int>(hints->size())) ? &(*hints)[static_cast<std::size_t>(ply - 1)] : nullptr;
        for (std::size_t i = 0; i < moves.size(); ++i) {
            int key = order_key(p, moves[i], ply);
            if (hint && moves[i].same_as(*hint)) key += 1 << 20;
            order[i] = {-key, static_cast<int>(i)};
        }
        std::sort(order.begin(), order.end());
        int best = -kInf;
        bool any = false;
        for (const auto& entry : order) {
            const vmg::Move& m = moves[static_cast<std::size_t>(entry.second)];
            const vmg::Position child = vmg::apply_move(t_.v, p, m);
            if (vmg::in_check(t_.v, child, p.side)) continue; // nicht erlaubt: der eigene Koenig stuende im Schach
            any = true;
            const int score = -search(child, depth - 1, -beta, -alpha, ply + 1, hints);
            if (aborted_) return 0;
            best = std::max(best, score);
            alpha = std::max(alpha, score);
            if (alpha >= beta) {
                note_cutoff(p, m, ply, depth);
                break;
            }
        }
        return any ? best : terminal(p, ply);
    }

    int quiesce(const vmg::Position& p, int alpha, int beta, int ply, int qply) {
        if (tick()) return 0;
        const int stand = material(t_, p, p.side);
        const bool check = vmg::in_check(t_.v, p, p.side);
        int best = -kInf;
        if (!check || qply >= kMaxQuiet) {
            if (qply >= kMaxQuiet || stand >= beta) return stand;
            best = stand;
            alpha = std::max(alpha, stand);
        }
        std::vector<vmg::Move> moves;
        pseudo_all(p, moves);
        std::vector<std::pair<int, int>> order;
        bool legal_seen = false;
        for (std::size_t i = 0; i < moves.size(); ++i) {
            if (!check && !may_change_material(p, moves[i])) continue; // aendert kein Material: nicht ausspielen
            const vmg::Position child = vmg::apply_move(t_.v, p, moves[i]);
            if (vmg::in_check(t_.v, child, p.side)) continue;
            legal_seen = true;
            const int delta = material(t_, child, p.side) - stand;
            if (delta == 0 && !check) continue;
            order.emplace_back(-delta, static_cast<int>(i));
        }
        if (!legal_seen) { // kein Schlag moeglich: gibt es ueberhaupt einen erlaubten Zug?
            for (const vmg::Move& m : moves) {
                if (!check && may_change_material(p, m)) continue; // schon geprueft: alle nicht erlaubt
                if (!vmg::in_check(t_.v, vmg::apply_move(t_.v, p, m), p.side)) {
                    legal_seen = true;
                    break;
                }
            }
            if (!legal_seen) return terminal(p, ply);
        }
        std::sort(order.begin(), order.end());
        for (const auto& entry : order) {
            const vmg::Position child = vmg::apply_move(t_.v, p, moves[static_cast<std::size_t>(entry.second)]);
            const int score = -quiesce(child, -beta, -alpha, ply + 1, qply + 1);
            if (aborted_) return 0;
            best = std::max(best, score);
            alpha = std::max(alpha, score);
            if (alpha >= beta) break;
        }
        return best;
    }

private:
    bool tick() {
        if (aborted_) return true;
        if (++nodes_ > limit_) {
            aborted_ = true;
            return true;
        }
        if ((nodes_ & 2047) == 0 && seconds_ > 0 &&
            std::chrono::duration<double>(std::chrono::steady_clock::now() - started_).count() > seconds_) {
            aborted_ = true;
            return true;
        }
        return false;
    }

    void pseudo_all(const vmg::Position& p, std::vector<vmg::Move>& out) const {
        out.reserve(128);
        for (int sq = 0; sq < t_.squares; ++sq) vmg::pseudo_moves(t_.v, p, sq, out);
    }

    // Kann dieser Zug das Material aendern? Nur Schlag (auch en passant), Umwandlung/Verwandlung und Evolution.
    static bool may_change_material(const vmg::Position& p, const vmg::Move& m) {
        return m.kind == vmg::Kind::EnPassant || m.kind == vmg::Kind::Evolve || m.promo >= 0 ||
               (m.kind != vmg::Kind::Castle && !p.cells[static_cast<std::size_t>(m.to)].empty());
    }

    // Nur fuer die Reihenfolge: grosse Beute zuerst, dann Killerzuege und bewaehrte stille Zuege.
    int order_key(const vmg::Position& p, const vmg::Move& m, int ply) const {
        const vmg::Cell& mover = p.cells[static_cast<std::size_t>(m.from)];
        int key = 0;
        if (m.kind == vmg::Kind::EnPassant) {
            if (p.ep_victim >= 0 && !p.cells[static_cast<std::size_t>(p.ep_victim)].empty())
                key += 10 * t_.value[static_cast<std::size_t>(p.cells[static_cast<std::size_t>(p.ep_victim)].type)];
        } else if (m.kind != vmg::Kind::Castle) {
            const vmg::Cell& to = p.cells[static_cast<std::size_t>(m.to)];
            if (!to.empty()) key += (to.color == mover.color ? -10 : 10) * t_.value[static_cast<std::size_t>(to.type)];
        }
        if (m.promo >= 0)
            key += 10 * (t_.value[static_cast<std::size_t>(m.promo)] - t_.value[static_cast<std::size_t>(mover.type)]);
        if (key == 0) {
            const int code = m.from * t_.squares + m.to;
            if (ply >= 0 && ply < kMaxPly) {
                if (killers_[static_cast<std::size_t>(ply)][0] == code) key = 600;
                else if (killers_[static_cast<std::size_t>(ply)][1] == code) key = 500;
            }
            key += std::min(history_[static_cast<std::size_t>(code)], 400);
        } else {
            key -= t_.value[static_cast<std::size_t>(mover.type)] / 128; // billigster Schlaeger zuerst
        }
        return key;
    }

    void note_cutoff(const vmg::Position& p, const vmg::Move& m, int ply, int depth) {
        if (may_change_material(p, m)) return; // nur stille Zuege merken
        const int code = m.from * t_.squares + m.to;
        if (ply >= 0 && ply < kMaxPly && killers_[static_cast<std::size_t>(ply)][0] != code) {
            killers_[static_cast<std::size_t>(ply)][1] = killers_[static_cast<std::size_t>(ply)][0];
            killers_[static_cast<std::size_t>(ply)][0] = code;
        }
        int& h = history_[static_cast<std::size_t>(code)];
        h = std::min(h + depth * depth, 100000);
    }

    int terminal(const vmg::Position& p, int ply) const {
        const vmg::Status s = vmg::status(t_.v, p);
        return (s == vmg::Status::Checkmate || s == vmg::Status::NoPieces) ? -(kMate - ply) : 0;
    }

    const VariantTables& t_;
    uint64_t limit_;
    double seconds_;
    uint64_t default_limit_;
    double default_seconds_;
    uint64_t nodes_ = 0;
    bool aborted_ = false;
    std::chrono::steady_clock::time_point started_ = std::chrono::steady_clock::now();
    std::vector<int> history_;
    std::array<std::array<int, 2>, kMaxPly> killers_{};
};

enum class Verdict { Ok, Fail, Unknown };


// ---------------------------------------------------------------- Gegenprobe fuer Matt-Raetsel
// Genauso einfach wie Plain: erschoepfende Suche nach einem erzwungenen Matt, ohne Tabellen und Kuerzungen.
// Matt in n = der Loeser hat n Zuege, JEDE Verteidigung wird gematt. Eindeutig = jeder andere erste Zug
// erzwingt kein Matt in hoechstens n Zuegen.
class MateSearch {
public:
    MateSearch(const VariantTables& tables, uint64_t node_limit, double seconds = 0)
        : t_(tables), limit_(node_limit), seconds_(seconds) {}
    void begin() {
        nodes_ = 0;
        aborted_ = false;
        started_ = std::chrono::steady_clock::now();
    }
    bool aborted() const { return aborted_; }

    // Verteidiger am Zug; der Loeser hat noch `k` Zuege: wird die Seite am Zug erzwungen gematt?
    bool lost(const vmg::Position& p, int k) {
        if (tick()) return false;
        std::vector<vmg::Move> moves;
        pseudo_all(p, moves);
        bool any = false;
        for (const vmg::Move& r : moves) {
            const vmg::Position child = vmg::apply_move(t_.v, p, r);
            if (vmg::in_check(t_.v, child, p.side)) continue; // nicht erlaubt
            any = true;
            if (k == 0) return false; // es gibt einen Zug und der Loeser keinen mehr
            if (!win(child, k) || aborted_) return false;
        }
        return any ? true : vmg::status(t_.v, p) == vmg::Status::Checkmate;
    }

    // Loeser am Zug mit `k` Zuegen: gibt es einen Zug, nach dem die Verteidigung gematt wird?
    bool win(const vmg::Position& p, int k) {
        if (tick()) return false;
        const vmg::Color solver = p.side, defender = vmg::other(solver);
        std::vector<vmg::Move> moves;
        pseudo_all(p, moves);
        for (int pass = 0; pass < 2; ++pass) { // erst Schachgebote, dann (ab dem vorletzten Zug) stille Zuege
            if (pass == 1 && k <= 1) break;    // beim letzten Zug kann nur ein Schachgebot matt setzen
            for (const vmg::Move& m : moves) {
                const vmg::Position child = vmg::apply_move(t_.v, p, m);
                if (vmg::in_check(t_.v, child, defender) != (pass == 0)) continue;
                if (vmg::in_check(t_.v, child, solver)) continue; // nicht erlaubt
                if (lost(child, k - 1)) return true;
                if (aborted_) return false;
            }
        }
        return false;
    }

private:
    bool tick() {
        if (aborted_) return true;
        if (++nodes_ > limit_) {
            aborted_ = true;
            return true;
        }
        if ((nodes_ & 255) == 0 && seconds_ > 0 &&
            std::chrono::duration<double>(std::chrono::steady_clock::now() - started_).count() > seconds_) {
            aborted_ = true;
            return true;
        }
        return false;
    }
    void pseudo_all(const vmg::Position& p, std::vector<vmg::Move>& out) const {
        out.reserve(128);
        for (int sq = 0; sq < t_.squares; ++sq) vmg::pseudo_moves(t_.v, p, sq, out);
    }

    const VariantTables& t_;
    uint64_t limit_;
    double seconds_;
    uint64_t nodes_ = 0;
    bool aborted_ = false;
    std::chrono::steady_clock::time_point started_ = std::chrono::steady_clock::now();
};

class Finder {
public:
    Finder(const VariantTables& tables, const Settings& settings)
        : t_(tables), s_(settings), material_eval_(tables), hand_eval_(tables),
          search_(tables, material_eval_, 20, material_options()),
          hand_(tables, hand_eval_, 17, SearchOptions::standard()), plain_(tables, settings.plain_nodes, settings.plain_seconds),
          plain_slow_(tables, settings.plain_nodes), mate_(tables, settings.mate_nodes, settings.mate_seconds) {
        gain_ = s_.gain > 0 ? s_.gain : default_gain(tables);
        margin_ = std::max(120, gain_ * 6 / 10);
    }

    int gain() const { return gain_; }

    // Motive eines Matt-Raetsels: `line` = Halbzuege ab `root` (Loeser am Zug), endet im Matt. Zu den allgemeinen Motiven
    // (themes) kommen die Mattbilder des letzten Zugs: Doppelschach, Abzug, Erstickungsmatt (alle Fluchtfelder des Koenigs
    // von eigenen Figuren besetzt) und Grundreihenmatt (Koenig auf der Grundreihe, Felder davor von eigenen Figuren besetzt).
    std::vector<std::string> mate_motifs(const vmg::Position& root, const std::vector<vmg::Move>& line) const {
        std::vector<std::string> found;
        if (line.empty()) return found;
        const vmg::Color solver = root.side;
        const vmg::Color enemy = vmg::other(solver);
        found = themes(root, line, material(t_, root, solver));
        auto add = [&](const char* name) {
            if (std::find(found.begin(), found.end(), name) == found.end()) found.push_back(name);
        };
        vmg::Position last = root;
        for (const vmg::Move& m : line) last = vmg::apply_move(t_.v, last, m);
        if (vmg::status(t_.v, last) != vmg::Status::Checkmate) return found;
        int king = -1; // der Koenig im Matt
        for (int sq = 0; sq < t_.squares && king < 0; ++sq) {
            const vmg::Cell& c = last.cells[static_cast<std::size_t>(sq)];
            if (!c.empty() && c.color == enemy && t_.v.types[static_cast<std::size_t>(c.type)].royal &&
                vmg::is_attacked(t_.v, last, sq, solver))
                king = sq;
        }
        if (king < 0) return found;
        std::vector<int> checkers; // Felder der Figuren, die Schach bieten
        for (int sq = 0; sq < t_.squares; ++sq) {
            const vmg::Cell& c = last.cells[static_cast<std::size_t>(sq)];
            if (!c.empty() && c.color == solver && contains(attacks(last, sq), king)) checkers.push_back(sq);
        }
        if (checkers.size() >= 2) add("double_check");
        if (!checkers.empty() && std::find(checkers.begin(), checkers.end(), line.back().to) == checkers.end())
            add("discovered");
        const std::vector<int> around = attacks(last, king);
        const int row = king / t_.width;
        int blocked = 0, open = 0, off_row = 0, off_row_blocked = 0;
        for (int sq : around) {
            const vmg::Cell& c = last.cells[static_cast<std::size_t>(sq)];
            const bool own = !c.empty() && c.color == enemy;
            blocked += own;
            open += !own;
            if (sq / t_.width != row) {
                ++off_row;
                off_row_blocked += own;
            }
        }
        if (open == 0 && blocked >= 3) {
            add("smothered");
        } else if (row == (enemy == vmg::WHITE ? 0 : t_.height - 1) && off_row > 0 && off_row_blocked == off_row) {
            bool on_row = false;
            for (int sq : checkers) on_row = on_row || sq / t_.width == row;
            if (on_row) add("back_rank");
        }
        if (line.size() == 1) found.erase(std::remove(found.begin(), found.end(), std::string("check")), found.end());
        return found;
    }

    // Unabhaengige Gegenprobe (class Plain) einer fertigen Loesung ab `root` (Loeser am Zug):
    //   - jeder Zug erlaubt, danach laeuft die Partie noch, am Ende liegt das Material um `gain` vorn
    //   - Abtausch: jeder Gegnerzug (Rueckschlag, Schach ...) und danach alle Schlagfolgen - der Gewinn bleibt
    //   - Zwangsgewinn: schon der ERSTE Zug gewinnt gegen jede Verteidigung, nicht nur gegen die gespeicherte
    //   - danach `plain_hold` Halbzuege weiter (Gegenangriff) - der Gewinn bleibt
    //   - eindeutig (unique): kein anderer erster Zug (ausser den erlaubten) gewinnt auch nur gain/2
    bool explain = false;
    Verdict plain_check(const vmg::Position& root, const std::vector<vmg::Move>& line, bool unique,
                        const std::vector<vmg::Move>& allowed_first, std::string& reason) {
        if (s_.plain_slow) return plain_check_slow(root, line, unique, allowed_first, reason);
        const vmg::Color solver = root.side;
        const int n = static_cast<int>(line.size());
        std::vector<vmg::Position> at = {root};
        for (const vmg::Move& m : line) {
            bool legal = false;
            for (const vmg::Move& c : vmg::legal_moves(t_.v, at.back()))
                if (c.same_as(m)) {
                    legal = true;
                    break;
                }
            if (!legal) return plain_fail(reason, "plain: illegal move");
            at.push_back(vmg::apply_move(t_.v, at.back(), m));
        }
        const vmg::Position& end = at.back();
        const int m0 = material(t_, root, solver);
        if (vmg::status(t_.v, end) != vmg::Status::Ongoing) return plain_fail(reason, "plain: game over");
        if (material(t_, end, solver) - m0 < gain_) return plain_fail(reason, "plain: no material");
        const int target = m0 + gain_; // so viel muss der Loeser am Ende (und nach jeder Verteidigung) haben
        plain_.reset_heuristics();

        // 1. Rueckschlag: jeder Gegnerzug, danach nur noch der Abtausch auf dessen Zielfeld
        if (material_after_replies(t_, end) < target) return plain_fail(reason, "plain: recapture");

        // 2. Gegenangriff nach dem Ende der Loesung: `plain_hold` Halbzuege, der Gegner darf drohen und Schach bieten.
        //    (Nullfenster: Wert fuer den Gegner <= -target heisst, der Loeser behaelt mindestens `target`.)
        plain_.begin();
        const int after = plain_.search(end, s_.plain_hold, -target, -target + 1, n, nullptr);
        if (plain_.aborted()) return plain_unknown(reason, "plain: counterattack too deep");
        if (after > -target) return plain_fail(reason, "plain: counterattack");

        // 3. Zwangsgewinn vom ersten Zug an, gegen JEDE Verteidigung (nicht nur die gespeicherte): mindestens so tief
        //    wie die Loesung, mindestens `plain_forced` (2-3 Zuege voraus), dann Ruhesuche
        const int forced_depth = std::max(n, s_.plain_forced);
        plain_.begin();
        const std::vector<vmg::Move> hints(line.begin() + 1, line.end());
        const int forced = plain_.search(at[1], forced_depth, -target, -target + 1, 1, &hints);
        if (plain_.aborted()) return plain_unknown(reason, "plain: forced win too deep");
        if (forced > -target) {
            if (explain) { // Messhilfe: Wert jeder Verteidigung (aus Sicht des Gegners) nach dem ersten Zug
                std::fprintf(stderr, "explain: m0=%d gain=%d, n=%d\n", m0, gain_, n);
                for (const vmg::Move& r : vmg::legal_moves(t_.v, at[1])) {
                    plain_.begin();
                    const int v = -plain_.search(vmg::apply_move(t_.v, at[1], r), forced_depth - 1, -Plain::kInf, Plain::kInf, 2, nullptr);
                    std::fprintf(stderr, "  reply %d-%d: Loeser behaelt %d (%+d)\n", r.from, r.to, v, v - m0);
                }
            }
            return plain_fail(reason, "plain: not forced");
        }

        // 4. Eindeutig: sonst waere ein anderer Zug auch "richtig", wird aber als falsch gewertet
        if (unique) {
            const int limit = m0 + gain_ / 2;
            // Erst tief (begrenzte Zeit); schafft die Suche das nicht, ein flacherer Durchgang mit vollem Budget
            // (die Gewinnpruefung oben ist immer voll tief - sie entscheidet, ob das Raetsel stimmt).
            const int floor = std::min(std::min(forced_depth, s_.plain_unique), s_.plain_unique_floor);
            const std::vector<vmg::Move> firsts = vmg::legal_moves(t_.v, root);
            for (int depth = std::min(forced_depth, s_.plain_unique);; depth = floor) {
                const bool last = depth <= floor;
                plain_.budget(0, last ? 0 : s_.plain_unique_seconds);
                plain_.begin();
                bool done = true;
                for (const vmg::Move& m : firsts) {
                    if (m.same_as(line.front())) continue;
                    bool allowed = false;
                    for (const vmg::Move& a : allowed_first) allowed = allowed || a.same_as(m);
                    if (allowed) continue;
                    // Nullfenster: gewinnt der Loeser mit m mindestens `limit`? (Wert des Gegners <= -limit)
                    const int c = plain_.search(vmg::apply_move(t_.v, root, m), depth, -limit, -limit + 1, 1, nullptr);
                    if (plain_.aborted()) {
                        done = false;
                        break;
                    }
                    if (c <= -limit) {
                        plain_.budget(0, 0);
                        return plain_fail(reason, "plain: not unique");
                    }
                }
                plain_.budget(0, 0);
                if (done) break;
                if (last) return plain_unknown(reason, "plain: uniqueness too deep");
            }
        }
        return Verdict::Ok;
    }

    // Die einfache, langsame Fassung (PlainSlow) - nur zum Vergleichen (--slow)
    Verdict plain_check_slow(const vmg::Position& root, const std::vector<vmg::Move>& line, bool unique,
                        const std::vector<vmg::Move>& allowed_first, std::string& reason) {
        const vmg::Color solver = root.side;
        const int n = static_cast<int>(line.size());
        std::vector<vmg::Position> at = {root};
        for (const vmg::Move& m : line) {
            bool legal = false;
            for (const vmg::Move& c : vmg::legal_moves(t_.v, at.back()))
                if (c.same_as(m)) {
                    legal = true;
                    break;
                }
            if (!legal) return plain_fail(reason, "plain: illegal move");
            at.push_back(vmg::apply_move(t_.v, at.back(), m));
        }
        const vmg::Position& end = at.back();
        const int m0 = material(t_, root, solver);
        if (vmg::status(t_.v, end) != vmg::Status::Ongoing) return plain_fail(reason, "plain: game over");
        if (material(t_, end, solver) - m0 < gain_) return plain_fail(reason, "plain: no material");

        // 1. Rueckschlag: jeder Gegnerzug, danach nur noch der Abtausch auf dessen Zielfeld
        if (material_after_replies(t_, end) - m0 < gain_) return plain_fail(reason, "plain: recapture");

        // 2. Zwangsgewinn vom ersten Zug an, gegen JEDE Verteidigung (nicht nur die gespeicherte): mindestens so tief
        //    wie die Loesung (n Halbzuege nach dem ersten Zug), mindestens `plain_forced` (2-3 Zuege voraus), dann Ruhesuche
        const int forced_depth = std::max(n, s_.plain_forced);
        plain_slow_.begin();
        const std::vector<vmg::Move> hints(line.begin() + 1, line.end());
        const int forced = -plain_slow_.search(at[1], forced_depth, -PlainSlow::kInf, PlainSlow::kInf, 1, &hints);
        if (plain_slow_.aborted()) return plain_unknown(reason, "plain: forced win too deep");
        if (forced - m0 < gain_) {
            if (explain) { // Messhilfe: Wert jeder Verteidigung (aus Sicht des Loesers) nach dem ersten Zug
                std::fprintf(stderr, "explain: m0=%d forced=%d gain=%d, n=%d\n", m0, forced, gain_, n);
                for (const vmg::Move& r : vmg::legal_moves(t_.v, at[1])) {
                    plain_slow_.begin();
                    const int v = -plain_slow_.search(vmg::apply_move(t_.v, at[1], r), n - 1, -PlainSlow::kInf, PlainSlow::kInf, 2, nullptr);
                    std::fprintf(stderr, "  reply %d-%d value %d (%+d)\n", r.from, r.to, v, v - m0);
                }
            }
            return plain_fail(reason, "plain: not forced");
        }

        // 3. Gegenangriff nach dem Ende der Loesung
        plain_slow_.begin();
        const int after = -plain_slow_.search(end, s_.plain_hold, -PlainSlow::kInf, PlainSlow::kInf, n, nullptr);
        if (plain_slow_.aborted()) return plain_unknown(reason, "plain: counterattack too deep");
        if (after - m0 < gain_) return plain_fail(reason, "plain: counterattack");

        // 4. Eindeutig: sonst waere ein anderer Zug auch "richtig", wird aber als falsch gewertet
        if (unique) {
            const int limit = m0 + gain_ / 2;
            const int depth = std::min(forced_depth, s_.plain_unique);
            for (const vmg::Move& m : vmg::legal_moves(t_.v, root)) {
                if (m.same_as(line.front())) continue;
                bool allowed = false;
                for (const vmg::Move& a : allowed_first) allowed = allowed || a.same_as(m);
                if (allowed) continue;
                plain_slow_.begin();
                // Nullfenster: gewinnt der Loeser mit m mindestens `limit`? (Wert des Gegners <= -limit)
                const int c = plain_slow_.search(vmg::apply_move(t_.v, root, m), depth, -limit, -limit + 1, 1, nullptr);
                if (plain_slow_.aborted()) return plain_unknown(reason, "plain: uniqueness too deep");
                if (c <= -limit) return plain_fail(reason, "plain: not unique");
            }
        }
        return Verdict::Ok;
    }

    // Ende einer fertigen Loesung pruefen (--validate): bleibt der Gewinn nach Rueckschlag und Gegenangriff?
    // p: Stellung nach dem letzten Loesungszug, Gegner am Zug. reason: warum nicht. held: Gewinn, der bleibt.
    bool banked(const vmg::Position& p, const std::vector<uint64_t>& history, vmg::Color solver, int start,
                std::string& reason, int& held) {
        if (vmg::status(t_.v, p) != vmg::Status::Ongoing) {
            reason = "game over";
            return false;
        }
        if (!holds(p, history, solver, start)) {
            reason = why_ ? why_ : "no material";
            return false;
        }
        held = held_;
        return true;
    }

    // Messung (--trace): Gewinn nach Tiefe 3 und nach der vollen Tiefe, fuer jede Stellung die so weit kommt
    bool trace = false;
    int trace_mid = -99999, trace_main = -99999;

    // Sucht in `p`; `history` = Hashes der Stellungen davor. reason: warum nicht.
    bool find(const vmg::Position& p, const std::vector<uint64_t>& history, Puzzle& out, std::string& reason) {
        out = Puzzle{};
        const std::vector<vmg::Move> legal = vmg::legal_moves(t_.v, p);
        if (legal.size() < 4) return no(reason, "few moves");
        const vmg::Color solver = p.side;
        const int start = material(t_, p, solver);

        // Matt in 1 (--mates): setzt ein Zug sofort matt, ist das ein leichtes Matt-Raetsel; die Website nimmt jedes Matt als
        // Loesung an. (Wuerde sonst als "obvious" verworfen.)
        if (s_.mates && s_.mate1) {
            std::vector<vmg::Move> mating;
            for (const vmg::Move& m : legal)
                if (vmg::status(t_.v, vmg::apply_move(t_.v, p, m)) == vmg::Status::Checkmate) mating.push_back(m);
            if (!mating.empty()) {
                if (legal.size() < 8) return no(reason, "few moves");
                if (mating.size() > 3) return no(reason, "mate not unique"); // wie bei Matt in n: hoechstens 3 gleichwertige Zuege
                out.mate = true;
                out.solution = {mating.front()};
                for (std::size_t i = 1; i < mating.size(); ++i) out.alternatives.push_back({mating[i]});
                out.gain = 0;
                out.legal = static_cast<int>(legal.size());
                for (int sq = 0; sq < t_.squares; ++sq) out.pieces += !p.cells[static_cast<std::size_t>(sq)].empty();
                out.solver_moves = 1;
                out.themes = mate_motifs(p, out.solution);
                return true;
            }
        }

        if (s_.only_mates) { // nur Matt-Raetsel: die Material-Pruefungen kosten die meiste Zeit
            if (s_.early > 0) {
                const Probe mid = probe(p, history, s_.early_depth);
                if (mid.ok && !is_mate(mid.score) && mid.score - start < gain_ * s_.early) return no(reason, "no gain early");
            }
            const Probe main = probe(p, history, s_.depth);
            if (!main.ok) return no(reason, "timeout");
            if (is_mate(main.score) && main.score > 0) return find_mate(p, history, main, legal.size(), out, reason);
            return no(reason, "no mate");
        }

        // Bringt schon blosses Schlagen eine halbe Figur, haengt etwas - keine Taktik
        const Probe shallow = probe(p, history, 1);
        if (!shallow.ok || shallow.score - start >= gain_ / 2) return no(reason, "obvious");
        if (trace || s_.early > 0) {
            trace_mid = trace_main = -99999;
            const Probe mid = probe(p, history, s_.early_depth);
            if (mid.ok) trace_mid = mid.score - start;
            if (s_.early > 0 && mid.ok && !is_mate(mid.score) && trace_mid < gain_ * s_.early)
                return no(reason, "no gain early");
        }
        const Probe main = probe(p, history, s_.depth);
        if (!main.ok) return no(reason, "timeout");
        if (trace) trace_main = main.score - start;
        if (is_mate(main.score)) {
            if (s_.mates && main.score > 0) return find_mate(p, history, main, legal.size(), out, reason);
            return no(reason, "mate");
        }
        if (main.score - start < gain_) return no(reason, "no gain");
        const Probe second = probe(p, history, s_.depth, {main.best});
        if (!second.ok) return no(reason, "timeout");
        if (second.score - start > gain_ / 2 || main.score - second.score < margin_) return no(reason, "not unique");

        // Nachpruefung tiefer: derselbe Zug, derselbe Gewinn, weiterhin allein
        if (s_.verify > 0) {
            const Probe deep = probe(p, history, s_.depth + s_.verify);
            if (!deep.ok) return no(reason, "timeout");
            if (is_mate(deep.score)) return no(reason, "mate");
            if (!deep.best.same_as(main.best) || deep.score - start < gain_) return no(reason, "refuted deeper");
            const Probe deep_second = probe(p, history, s_.depth + s_.verify, {main.best});
            if (!deep_second.ok) return no(reason, "timeout");
            if (deep_second.score - start > gain_ / 2 || deep.score - deep_second.score < margin_)
                return no(reason, "not unique deeper");
        }

        if (!build_line(p, history, main.best, start, out, reason)) return false;
        {   // Qualitaet (volle Engine), dann die Gegenprobe ohne die Suche der Engine: Loesung und jede Alternative
            std::vector<vmg::Move> firsts;
            for (const auto& alt : out.alternatives) firsts.push_back(alt.front());
            std::string why;
            if (!good_puzzle(p, history, out.solution, firsts, why)) {
                reason = why;
                return false;
            }
            if (plain_check(p, out.solution, true, firsts, reason) != Verdict::Ok) return false;
            for (const auto& alt : out.alternatives)
                if (plain_check(p, alt, false, {}, reason) != Verdict::Ok) return false;
        }
        out.gain = held_;
        out.legal = static_cast<int>(legal.size());
        for (int sq = 0; sq < t_.squares; ++sq) out.pieces += !p.cells[static_cast<std::size_t>(sq)].empty();
        out.solver_moves = static_cast<int>(out.solution.size() + 1) / 2;
        out.themes = themes(p, out.solution, start);
        out.rating = rating(out);
        return true;
    }

private:
    struct Probe {
        bool ok = false;
        vmg::Move best;
        int score = 0;
    };

    // Matt-Raetsel (--mates): der Loeser setzt in n Zuegen matt, gegen JEDE Verteidigung - erschoepfende Suche (MateSearch),
    // nicht die Suche der Engine. Eindeutig: genau die gleich schnellen ersten Zuege (hoechstens 3) setzen in hoechstens
    // n Zuegen matt; jede Loesung wird gegen die Verteidigung gespielt, die am laengsten widersteht, und unterwegs ist
    // der Zug des Loesers eindeutig (nur der letzte nicht: dort zaehlt jedes Matt).
    bool find_mate(const vmg::Position& p, const std::vector<uint64_t>& history, const Probe& main, std::size_t legal_count,
                   Puzzle& out, std::string& reason) {
        const int plies = kMate - main.score;
        const int n = (plies + 1) / 2;
        if (plies % 2 == 0 || n < 2 || n > s_.max_mate_in) return no(reason, "mate length");
        // billige Vorprobe: setzt ein anderer erster Zug langsamer matt, ist es nicht eindeutig
        const Probe second = probe(p, history, s_.depth, {main.best});
        if (!second.ok) return no(reason, "timeout");
        if (second.score > 0 && is_mate(second.score) && kMate - second.score > plies) return no(reason, "mate not unique");

        mate_.begin();
        std::vector<vmg::Move> firsts;
        for (const vmg::Move& f : vmg::legal_moves(t_.v, p)) {
            if (mate_.lost(vmg::apply_move(t_.v, p, f), n - 1)) firsts.push_back(f);
            if (mate_.aborted()) return no(reason, "mate timeout");
        }
        if (firsts.empty()) return no(reason, "mate not forced");
        if (firsts.size() > 3) return no(reason, "mate not unique");
        // alle gleich schnell? (ein erster Zug mit kuerzerem Matt macht das Raetsel zu einem anderen)
        for (const vmg::Move& f : firsts)
            if (n >= 2 && mate_.lost(vmg::apply_move(t_.v, p, f), n - 2)) return no(reason, "mate shorter");

        std::vector<std::vector<vmg::Move>> lines;
        for (const vmg::Move& f : firsts) {
            std::vector<vmg::Move> line = {f};
            vmg::Position cur = vmg::apply_move(t_.v, p, f);
            int left = n - 1; // Loeserzuege, die noch kommen duerfen
            while (vmg::status(t_.v, cur) != vmg::Status::Checkmate) {
                if (left <= 0) return no(reason, "mate line");
                // Verteidigung: der Zug, nach dem das Matt am spaetesten kommt; bei Gleichstand der mit dem meisten Material
                vmg::Move reply;
                int reply_d = 0, reply_material = -Plain::kInf;
                for (const vmg::Move& r : vmg::legal_moves(t_.v, cur)) {
                    const vmg::Position after = vmg::apply_move(t_.v, cur, r);
                    int d = 0;
                    for (int j = 1; j <= left && !d; ++j) {
                        if (mate_.win(after, j)) d = j;
                        if (mate_.aborted()) return no(reason, "mate timeout");
                    }
                    if (!d) return no(reason, "mate not forced");
                    const int material_after = material(t_, after, cur.side);
                    if (d > reply_d || (d == reply_d && material_after > reply_material)) {
                        reply = r;
                        reply_d = d;
                        reply_material = material_after;
                    }
                }
                line.push_back(reply);
                cur = vmg::apply_move(t_.v, cur, reply);
                // der Zug des Loesers: der schnellste Matt-Zug; vor dem letzten Zug nur einer
                std::vector<vmg::Move> mating;
                for (const vmg::Move& s : vmg::legal_moves(t_.v, cur)) {
                    if (mate_.lost(vmg::apply_move(t_.v, cur, s), left - 1)) mating.push_back(s);
                    if (mate_.aborted()) return no(reason, "mate timeout");
                }
                if (mating.empty()) return no(reason, "mate not forced");
                vmg::Move chosen = mating.front();
                if (reply_d > 1) {
                    if (mating.size() > 1) return no(reason, "mate not unique");
                } else {
                    for (const vmg::Move& s : mating)
                        if (vmg::status(t_.v, vmg::apply_move(t_.v, cur, s)) == vmg::Status::Checkmate) {
                            chosen = s;
                            break;
                        }
                }
                line.push_back(chosen);
                cur = vmg::apply_move(t_.v, cur, chosen);
                --left;
            }
            if (static_cast<int>(line.size()) != 2 * n - 1) return no(reason, "mate line");
            lines.push_back(std::move(line));
        }
        out.mate = true;
        out.solution = lines.front();
        out.alternatives.assign(lines.begin() + 1, lines.end());
        out.gain = 0;
        out.legal = static_cast<int>(legal_count);
        for (int sq = 0; sq < t_.squares; ++sq) out.pieces += !p.cells[static_cast<std::size_t>(sq)].empty();
        out.solver_moves = n;
        out.themes = mate_motifs(p, out.solution);
        return true;
    }


    static bool no(std::string& reason, const char* why) {
        reason = why;
        return false;
    }

    Probe probe(const vmg::Position& p, const std::vector<uint64_t>& history, int depth,
                std::vector<vmg::Move> excluded = {}) {
        Limits limits;
        limits.max_depth = depth;
        limits.max_nodes = s_.nodes;
        limits.max_seconds = s_.seconds;
        // immer mit Ausschlussliste: dann rechnet die Suche auch bei nur einem Zug bis zur vollen Tiefe
        search_.set_analysis(&excluded);
        const SearchResult r = search_.search(p, limits, history);
        search_.set_analysis(nullptr);
        Probe out;
        out.ok = r.found && (r.depth >= depth || is_mate(r.score));
        out.best = r.best;
        out.score = r.score;
        return out;
    }

    vmg::Position after_line(vmg::Position p, const std::vector<vmg::Move>& line) const {
        for (const vmg::Move& m : line) p = vmg::apply_move(t_.v, p, m);
        return p;
    }

    // Gegner am Zug: haelt der Gewinn des Loesers (mindestens start + gain)?
    // held_: was davon bleibt, wenn der Gegner noch zurueckschlaegt.
    //
    // Zwei Pruefungen, beide muessen den Gewinn zeigen:
    //   1. Rueckschlag (material_after_replies): der Gegner zieht EINEN beliebigen Zug, danach nur noch der Abtausch auf
    //      dessen Zielfeld. So ist "Turm gegen gedeckten Turm" nie ein Gewinn - auch dann nicht, wenn der Loeser das
    //      Material erst mit spaeteren Zuegen (Gabel, Schach ...) zurueckholt: die gehoeren in die Loesung.
    //   2. Gegenangriff: volle Suche `hold_depth` Halbzuege (Standard 5 = 2-3 Zuege) - der Gegner darf drohen,
    //      Schach bieten, sich verteidigen; am Ende steht die Ruhesuche.
    bool holds(const vmg::Position& p, const std::vector<uint64_t>& history, vmg::Color solver, int start) {
        why_ = nullptr;
        // Kalte Suche: die Tabelle der Engine darf keine tieferen Werte aus frueheren Suchen dieser Stellung liefern
        // (die Nachpruefung mit anderem Tabellenstand urteilt sonst anders).
        search_.clear();
        const int now = material(t_, p, solver);
        if (now - start < gain_) return fail_hold("no material");
        const int swap = material_after_replies(t_, p);
        if (swap - start < gain_) return fail_hold("recapture");
        const Probe hold = probe(p, history, s_.hold_depth);
        if (!hold.ok) return fail_hold("timeout");
        if (explain)
            std::fprintf(stderr, "holds: jetzt %+d, Rueckschlag %+d, tief %+d (%d-%d)\n", now - start, swap - start,
                         -hold.score - start, hold.best.from, hold.best.to);
        if (-hold.score - start < gain_) return fail_hold("counterattack");
        held_ = std::min({swap, -hold.score, now}) - start;
        return true;
    }
    bool fail_hold(const char* why) {
        why_ = why;
        return false;
    }
    static Verdict plain_fail(std::string& reason, const char* why) {
        reason = why;
        return Verdict::Fail;
    }
    static Verdict plain_unknown(std::string& reason, const char* why) {
        reason = why;
        return Verdict::Unknown;
    }

    // ---------------------------------------------------------------- Qualitaet (volle Engine mit Stellungsbewertung)
    // Ein Material-Raetsel ist nur gut, wenn
    //   - die Stellung OHNE die Loesung nicht schon gewonnen ist (der zweitbeste Zug bleibt hoechstens `quality_limit`),
    //   - die Loesung auch fuer die volle Engine klar am besten ist,
    //   - der Gegner seine wirklich besten Zuege spielt (nicht nur die materiell besten) und dabei nichts verschenkt.
    // Zweiter, staerkerer Richter: das trainierte Netz des Spiels (--judge-net), sonst die Handbewertung
    std::unique_ptr<NetTables> judge_tables_;
    std::unique_ptr<NetEvaluator> judge_eval_;
    std::unique_ptr<Searcher> judge_search_;
public:
    void use_net(const Model<float>& model) {
        judge_tables_ = std::make_unique<NetTables>(t_, model);
        judge_eval_ = std::make_unique<NetEvaluator>(*judge_tables_);
        judge_search_ = std::make_unique<Searcher>(t_, *judge_eval_, 18, SearchOptions::standard());
    }

private:
    Searcher& referee() { return judge_search_ ? *judge_search_ : hand_; }

    Probe judge(const vmg::Position& p, const std::vector<uint64_t>& history, const std::vector<vmg::Move>& excluded,
                int depth, Searcher* who = nullptr) {
        Searcher& searcher = who ? *who : referee();
        Limits limits;
        limits.max_depth = depth;
        limits.max_nodes = s_.quality_nodes;
        limits.max_seconds = s_.seconds;
        searcher.set_analysis(&excluded);
        const SearchResult r = searcher.search(p, limits, history);
        searcher.set_analysis(nullptr);
        Probe out;
        out.ok = r.found;
        out.best = r.best;
        out.score = r.score;
        return out;
    }

    // Wert eines bestimmten Zugs aus Sicht der ziehenden Seite
    int judge_move(const vmg::Position& p, std::vector<uint64_t> history, const vmg::Move& m) {
        const vmg::Position next = vmg::apply_move(t_.v, p, m);
        const vmg::Status status = vmg::status(t_.v, next);
        if (status == vmg::Status::Checkmate) return kMate - 1;
        if (status != vmg::Status::Ongoing) return 0;
        history.push_back(position_hash(t_, p));
        const Probe r = judge(next, history, {}, s_.quality_depth - 1);
        return r.ok ? -r.score : -kMate;
    }

public:
    // Stellt der stille Zug `m` die gezogene Figur einfach hin (sie ist danach mit Materialgewinn schlagbar)? Antworten
    // auf ein Schach, Schlaege, Schachgebote und einzige Zuege zaehlen nicht.
    bool gives_away(const vmg::Position& p, const vmg::Move& m) const {
        if (vmg::in_check(t_.v, p, p.side)) return false;
        if (m.kind == vmg::Kind::EnPassant || !p.cells[static_cast<std::size_t>(m.to)].empty()) return false;
        if (vmg::legal_moves(t_.v, p).size() == 1) return false;
        const vmg::Position q = vmg::apply_move(t_.v, p, m);
        if (vmg::in_check(t_.v, q, q.side)) return false;
        return exchange_on(t_, q, m.to) - material(t_, q, q.side) > 50;
    }

    // Fuer den Generator in Python (--serve): die besten `multipv` Zuege (Richter), bester zuerst
    // Fuer jede Figur (ausser Koenigen): wie viel aendert sich die Netz-Bewertung, wenn sie fehlt (aus Sicht des Besitzers)?
    // Je Typ [Summe, Anzahl] - daraus mittelt der Generator die Figurenwerte "aus dem Netz".
    std::string removal(const vmg::Position& p) {
        Evaluator& eval = judge_eval_ ? static_cast<Evaluator&>(*judge_eval_) : static_cast<Evaluator&>(hand_eval_);
        std::vector<std::pair<long long, int>> sums(static_cast<std::size_t>(t_.types), {0, 0});
        const int before = eval.evaluate(p);
        for (int sq = 0; sq < t_.squares; ++sq) {
            const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
            if (c.empty() || t_.v.types[static_cast<std::size_t>(c.type)].royal) continue;
            const bool own = c.color == p.side;
            vmg::Position without = p;
            without.cells[static_cast<std::size_t>(sq)] = vmg::Cell{};
            const int after = eval.evaluate(without);
            sums[static_cast<std::size_t>(c.type)].first += own ? before - after : after - before;
            ++sums[static_cast<std::size_t>(c.type)].second;
        }
        std::string out = "{\"types\":[";
        for (int type = 0; type < t_.types; ++type)
            out += (type ? ",[" : "[") + std::to_string(sums[static_cast<std::size_t>(type)].first) + "," +
                   std::to_string(sums[static_cast<std::size_t>(type)].second) + "]";
        return out + "]}";
    }

    std::vector<std::pair<vmg::Move, int>> look(const vmg::Position& p, const std::vector<uint64_t>& history, std::size_t multipv,
                                               int depth, uint64_t nodes, const std::vector<vmg::Move>* only = nullptr) {
        const auto all = vmg::legal_moves(t_.v, p);
        look_position_ = p;
        look_history_ = history;
        look_depth_ = depth;
        look_nodes_ = nodes;
        look_legal_ = all.size();
        look_excluded_.clear();
        if (only)
            for (const vmg::Move& m : all)
                if (std::none_of(only->begin(), only->end(), [&](const vmg::Move& o) { return o.same_as(m); }))
                    look_excluded_.push_back(m);
        referee().clear();
        return more(multipv);
    }

    // Die naechsten `count` besten Zuege der zuletzt angesehenen Stellung, ohne die Merktabelle zu leeren:
    // "look 1" und danach "more 1" rechnen dasselbe wie "look 2" - nur braucht man den zweiten Zug oft gar nicht.
    std::vector<std::pair<vmg::Move, int>> more(std::size_t count) {
        std::vector<std::pair<vmg::Move, int>> out;
        while (out.size() < count && look_excluded_.size() < look_legal_) {
            const SearchResult r = search_without(look_excluded_);
            if (!r.found) break;
            out.push_back({r.best, r.score});
            look_excluded_.push_back(r.best);
        }
        return out;
    }

private:
    SearchResult search_without(std::vector<vmg::Move>& excluded) {
        Limits limits;
        limits.max_depth = look_depth_;
        limits.max_nodes = look_nodes_;
        limits.max_seconds = s_.seconds;
        referee().set_analysis(&excluded);
        const SearchResult r = referee().search(look_position_, limits, look_history_);
        referee().set_analysis(nullptr);
        return r;
    }
    vmg::Position look_position_{}; // Stellung des letzten look/pick (fuer "more")
    std::vector<uint64_t> look_history_;
    std::vector<vmg::Move> look_excluded_;
    std::size_t look_legal_ = 0;
    int look_depth_ = 0;
    uint64_t look_nodes_ = 0;

public:

    // Motive, Start-Elo, Zugzahl usw. fuer eine fertige Loesung (Loeser am Zug in `root`)
    std::string describe(const vmg::Position& root, const std::vector<vmg::Move>& line) {
        Puzzle z;
        z.solution = line;
        z.legal = static_cast<int>(vmg::legal_moves(t_.v, root).size());
        for (int sq = 0; sq < t_.squares; ++sq) z.pieces += !root.cells[static_cast<std::size_t>(sq)].empty();
        z.solver_moves = static_cast<int>(line.size() + 1) / 2;
        const int start = material(t_, root, root.side);
        z.themes = themes(root, line, start);
        z.rating = rating(z);
        z.gain = material_after_replies(t_, after_line(root, line)) - start;
        std::string out = "{\"themes\":[";
        for (std::size_t i = 0; i < z.themes.size(); ++i) out += (i ? ",\"" : "\"") + z.themes[i] + "\"";
        return out + "],\"rating\":" + std::to_string(z.rating) + ",\"gain\":" + std::to_string(z.gain) +
               ",\"legal\":" + std::to_string(z.legal) + ",\"pieces\":" + std::to_string(z.pieces) + "}";
    }

    std::vector<std::pair<vmg::Move, int>> all_moves(const vmg::Position& p, const std::vector<uint64_t>& history, int depth) {
        referee().clear();
        Limits limits;
        limits.max_nodes = 5'000'000;
        limits.max_seconds = s_.seconds;
        auto scored = referee().score_moves(p, depth, history, limits);
        std::stable_sort(scored.begin(), scored.end(), [](const auto& a, const auto& b) { return a.second > b.second; });
        return scored;
    }

    bool good_puzzle(const vmg::Position& root, const std::vector<uint64_t>& root_history, const std::vector<vmg::Move>& line,
                     const std::vector<vmg::Move>& allowed_first, std::string& reason) {
        hand_.clear();
        referee().clear();
        auto bad = [&](const char* why) {
            reason = why;
            return false;
        };
        // 1. Ausgangsstellung: die Loesung ist klar am besten, alles andere gewinnt noch nichts
        std::vector<vmg::Move> solutions = allowed_first;
        solutions.push_back(line.front());
        const Probe best = judge(root, root_history, {}, s_.quality_depth);
        if (!best.ok) return bad("quality: timeout");
        const int mine = best.best.same_as(line.front()) ? best.score : judge_move(root, root_history, line.front());
        if (mine < best.score - 60) return bad("quality: better move");
        if (vmg::legal_moves(t_.v, root).size() > solutions.size()) {
            const Probe other = judge(root, root_history, solutions, s_.quality_depth);
            if (!other.ok) return bad("quality: timeout");
            if (other.score > s_.quality_limit) return bad("quality: already winning");
            const int margin = s_.quality_margin > 0 ? s_.quality_margin : gain_ / 2;
            if (mine - other.score < margin) return bad("quality: not clearly best");
            if (judge_search_) { // beide Richter muessen es so sehen
                const Probe plain_other = judge(root, root_history, solutions, s_.quality_depth, &hand_);
                if (!plain_other.ok) return bad("quality: timeout");
                if (plain_other.score > s_.quality_limit) return bad("quality: already winning");
            }
        }
        // 2. weiter in der Loesung: der Gegner verteidigt sich gut, der Loeser hat jeweils den besten Zug
        vmg::Position p = vmg::apply_move(t_.v, root, line.front());
        std::vector<uint64_t> history = root_history;
        history.push_back(position_hash(t_, root));
        for (std::size_t k = 1; k < line.size(); ++k) {
            const std::vector<vmg::Move> legal = vmg::legal_moves(t_.v, p);
            if (legal.size() > 1) {
                const bool defender = k % 2 == 1;
                if (defender && gives_away(p, line[k])) return bad("quality: defender gives away");
                const Probe top = judge(p, history, {}, s_.quality_depth);
                if (!top.ok) return bad("quality: timeout");
                if (!top.best.same_as(line[k]) && judge_move(p, history, line[k]) < top.score - 60)
                    return bad(defender ? "quality: bad defense" : "quality: better move");
            }
            history.push_back(position_hash(t_, p));
            p = vmg::apply_move(t_.v, p, line[k]);
        }
        return true;
    }

private:
    // Beste Verteidigung der vollen Engine, sofern sie nichts verschenkt; sonst nach Material (und bei Gleichstand die
    // natuerlichste nach Handbewertung).
    bool best_reply(const vmg::Position& p, const std::vector<uint64_t>& history, int depth, vmg::Move& out) {
        {
            referee().clear();
            const Probe top = judge(p, history, {}, s_.quality_depth);
            if (top.ok && !gives_away(p, top.best)) {
                out = top.best;
                return true;
            }
        }
        const std::vector<vmg::Move> legal = vmg::legal_moves(t_.v, p);
        if (legal.empty()) return false;
        if (legal.size() == 1) {
            out = legal.front();
            return true;
        }
        Limits limits;
        limits.max_nodes = s_.nodes;
        limits.max_seconds = s_.seconds;
        const auto scored = search_.score_moves(p, depth, history, limits);
        if (scored.size() != legal.size()) return false; // abgebrochen
        int top = -kMate - 1;
        for (const auto& [move, score] : scored) top = std::max(top, score);
        std::vector<vmg::Move> others;
        int tied = 0;
        for (const auto& [move, score] : scored) {
            if (score >= top - 10) {
                out = move;
                ++tied;
            } else {
                others.push_back(move);
            }
        }
        if (tied == 1) return true;
        Limits quick;
        quick.max_depth = 4;
        quick.max_nodes = 300'000;
        hand_.set_analysis(&others);
        const SearchResult r = hand_.search(p, quick, history);
        hand_.set_analysis(nullptr);
        if (r.found) out = r.best;
        return true;
    }

    bool build_line(const vmg::Position& root, const std::vector<uint64_t>& root_history, const vmg::Move& first,
                    int start, Puzzle& out, std::string& reason) {
        const vmg::Color solver = root.side;
        std::vector<uint64_t> history = root_history;
        history.push_back(position_hash(t_, root));
        vmg::Position p = vmg::apply_move(t_.v, root, first);
        out.solution = {first};
        int moves = 1;
        while (true) {
            // Gegner am Zug
            const vmg::Status status = vmg::status(t_.v, p);
            if (status == vmg::Status::Checkmate) return no(reason, "mate in line");
            if (status != vmg::Status::Ongoing) return no(reason, "game over in line");
            if (holds(p, history, solver, start)) return true;
            if (moves >= s_.max_moves) return no(reason, "too long");
            const int ply = static_cast<int>(out.solution.size());
            vmg::Move reply;
            if (!best_reply(p, history, std::max(2, std::min(4, s_.depth + s_.verify - ply)), reply))
                return no(reason, "timeout");
            out.solution.push_back(reply);
            history.push_back(position_hash(t_, p));
            p = vmg::apply_move(t_.v, p, reply);
            if (vmg::status(t_.v, p) != vmg::Status::Ongoing) return no(reason, "game over in line");

            // Loeser am Zug: wieder genau ein guter Zug
            const int depth = std::max(3, s_.depth + s_.verify - ply - 1);
            const Probe best = probe(p, history, depth);
            if (!best.ok) return no(reason, "timeout");
            if (is_mate(best.score)) return no(reason, "mate in line");
            if (best.score - start < gain_) return no(reason, "defended");
            const Probe second = probe(p, history, depth, {best.best});
            if (!second.ok) return no(reason, "timeout");
            std::vector<uint64_t> next_history = history;
            next_history.push_back(position_hash(t_, p));
            const vmg::Position next = vmg::apply_move(t_.v, p, best.best);
            if (best.score - second.score < margin_ / 2) {
                // Gleichwertige Zuege gehen nur, wenn jeder davon das Raetsel beendet
                if (best.score - second.score > 30) return no(reason, "not unique in line");
                if (vmg::status(t_.v, next) != vmg::Status::Ongoing || !holds(next, next_history, solver, start))
                    return no(reason, "not unique in line");
                std::vector<vmg::Move> excluded = {best.best};
                Probe other = second;
                while (other.ok && best.score - other.score <= 30) {
                    const vmg::Position alt = vmg::apply_move(t_.v, p, other.best);
                    if (out.alternatives.size() >= 2 || vmg::status(t_.v, alt) != vmg::Status::Ongoing ||
                        !holds(alt, next_history, solver, start))
                        return no(reason, "not unique in line");
                    std::vector<vmg::Move> line = out.solution;
                    line.push_back(other.best);
                    out.alternatives.push_back(line);
                    excluded.push_back(other.best);
                    other = probe(p, history, depth, excluded);
                }
                if (!other.ok && excluded.size() < vmg::legal_moves(t_.v, p).size())
                    return no(reason, "timeout");
                out.solution.push_back(best.best);
                return true;
            }
            out.solution.push_back(best.best);
            history = next_history;
            p = next;
            ++moves;
        }
    }

    // ---------------------------------------------------------------- Motive

    bool enemy_at(const vmg::Position& p, int sq, vmg::Color solver) const {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
        return !c.empty() && c.color != solver;
    }
    int worth(const vmg::Position& p, int sq) const {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
        return t_.v.types[static_cast<std::size_t>(c.type)].royal ? kRoyalValue
                                                                   : t_.value[static_cast<std::size_t>(c.type)];
    }
    std::vector<int> attacks(const vmg::Position& p, int from) const {
        std::vector<int> out;
        vmg::attack_squares(t_.v, p, from, out);
        std::sort(out.begin(), out.end());
        out.erase(std::unique(out.begin(), out.end()), out.end());
        return out;
    }
    static bool contains(const std::vector<int>& list, int sq) {
        return std::binary_search(list.begin(), list.end(), sq);
    }

    std::vector<std::string> themes(const vmg::Position& root, const std::vector<vmg::Move>& line, int start) const {
        const vmg::Color solver = root.side;
        const vmg::Color enemy = vmg::other(solver);
        std::vector<vmg::Position> at = {root};
        for (const vmg::Move& m : line) at.push_back(vmg::apply_move(t_.v, at.back(), m));
        const vmg::Move& first = line.front();
        const vmg::Position& p0 = at[0];
        const vmg::Position& p1 = at[1];

        // Schlaege des Loesers: (Halbzug, Feld, Figur von welchem Startfeld)
        struct Capture {
            std::size_t ply;
            int square;
            int origin; // Feld, auf dem die schlagende Figur nach dem ersten Zug stand (-1: unbekannt)
        };
        std::vector<Capture> captures;
        // Wo steht welche Figur des Loesers? Start: Felder nach dem ersten Zug
        std::vector<int> origin_of(static_cast<std::size_t>(t_.squares), -1);
        for (int sq = 0; sq < t_.squares; ++sq)
            if (!p1.cells[static_cast<std::size_t>(sq)].empty() && p1.cells[static_cast<std::size_t>(sq)].color == solver)
                origin_of[static_cast<std::size_t>(sq)] = sq;
        if (enemy_at(p0, first.to, solver)) captures.push_back({0, first.to, first.to});
        for (std::size_t i = 1; i < line.size(); ++i) {
            const vmg::Move& m = line[i];
            if (i % 2 == 0) {
                if (enemy_at(at[i], m.to, solver))
                    captures.push_back({i, m.to, origin_of[static_cast<std::size_t>(m.from)]});
                origin_of[static_cast<std::size_t>(m.to)] = origin_of[static_cast<std::size_t>(m.from)];
                origin_of[static_cast<std::size_t>(m.from)] = -1;
            } else {
                origin_of[static_cast<std::size_t>(m.to)] = -1; // geschlagen
            }
        }
        auto captured_later = [&](int origin, int square, int type) {
            for (const Capture& c : captures) {
                if (c.ply == 0 || c.square != square || (origin >= 0 && c.origin != origin)) continue;
                const vmg::Cell& victim = at[c.ply].cells[static_cast<std::size_t>(square)];
                if (victim.type == type) return true;
            }
            return false;
        };

        std::vector<std::string> found;
        auto add = [&](const char* name) {
            if (std::find(found.begin(), found.end(), name) == found.end()) found.push_back(name);
        };

        const int mover = first.to;
        const int mover_value = t_.value[static_cast<std::size_t>(p1.cells[static_cast<std::size_t>(mover)].type)];
        const std::vector<int> hit = attacks(p1, mover);

        // Gabel: die gezogene Figur greift zwei lohnende Ziele an und holt sich spaeter eines
        int targets = 0;
        bool fork_taken = false;
        for (int sq : hit) {
            if (!enemy_at(p1, sq, solver)) continue;
            const vmg::Cell& c = p1.cells[static_cast<std::size_t>(sq)];
            const bool royal = t_.v.types[static_cast<std::size_t>(c.type)].royal;
            if (royal || worth(p1, sq) > mover_value || !vmg::is_attacked(t_.v, p1, sq, enemy)) {
                ++targets;
                if (!royal && captured_later(mover, sq, c.type)) fork_taken = true;
            }
        }
        if (targets >= 2 && fork_taken) add("fork");

        // Spiess und Fesselung: hinter einem angegriffenen Ziel steht noch eine Figur
        for (int front : hit) {
            if (!enemy_at(p1, front, solver)) continue;
            vmg::Position open = p1;
            open.cells[static_cast<std::size_t>(front)] = vmg::Cell{};
            for (int behind : attacks(open, mover)) {
                if (contains(hit, behind) || !enemy_at(p1, behind, solver)) continue;
                const int front_type = p1.cells[static_cast<std::size_t>(front)].type;
                const int behind_type = p1.cells[static_cast<std::size_t>(behind)].type;
                if (worth(p1, front) > worth(p1, behind) && captured_later(mover, behind, behind_type)) add("skewer");
                if (worth(p1, behind) > worth(p1, front) && captured_later(-1, front, front_type)) add("pin");
            }
        }
        // Fesselung, die schon bestand: geschlagen wird eine Figur, die nicht weg durfte
        for (const Capture& c : captures) {
            if (c.ply == 0) continue;
            const vmg::Position& p = at[c.ply];
            const int value = worth(p, c.square);
            for (int sq = 0; sq < t_.squares && value < kRoyalValue; ++sq) {
                const vmg::Cell& own = p.cells[static_cast<std::size_t>(sq)];
                if (own.empty() || own.color != solver) continue;
                const std::vector<int> before = attacks(p, sq);
                if (!contains(before, c.square)) continue;
                vmg::Position open = p;
                open.cells[static_cast<std::size_t>(c.square)] = vmg::Cell{};
                for (int behind : attacks(open, sq))
                    if (!contains(before, behind) && enemy_at(p, behind, solver) && worth(p, behind) > value) add("pin");
            }
        }

        // Abzug: eine andere Figur greift nach dem ersten Zug neu an (oder gibt Schach)
        int checkers = 0;
        for (int sq = 0; sq < t_.squares; ++sq) {
            const vmg::Cell& own = p1.cells[static_cast<std::size_t>(sq)];
            if (own.empty() || own.color != solver) continue;
            const std::vector<int> after = attacks(p1, sq);
            bool gives_check = false;
            for (int target : after)
                if (enemy_at(p1, target, solver) &&
                    t_.v.types[static_cast<std::size_t>(p1.cells[static_cast<std::size_t>(target)].type)].royal)
                    gives_check = true;
            checkers += gives_check;
            if (sq == mover) continue;
            const std::vector<int> before = attacks(p0, sq);
            for (int target : after) {
                if (contains(before, target) || !enemy_at(p1, target, solver)) continue;
                const int type = p1.cells[static_cast<std::size_t>(target)].type;
                if (t_.v.types[static_cast<std::size_t>(type)].royal || captured_later(sq, target, type))
                    add("discovered");
            }
        }
        const bool check = vmg::in_check(t_.v, p1, enemy);
        if (checkers >= 2) add("double_check");

        // Opfer: der Gegner schlaegt die gerade gezogene Figur, und der Loeser hat
        // danach weniger als am Anfang
        for (std::size_t i = 1; i < line.size(); i += 2)
            if (line[i].to == line[i - 1].to && material(t_, at[i + 1], solver) < start - 50) add("sacrifice");

        // Umwandlung eines Bauern
        for (std::size_t i = 0; i < line.size(); i += 2) {
            const vmg::Cell& piece = at[i].cells[static_cast<std::size_t>(line[i].from)];
            if (line[i].promo >= 0 && line[i].kind != vmg::Kind::Evolve &&
                t_.v.types[static_cast<std::size_t>(piece.type)].pawn)
                add("promotion");
        }
        if (check) add("check");
        else if (!enemy_at(p0, first.to, solver)) add("quiet");
        return found;
    }

    int rating(const Puzzle& z) const {
        const double options = std::clamp(100.0 * std::log2(std::max(z.legal, 1) / 8.0), 0.0, 400.0);
        int r = 650 + 300 * (z.solver_moves - 1) + static_cast<int>(options);
        for (const std::string& theme : z.themes) {
            if (theme == "quiet") r += 150;
            else if (theme == "sacrifice") r += 150;
            else if (theme == "discovered") r += 100;
            else if (theme == "pin" || theme == "skewer") r += 50;
        }
        return r;
    }

    const VariantTables& t_;
    Settings s_;
    MaterialEvaluator material_eval_;
    HandEvaluator hand_eval_;
    Searcher search_;
    Searcher hand_;
    int gain_ = 0;
    int margin_ = 0;
    int held_ = 0;
    const char* why_ = nullptr; // warum holds() verneint hat
    Plain plain_;
    PlainSlow plain_slow_;
    MateSearch mate_;
};

void print_puzzle(const Puzzle& z, const std::vector<vmg::Move>* start) {
    std::string out = "{";
    if (z.mate) out += "\"kind\":\"mate\",";
    if (start) out += "\"start\":" + moves_text(*start) + ",";
    else out += "\"found\":true,";
    out += "\"solution\":" + moves_text(z.solution) + ",\"alternatives\":[";
    for (std::size_t i = 0; i < z.alternatives.size(); ++i) out += (i ? "," : "") + moves_text(z.alternatives[i]);
    out += "],\"gain\":" + std::to_string(z.gain) + ",\"themes\":[";
    for (std::size_t i = 0; i < z.themes.size(); ++i) out += (i ? ",\"" : "\"") + z.themes[i] + "\"";
    out += "],\"legal\":" + std::to_string(z.legal) + ",\"pieces\":" + std::to_string(z.pieces) +
           ",\"solver_moves\":" + std::to_string(z.solver_moves) + ",\"rating\":" + std::to_string(z.rating) + "}";
    std::printf("%s\n", out.c_str());
    std::fflush(stdout);
}

} // namespace

int main(int argc, char** argv) {
    Settings settings;
    int games = 1000000, count = 1000000, analyze = 0;
    double minutes = 0, share = 0.5, play_seconds = 0.05; // play_seconds: Bedenkzeit der Spieler in den Partien
    uint64_t seed = std::random_device{}();
    std::string judge_net;
    bool check = false, values = false, stats = false, trace = false, validate = false, validate_mate = false, serve = false;
    for (int i = 1; i < argc; ++i) {
        const std::string a = argv[i];
        const bool more = i + 1 < argc;
        if (a == "--check") check = true;
        else if (a == "--values") values = true;
        else if (a == "--stats") stats = true;
        else if (a == "--trace") trace = true;
        else if (a == "--games" && more) games = std::atoi(argv[++i]);
        else if (a == "--count" && more) count = std::atoi(argv[++i]);
        else if (a == "--minutes" && more) minutes = std::atof(argv[++i]);
        else if (a == "--seed" && more) seed = std::strtoull(argv[++i], nullptr, 10);
        else if (a == "--depth" && more) settings.depth = std::clamp(std::atoi(argv[++i]), 2, 12);
        else if (a == "--verify" && more) settings.verify = std::clamp(std::atoi(argv[++i]), 0, 6);
        else if (a == "--gain" && more) settings.gain = std::atoi(argv[++i]);
        else if (a == "--max-moves" && more) settings.max_moves = std::clamp(std::atoi(argv[++i]), 1, 8);
        else if (a == "--share" && more) share = std::atof(argv[++i]);
        else if (a == "--play-seconds" && more) play_seconds = std::atof(argv[++i]);
        else if (a == "--validate") validate = true;
        else if (a == "--validate-mate") validate_mate = true;
        else if (a == "--hold-depth" && more) settings.hold_depth = std::clamp(std::atoi(argv[++i]), 1, 9);
        else if (a == "--explain") settings.explain = true;
        else if (a == "--plain-forced" && more) settings.plain_forced = std::clamp(std::atoi(argv[++i]), 1, 9);
        else if (a == "--plain-nodes" && more) settings.plain_nodes = std::strtoull(argv[++i], nullptr, 10);
        else if (a == "--plain-seconds" && more) settings.plain_seconds = std::atof(argv[++i]);
        else if (a == "--slow") settings.plain_slow = true;
        else if (a == "--mates") settings.mates = true;
        else if (a == "--only-mates") settings.mates = settings.only_mates = true;
        else if (a == "--no-mate1") settings.mate1 = false;
        else if (a == "--max-mate" && more) settings.max_mate_in = std::clamp(std::atoi(argv[++i]), 2, 4);
        else if (a == "--plain-unique" && more) settings.plain_unique = std::clamp(std::atoi(argv[++i]), 1, 9);
        else if (a == "--plain-unique-seconds" && more) settings.plain_unique_seconds = std::atof(argv[++i]);
        else if (a == "--plain-unique-floor" && more) settings.plain_unique_floor = std::clamp(std::atoi(argv[++i]), 1, 9);
        else if (a == "--early" && more) settings.early = std::atof(argv[++i]);
        else if (a == "--early-depth" && more) settings.early_depth = std::clamp(std::atoi(argv[++i]), 2, 8);
        else if (a == "--analyze" && more) analyze = std::clamp(std::atoi(argv[++i]), 1, 20);
        else if (a == "--quality-only") settings.quality_only = true;
        else if (a == "--judge-net" && more) judge_net = argv[++i];
        else if (a == "--serve") serve = true;
        else if (a == "--quality-depth" && more) settings.quality_depth = std::clamp(std::atoi(argv[++i]), 3, 16);
        else if (a == "--quality-nodes" && more) settings.quality_nodes = std::strtoull(argv[++i], nullptr, 10);
        else if (a == "--quality-limit" && more) settings.quality_limit = std::atoi(argv[++i]);
        else if (a == "--quality-margin" && more) settings.quality_margin = std::atoi(argv[++i]);
        else if (a == "--nodes" && more) settings.nodes = std::strtoull(argv[++i], nullptr, 10);
        else if (a == "--seconds" && more) settings.seconds = std::atof(argv[++i]);
        else fail("unknown option " + a);
    }

    std::string rules;
    if (!std::getline(std::cin, rules)) fail("no rules");
    vmg::Variant variant;
    std::string error;
    if (!variant_from_text(rules, variant, error)) fail("invalid rules");
    const VariantTables tables(variant);
    Finder finder(tables, settings);
    finder.trace = trace;
    finder.explain = settings.explain;
    Model<float> judge_model;
    if (!judge_net.empty()) {
        if (!judge_model.load(judge_net)) fail("cannot load " + judge_net);
        finder.use_net(judge_model);
    }

    if (values) {
        std::string out = "{\"ok\":true,\"gain\":" + std::to_string(finder.gain()) + ",\"values\":[";
        for (int type = 0; type < tables.types; ++type)
            out += (type ? "," : "") + std::to_string(tables.value[static_cast<std::size_t>(type)]);
        std::printf("%s]}\n", out.c_str());
        return 0;
    }

    // --analyze T: Messhilfe. Je Zeile "history N ..." alle Zuege der letzten Stellung mit der vollen Engine (Handbewertung,
    // Tiefe T), beste zuerst, Wert aus Sicht der Seite am Zug.
    if (analyze > 0) {
        HandEvaluator judge_eval(tables);
        Searcher judge(tables, judge_eval, 20, SearchOptions::standard());
        std::string line;
        while (std::getline(std::cin, line)) {
            vmg::Position position;
            std::vector<uint64_t> history;
            std::vector<vmg::Move> moves;
            if (!replay(tables, line, position, history, moves, error)) {
                std::printf("{\"ok\":false}\n");
                continue;
            }
            Limits limits;
            limits.max_nodes = 60'000'000;
            judge.clear();
            auto scored = judge.score_moves(position, analyze, history, limits);
            std::stable_sort(scored.begin(), scored.end(), [](const auto& a, const auto& b) { return a.second > b.second; });
            std::string out = "{\"ok\":true,\"moves\":[";
            for (std::size_t i = 0; i < scored.size(); ++i)
                out += (i ? ",[" : "[") + std::to_string(scored[i].first.from) + "," + std::to_string(scored[i].first.to) + "," +
                       std::to_string(scored[i].second) + "]";
            std::printf("%s]}\n", out.c_str());
            std::fflush(stdout);
        }
        return 0;
    }

    // --serve: Analyse-Server fuer den Generator (vargen.py). Befehle je Zeile, Antworten je eine JSON-Zeile:
    //   pos N <N Zuege>                     Stellung: Felder, Seite, Schach, Status, legale Zuege
    //   look K T KNOTEN N <N Zuege>         beste K Zuege (Tiefe T / Knotengrenze), Wert aus Sicht der Seite am Zug
    //   more K                              die naechsten K Zuege zum letzten look/pick
    //   all T N <N Zuege>                   alle Zuege mit Tiefe T bewertet
    // Matt: +-(30000 - Zuege bis zum Matt).
    if (serve) {
        auto move_json = [](const vmg::Move& m) {
            return std::to_string(m.from) + "," + std::to_string(m.to) + "," + std::to_string(m.promo) + "," +
                   std::to_string(static_cast<int>(m.kind));
        };
        auto scored_json = [&](const std::vector<std::pair<vmg::Move, int>>& scored) {
            std::string out = "{\"moves\":[";
            for (std::size_t i = 0; i < scored.size(); ++i) {
                int value = scored[i].second;
                if (is_mate(value)) value = (value > 0 ? 1 : -1) * (30000 - (kMate - std::abs(value) + 1) / 2);
                out += (i ? ",[" : "[") + move_json(scored[i].first) + "," + std::to_string(value) + "]";
            }
            return out + "]}";
        };
        std::string line;
        while (std::getline(std::cin, line)) {
            std::istringstream in(line);
            std::string command;
            std::size_t multipv = 1;
            int depth = 64, count = 0;
            uint64_t nodes = 0;
            in >> command;
            if (command == "more") { // ohne Stellung: es gilt die des letzten look/pick
                in >> multipv;
                std::printf("%s\n", scored_json(finder.more(multipv)).c_str());
                std::fflush(stdout);
                continue;
            }
            if (command == "look") in >> multipv >> depth >> nodes;
            else if (command == "all") in >> depth;
            std::size_t tail = 0; // describe: die letzten `tail` Zuege sind die Loesung
            if (command == "describe") in >> tail;
            std::vector<vmg::Move> picked; // pick T KNOTEN M <M Zuege>: nur diese Zuege bewerten
            if (command == "pick") {
                std::size_t n = 0;
                in >> depth >> nodes >> n;
                for (std::size_t i = 0; in && i < n; ++i) {
                    int from = 0, to = 0, promo = 0, kind = 0;
                    in >> from >> to >> promo >> kind;
                    vmg::Move m{};
                    m.from = static_cast<decltype(m.from)>(from);
                    m.to = static_cast<decltype(m.to)>(to);
                    m.promo = static_cast<decltype(m.promo)>(promo);
                    m.kind = static_cast<decltype(m.kind)>(kind);
                    picked.push_back(m);
                }
            }
            in >> count;
            vmg::Position position = vmg::start_position(tables.v);
            vmg::Position root = position;
            std::vector<vmg::Move> solution;
            std::vector<uint64_t> history;
            bool good = static_cast<bool>(in);
            for (int i = 0; good && i < count; ++i) {
                if (static_cast<std::size_t>(count - i) == tail) root = position;
                int from = 0, to = 0, promo = 0, kind = 0;
                good = static_cast<bool>(in >> from >> to >> promo >> kind);
                bool found = false;
                if (good)
                    for (const vmg::Move& m : vmg::legal_moves(tables.v, position))
                        if (m.from == from && m.to == to && m.promo == promo && static_cast<int>(m.kind) == kind) {
                            history.push_back(position_hash(tables, position));
                            if (static_cast<std::size_t>(count - i) <= tail) solution.push_back(m);
                            position = vmg::apply_move(tables.v, position, m);
                            found = true;
                            break;
                        }
                good = good && found;
            }
            std::string out;
            if (!good || (command == "describe" && (solution.empty() || tail > static_cast<std::size_t>(count)))) {
                out = "{\"error\":\"bad command\"}";
            } else if (command == "describe") {
                out = finder.describe(root, solution);
            } else if (command == "removal") {
                out = finder.removal(position);
            } else if (command == "pick") {
                out = scored_json(finder.look(position, history, picked.size(), depth, nodes, &picked));
            } else if (command == "look") {
                out = scored_json(finder.look(position, history, multipv, depth, nodes));
            } else if (command == "all") {
                out = scored_json(finder.all_moves(position, history, depth));
            } else {
                const bool ongoing = vmg::status(tables.v, position) == vmg::Status::Ongoing;
                out = "{\"side\":" + std::to_string(static_cast<int>(position.side)) + ",\"check\":" +
                      (vmg::in_check(tables.v, position, position.side) ? "true" : "false") + ",\"ongoing\":" +
                      (ongoing ? "true" : "false") + ",\"cells\":[";
                for (int sq = 0; sq < tables.squares; ++sq) {
                    const vmg::Cell& c = position.cells[static_cast<std::size_t>(sq)];
                    out += (sq ? "," : "") + (c.empty() ? std::string("0")
                                                        : "[" + std::to_string(c.type) + "," +
                                                              std::to_string(static_cast<int>(c.color)) + "]");
                }
                out += "],\"legal\":[";
                if (ongoing) {
                    bool first = true;
                    for (const vmg::Move& m : vmg::legal_moves(tables.v, position)) {
                        out += (first ? "[" : ",[") + move_json(m) + "]";
                        first = false;
                    }
                }
                out += "]}";
            }
            std::printf("%s\n", out.c_str());
            std::fflush(stdout);
        }
        return 0;
    }

    if (check) {
        std::string line;
        while (std::getline(std::cin, line)) {
            vmg::Position position;
            std::vector<uint64_t> history;
            std::vector<vmg::Move> moves;
            if (!replay(tables, line, position, history, moves, error)) {
                std::printf("{\"found\":false,\"reason\":\"%s\"}\n", error.c_str());
                std::fflush(stdout);
                continue;
            }
            Puzzle puzzle;
            std::string reason;
            if (vmg::status(tables.v, position) == vmg::Status::Ongoing && finder.find(position, history, puzzle, reason))
                print_puzzle(puzzle, nullptr);
            else
                std::printf("{\"found\":false,\"reason\":\"%s\"}\n", reason.empty() ? "game over" : reason.c_str());
            std::fflush(stdout);
        }
        return 0;
    }


    // --validate-mate: Matt-Raetsel nachpruefen. Zeilen wie bei --validate ("history T ... line K [unique 1] [allow A ...]"),
    // K = 2n-1 Halbzuege. Antwort {"ok":true} oder {"ok":false,"unknown":b,"reason":".."}:
    // jeder Zug erlaubt, die Loesung endet im Matt, schon der erste Zug erzwingt Matt in n gegen JEDE Verteidigung,
    // und (unique) kein anderer erster Zug erzwingt Matt in hoechstens n.
    if (validate_mate) {
        MateSearch mate(tables, 60'000'000, 120);
        std::string line;
        while (std::getline(std::cin, line)) {
            std::istringstream in(line);
            std::string word;
            int total = 0, k = 0, unique = 0, allow = 0;
            std::vector<int> numbers, allowed_numbers;
            bool good = (in >> word >> total) && word == "history" && total > 0 && total <= kMaxHistory;
            for (int i = 0; good && i < total * 4; ++i) {
                int n = 0;
                good = static_cast<bool>(in >> n);
                numbers.push_back(n);
            }
            good = good && (in >> word >> k) && word == "line" && k >= 1 && k <= total && k % 2 == 1;
            while (good && (in >> word)) {
                if (word == "unique") {
                    good = static_cast<bool>(in >> unique);
                } else if (word == "allow") {
                    good = static_cast<bool>(in >> allow) && allow >= 0 && allow <= 16;
                    for (int i = 0; good && i < allow * 4; ++i) {
                        int n = 0;
                        good = static_cast<bool>(in >> n);
                        allowed_numbers.push_back(n);
                    }
                } else {
                    good = false;
                }
            }
            vmg::Position position = vmg::start_position(tables.v);
            vmg::Position root = position;
            std::vector<vmg::Position> at;
            std::vector<vmg::Move> solution;
            std::string reason = "bad line";
            for (int i = 0; good && i < total; ++i) {
                if (i == total - k) root = position;
                if (i >= total - k) at.push_back(position);
                bool found = false;
                for (const vmg::Move& m : vmg::legal_moves(tables.v, position)) {
                    const std::size_t j = static_cast<std::size_t>(i) * 4;
                    if (m.from == numbers[j] && m.to == numbers[j + 1] && m.promo == numbers[j + 2] &&
                        static_cast<int>(m.kind) == numbers[j + 3]) {
                        if (i >= total - k) solution.push_back(m);
                        position = vmg::apply_move(tables.v, position, m);
                        found = true;
                        break;
                    }
                }
                if (!found) {
                    good = false;
                    reason = "illegal move";
                }
            }
            bool unknown = false;
            if (good && vmg::status(tables.v, position) != vmg::Status::Checkmate) {
                good = false;
                reason = "line does not end in mate";
            }
            if (good) {
                const int n = (k + 1) / 2;
                mate.begin();
                const vmg::Position after = vmg::apply_move(tables.v, root, solution.front());
                const bool forced = mate.lost(after, n - 1);
                if (mate.aborted()) {
                    good = false;
                    unknown = true;
                    reason = "mate: forced mate too big";
                } else if (!forced) {
                    good = false;
                    reason = "mate: not forced";
                } else if (unique) {
                    std::vector<vmg::Move> allowed_first;
                    for (int a = 0; a < allow; ++a) {
                        const std::size_t j = static_cast<std::size_t>(a) * 4;
                        for (const vmg::Move& m : vmg::legal_moves(tables.v, root))
                            if (m.from == allowed_numbers[j] && m.to == allowed_numbers[j + 1] &&
                                m.promo == allowed_numbers[j + 2] && static_cast<int>(m.kind) == allowed_numbers[j + 3])
                                allowed_first.push_back(m);
                    }
                    for (const vmg::Move& m : vmg::legal_moves(tables.v, root)) {
                        bool skip = m.same_as(solution.front());
                        for (const vmg::Move& a : allowed_first) skip = skip || a.same_as(m);
                        if (skip) continue;
                        mate.begin();
                        const bool other = mate.lost(vmg::apply_move(tables.v, root, m), n - 1);
                        if (mate.aborted()) {
                            good = false;
                            unknown = true;
                            reason = "mate: uniqueness too big";
                            break;
                        }
                        if (other) {
                            good = false;
                            reason = "mate: not unique";
                            break;
                        }
                    }
                }
            }
            if (good) {
                std::string motifs;
                for (const std::string& name : finder.mate_motifs(root, solution)) motifs += (motifs.empty() ? "\"" : ",\"") + name + "\"";
                std::printf("{\"ok\":true,\"themes\":[%s]}\n", motifs.c_str());
            } else {
                std::printf("{\"ok\":false,\"unknown\":%s,\"reason\":\"%s\"}\n", unknown ? "true" : "false", reason.c_str());
            }
            std::fflush(stdout);
        }
        return 0;
    }

    // --validate: fertige Loesungen nachpruefen. Je Zeile "history T <T Zuege> line K": die letzten K der T Zuege
    // sind die Loesung (Loeser am Zug beim ersten davon). Antwort {"ok":true,"held":cp} oder {"ok":false,"reason":".."}:
    // bleibt der Gewinn nach Rueckschlag, Gegenschach und Gegenangriff (siehe Finder::holds)?
    if (validate) {
        std::string line;
        while (std::getline(std::cin, line)) {
            std::istringstream in(line);
            std::string word;
            int total = 0, k = 0, unique = 0, allow = 0;
            std::vector<int> numbers, allowed_numbers;
            bool good = (in >> word >> total) && word == "history" && total > 0 && total <= kMaxHistory;
            for (int i = 0; good && i < total * 4; ++i) {
                int n = 0;
                good = static_cast<bool>(in >> n);
                numbers.push_back(n);
            }
            good = good && (in >> word >> k) && word == "line" && k >= 1 && k <= total;
            while (good && (in >> word)) { // optional: unique U, allow A <A Zuege>
                if (word == "unique") {
                    good = static_cast<bool>(in >> unique);
                } else if (word == "allow") {
                    good = static_cast<bool>(in >> allow) && allow >= 0 && allow <= 16;
                    for (int i = 0; good && i < allow * 4; ++i) {
                        int n = 0;
                        good = static_cast<bool>(in >> n);
                        allowed_numbers.push_back(n);
                    }
                } else {
                    good = false;
                }
            }
            vmg::Position position = vmg::start_position(tables.v);
            vmg::Position root = position;
            std::vector<uint64_t> history;
            std::vector<vmg::Move> solution;
            int start = 0;
            vmg::Color solver = position.side;
            std::string reason = "bad line";
            for (int i = 0; good && i < total; ++i) {
                if (i == total - k) {
                    root = position;
                    solver = position.side;
                    start = material(tables, position, solver);
                }
                bool found = false;
                for (const vmg::Move& m : vmg::legal_moves(tables.v, position)) {
                    const std::size_t j = static_cast<std::size_t>(i) * 4;
                    if (m.from == numbers[j] && m.to == numbers[j + 1] && m.promo == numbers[j + 2] &&
                        static_cast<int>(m.kind) == numbers[j + 3]) {
                        history.push_back(position_hash(tables, position));
                        if (i >= total - k) solution.push_back(m);
                        position = vmg::apply_move(tables.v, position, m);
                        found = true;
                        break;
                    }
                }
                if (!found) {
                    good = false;
                    reason = "illegal move";
                }
            }
            std::vector<vmg::Move> allowed_first;
            for (int a = 0; good && a < allow; ++a) {
                const std::size_t j = static_cast<std::size_t>(a) * 4;
                for (const vmg::Move& m : vmg::legal_moves(tables.v, root))
                    if (m.from == allowed_numbers[j] && m.to == allowed_numbers[j + 1] && m.promo == allowed_numbers[j + 2] &&
                        static_cast<int>(m.kind) == allowed_numbers[j + 3])
                        allowed_first.push_back(m);
            }
            int held = 0;
            // Stellungen vor der Loesung (fuer die Qualitaetspruefung)
            const std::vector<uint64_t> root_history(
                history.begin(), history.begin() + static_cast<std::ptrdiff_t>(good ? total - k : 0));
            if (good && !finder.good_puzzle(root, root_history, solution, allowed_first, reason)) {
                std::printf("{\"ok\":false,\"unknown\":false,\"reason\":\"%s\"}\n", reason.c_str());
            } else if (good && settings.quality_only) {
                std::printf("{\"ok\":true,\"held\":0}\n");
            } else if (good && finder.banked(position, history, solver, start, reason, held)) {
                const Verdict v = finder.plain_check(root, solution, unique != 0, allowed_first, reason);
                if (v == Verdict::Ok) {
                    std::printf("{\"ok\":true,\"held\":%d}\n", held);
                } else {
                    std::printf("{\"ok\":false,\"unknown\":%s,\"reason\":\"%s\"}\n", v == Verdict::Unknown ? "true" : "false",
                                reason.c_str());
                }
            } else {
                std::printf("{\"ok\":false,\"unknown\":false,\"reason\":\"%s\"}\n", reason.c_str());
            }
            std::fflush(stdout);
        }
        return 0;
    }

    // Ausgeglichene Partien der Engine; in jeder Stellung macht der Gegner probehalber einen Fehler - ob der eine
    // Taktik erlaubt, prueft `find`. So ist die Stellung vor dem Raetsel nie schon entschieden.
    std::mt19937_64 rng(seed);
    HandEvaluator hand(tables);
    Searcher player(tables, hand, 17, SearchOptions::standard());
    constexpr int kDecided = 220;  // ab diesem Vorsprung (Handbewertung) ist die Partie entschieden: neue beginnen
    constexpr int kMistakes = 6;   // so viele Fehler werden je Stellung ausprobiert
    // Schon vorhandene Raetsel (je Zeile "history N ..."): diese Stellungen nicht noch einmal suchen,
    // auch nicht ueber eine andere Zugfolge
    std::unordered_set<uint64_t> seen;
    {
        std::string line;
        while (std::getline(std::cin, line)) {
            vmg::Position known;
            std::vector<uint64_t> known_history;
            std::vector<vmg::Move> known_moves;
            if (!line.empty() && replay(tables, line, known, known_history, known_moves, error))
                seen.insert(position_hash(tables, known));
        }
    }
    std::map<std::string, std::pair<int, double>> reasons;
    const auto started = std::chrono::steady_clock::now();
    auto out_of_time = [&] {
        return minutes > 0 &&
               std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count() > minutes * 60;
    };
    int found = 0;
    for (int game = 0; game < games && found < count && !out_of_time(); ++game) {
        vmg::Position p = vmg::start_position(tables.v);
        std::vector<uint64_t> history;
        std::vector<vmg::Move> moves;
        const int opening = 2 + static_cast<int>(rng() % 5);
        bool alive = true;
        for (int i = 0; i < opening && alive; ++i) {
            const std::vector<vmg::Move> legal = vmg::legal_moves(tables.v, p);
            if (legal.empty()) {
                alive = false;
                break;
            }
            const vmg::Move m = legal[rng() % legal.size()];
            history.push_back(position_hash(tables, p));
            moves.push_back(m);
            p = vmg::apply_move(tables.v, p, m);
        }
        std::size_t quiet_until = 0;
        for (int ply = 0; alive && ply < 200 && found < count && !out_of_time(); ++ply) {
            if (vmg::status(tables.v, p) != vmg::Status::Ongoing) break;
            Limits limits;
            limits.max_seconds = std::max(0.5, play_seconds);
            limits.max_nodes = 150'000;
            const auto scored = player.score_moves(p, tables.squares > 100 ? 3 : 4, history, limits);
            if (scored.empty()) break;
            int top = scored.front().second;
            for (const auto& entry : scored) top = std::max(top, entry.second);
            if (std::abs(top) > kDecided) break;
            std::vector<vmg::Move> good; // Zugwahl mit etwas Abwechslung
            for (const auto& [m, score] : scored)
                if (score >= top - 35) good.push_back(m);
            const vmg::Move next = good[rng() % good.size()];
            if (moves.size() >= 6 && moves.size() >= quiet_until &&
                std::uniform_real_distribution<double>(0, 1)(rng) < share) {
                // Fehler = Zuege, nach denen die Engine selbst einen Verlust sieht (nur dort kann eine Taktik stecken)
                std::vector<vmg::Move> mistakes;
                for (const auto& [m, score] : scored)
                    if (score <= top - finder.gain() / 2) mistakes.push_back(m);
                std::shuffle(mistakes.begin(), mistakes.end(), rng);
                int tried = 0;
                for (const vmg::Move& m : mistakes) {
                    // offensichtliche ("obvious") kosten nichts und zaehlen nicht mit
                    if (tried >= kMistakes || found >= count || out_of_time()) break;
                    if (finder.gives_away(p, m)) continue; // blosses Hinstellen ist keine Taktik
                    const vmg::Position q = vmg::apply_move(tables.v, p, m);
                    if (vmg::status(tables.v, q) != vmg::Status::Ongoing || !seen.insert(position_hash(tables, q)).second)
                        continue;
                    ++tried;
                    std::vector<uint64_t> line_history = history;
                    line_history.push_back(position_hash(tables, p));
                    std::vector<vmg::Move> line_moves = moves;
                    line_moves.push_back(m);
                    Puzzle puzzle;
                    std::string reason;
                    const auto before = std::chrono::steady_clock::now();
                    const bool hit = finder.find(q, line_history, puzzle, reason);
                    if (hit) {
                        print_puzzle(puzzle, &line_moves);
                        std::fflush(stdout);
                        ++found;
                        quiet_until = moves.size() + 4;
                        reason = "found";
                    }
                    if (trace && finder.trace_main > -99999)
                        std::fprintf(stderr, "TRACE %d %d %s\n", finder.trace_mid, finder.trace_main, reason.c_str());
                    if (stats) {
                        auto& [n, seconds] = reasons[reason];
                        ++n;
                        seconds += std::chrono::duration<double>(std::chrono::steady_clock::now() - before).count();
                    }
                    if (reason == "obvious") --tried;
                    if (hit) break;
                }
            }
            history.push_back(position_hash(tables, p));
            moves.push_back(next);
            p = vmg::apply_move(tables.v, p, next);
            if (p.halfmove >= 100) break;
        }
    }
    if (stats) // je Grund: wie oft, wie viele Sekunden
        for (const auto& [reason, entry] : reasons)
            std::fprintf(stderr, "%-20s %6d  %8.1f s\n", reason.c_str(), entry.first, entry.second);
    return 0;
}
