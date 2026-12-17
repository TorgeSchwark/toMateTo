#pragma once
#include <cstdint>
#include <vector>

#include "variant.h"

namespace vmg {

Position start_position(const Variant& v);

// Liegt `sq` im Sperrfeld einer anderen Figur (als `mover` und `ignored`)?
// Sperr- und Abwehrfelder wirken nur auf LEERE Felder - ob `sq` leer ist, prueft
// der Aufrufer.
bool is_blocked(const Variant& v, const Position& p, int sq, int mover, int ignored = -1);
// Die Felder, die die Figur auf `from` gerade sperrt (nur Brettfelder).
void blocked_by(const Variant& v, const Position& p, int from, std::vector<int>& out);
// Wehrt eine Figur, die NICHT zu `side` gehoert, `sq` ab?
bool is_warded(const Variant& v, const Position& p, int sq, Color side, int mover, int ignored = -1);
// Gesperrt oder gegnerisch abgewehrt: ein leeres Feld ist dann fuer `side` zu.
bool is_closed(const Variant& v, const Position& p, int sq, Color side, int mover, int ignored = -1);

// Die Abwehrfelder der Figur auf `from`.
void warded_by(const Variant& v, const Position& p, int from, std::vector<int>& out);

// Sperr- und Abwehrfelder einer ganzen Stellung, einmal ausgerechnet: je Feld,
// wie viele Figuren es sperren und wie viele Figuren jeder Farbe es abwehren.
// Wer fuer viele Felder fragt (alle Zuege einer Stellung), muss dann nicht fuer
// jedes Feld die Figuren mit Zonen absuchen. Die Antworten sind genau die von
// is_blocked / is_warded / is_closed - aber nur fuer die Stellung von build().
struct Zones {
    bool active = false; // nach build(): die Variante hat Sperr- oder Abwehrfelder
    void build(const Variant& v, const Position& p);
    bool blocked(const Variant& v, const Position& p, int sq, int mover, int ignored = -1) const;
    bool warded(const Variant& v, const Position& p, int sq, Color side, int mover, int ignored = -1) const;
    bool closed(const Variant& v, const Position& p, int sq, Color side, int mover, int ignored = -1) const {
        // die meisten Felder sperrt und wehrt niemand ab: dann ohne Aufruf fertig
        const auto at = static_cast<std::size_t>(sq);
        if (!active || !(blocks_[at] | wards_[side == WHITE ? BLACK : WHITE][at])) return false;
        return blocked(v, p, sq, mover, ignored) || warded(v, p, sq, side, mover, ignored);
    }

  private:
    // nur die ersten width*height Eintraege gelten (build() setzt nur sie)
    std::array<uint16_t, kMaxSquares> blocks_;   // so viele Figuren sperren das Feld
    std::array<uint16_t, kMaxSquares> wards_[2]; // so viele Figuren dieser Farbe wehren es ab
};

// Ist `sq` von einer Figur der Farbe `by` bedroht (also dort schlagbar)?
bool is_attacked(const Variant& v, const Position& p, int sq, Color by);
// Dasselbe mit den Zonen dieser Stellung
bool is_attacked(const Variant& v, const Position& p, int sq, Color by, const Zones& zones);
// Steht irgendein Koenig der Farbe `c` im Schach?
bool in_check(const Variant& v, const Position& p, Color c);
// Alle Felder, auf denen die Figur auf `from` in dieser Stellung schlagen
// kann - auch leere und von eigenen Figuren besetzte (gedeckte). Gleiten
// endet beim ersten besetzten Feld. Unabhaengig davon, wer am Zug ist; ob
// der Zug den eigenen Koenig entbloesst, spielt keine Rolle.
// Mit own_pieces_block = false halten eigene Figuren die Linien nicht auf,
// nur gegnerische: die "Schlaglinien" fuer die rote Anzeige auf der Website
// (wo die Figur von hier aus grundsaetzlich schlagen kann).
void attack_squares(const Variant& v, const Position& p, int from, std::vector<int>& out,
                    bool own_pieces_block = true);
void attack_squares(const Variant& v, const Position& p, int from, std::vector<int>& out, bool own_pieces_block,
                    const Zones& zones);

// Pseudo-legale Zuege der Figur auf `from` (ihre Farbe muss am Zug sein);
// "pseudo" = der eigene Koenig darf danach noch im Schach stehen.
void pseudo_moves(const Variant& v, const Position& p, int from, std::vector<Move>& out);
// Dasselbe mit den Zonen dieser Stellung (fuer alle Figuren nur einmal ausrechnen).
// Mit noisy_only fehlen Zuege, die sicher ruhig sind: ohne Schlag und ohne
// Verwandlung, Evolution und Rochade. Alle anderen kommen in derselben
// Reihenfolge wie sonst.
void pseudo_moves(const Variant& v, const Position& p, int from, std::vector<Move>& out, const Zones& zones,
                  bool noisy_only = false);
void legal_moves_from(const Variant& v, const Position& p, int from, std::vector<Move>& out);
std::vector<Move> legal_moves(const Variant& v, const Position& p);

Position apply_move(const Variant& v, const Position& p, const Move& m);

enum class Status { Ongoing, Checkmate, Stalemate, NoPieces };
Status status(const Variant& v, const Position& p);

uint64_t perft(const Variant& v, const Position& p, int depth);

} // namespace vmg
