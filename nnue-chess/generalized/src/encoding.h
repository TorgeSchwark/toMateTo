#pragma once
// Was das generalisierte NNUE von einer Stellung sieht. Nichts davon haengt an
// einer Figuren-Nummer: eine Figur wird NUR durch ihre Regeln beschrieben,
// deshalb funktionieren auch Figuren, die im Training nie vorkamen.
//
//  * Typ-Beschreibung (je Figurentyp): Gleitweiten je Richtung, Sprungfelder,
//    Sonderregeln, Beweglichkeit auf dem leeren Brett, Brettgroesse.
//  * Feld-Beschreibung (je Typ und Feld): Lage aus Sicht des Besitzers und
//    wie beweglich die Figur genau dort ist.
//  * Koenigs-Beschreibung (je Typ und Abstand): Lage zum gegnerischen und zum
//    eigenen Koenig, und ob die Figur dieses Feld direkt angreifen koennte.
//
// "Sicht des Besitzers": +y ist die eigene Zugrichtung, fuer Schwarz also
// gespiegelt. Damit lernt das Netz jede Regel nur einmal, unabhaengig von der
// Farbe.

#include <array>
#include <cstdint>
#include <vector>

#include "movegen.h"
#include "variant.h"

namespace gnn {

constexpr int kTypeDimBase = 163; // Zugweise (aeltere Netzdateien haben nur diese)
constexpr int kExtensionDim = 12; // erweiterte Regeln: Verwandlung, Sperr-/Abwehrfelder, Eigene schlagen
constexpr int kTypeDim = kTypeDimBase + kExtensionDim;
constexpr int kSquareDim = 12;
constexpr int kRelDim = 11;
constexpr int kGlobalDim = 6;

constexpr int kEnemyKing = 0, kOwnKing = 1; // Art der Koenigs-Beziehung

// Alles, was sich pro Variante einmal berechnen laesst.
struct VariantTables {
    vmg::Variant v;
    int width = 0, height = 0, types = 0, squares = 0;
    int offsets = 0; // (2W-1)*(2H-1) moegliche Abstaende

    std::vector<std::array<float, kTypeDim>> type_desc;
    // Beweglichkeit auf dem leeren Brett, [typ * squares + feld] (Besitzer-Sicht)
    std::vector<float> mobility_move, mobility_capture;
    std::vector<float> average_mobility; // je Typ

    // Handgeschriebene Bewertung aus den Regeln (Lehrer und Vergleichsgegner):
    std::vector<int> value;  // Materialwert je Typ in Centibauern
    std::vector<int> square_bonus; // [typ * squares + feld]
    // Wert + Lagebonus je [(farbe * types + typ) * squares + Brettfeld] - die
    // Bewertung nach Regeln muss dann nur noch nachschlagen
    std::vector<int> piece_score;
    uint32_t moved_mask = 0; // Bit je Typ: moved_matters()

    // extended = false: Werte wie frueher, ohne erweiterte Regeln (nur zum
    // Vergleichen in match --other-values plain)
    explicit VariantTables(const vmg::Variant& variant, bool extended = true);
    bool shelter = false; // Koenig in einer Sperrzone zaehlt als geschuetzt
    // Sperr-/Abwehrfelder in der Handbewertung (nur rules_eval, nie der Vorgabewert
    // der Netze). wall_mobility: Centibauern je Zug, den die eigenen Figuren
    // mehr haben als die gegnerischen - Sperr- und Abwehrfelder nehmen genau
    // diese Zuege weg, die Zugerzeugung kennt sie. In Spielen mit solchen Feldern
    // gemessen (120 Partien je Wert, 100 ms je Zug, gegen die Bewertung ohne):
    // 4: +67 Elo, 8: +95, 12: +114, 16: +86 - gewaehlt 10. wall_protect: Anteil
    // des Werts (Prozent), den eine auf gesperrtem Feld stehende Figur zusaetzlich
    // gilt. Gemessen -47 Elo, deshalb aus. 0 = aus. Ohne solche Felder aendert
    // sich nichts.
    int wall_mobility = 10;
    int wall_protect = 0;
    // Abwehr-Figur: Centibauern je leerem Abwehrfeld und je gegnerischer Gleitfigur (Gleiter, die die Abwehr aufhaelt)
    // Gemessen (120 Partien, 10x10, zusaetzlich zur Beweglichkeit): 2: +50, 5: +89, 10: +95, 20: +35, 40: -70 Elo - gewaehlt 10.
    int wall_ward = 10;

    void apply_extended_rules();
    // "schon gezogen" zaehlt nur, wo es Regeln aendert.
    bool moved_matters(int type) const;
    int offset_index(int dx, int dy) const { return (dy + height - 1) * (2 * width - 1) + (dx + width - 1); }
    void square_features(int type, int view_square, bool moved, float* out) const;
    void relation_features(int type, int dx, int dy, int relation, float* out) const;
    // Kann `type` vom Ursprung aus auf dem leeren Brett nach (dx, dy) ziehen/schlagen?
    bool reaches(int type, int dx, int dy, bool capture) const;
};

// Eine Figur, so wie das Netz sie sieht.
struct PieceFeature {
    uint8_t side;        // 0 = Seite am Zug, 1 = Gegner
    uint8_t type;
    uint16_t square;     // aus Sicht des Besitzers (bis 20x20)
    uint8_t moved;       // nur gesetzt, wenn es Regeln aendert
    int16_t enemy_king;  // Abstands-Index zum naechsten gegnerischen Koenig, -1 = keiner
    int16_t own_king;    // dasselbe zum eigenen Koenig (nicht fuer den Koenig selbst)
};

void extract_features(const VariantTables& t, const vmg::Position& p, std::vector<PieceFeature>& out,
                      float* globals);

// Koenigsfelder je Farbe, so wie extract_features sie braucht
struct RoyalSquares {
    int square[2][vmg::kMaxRoyalsPerSide * 4];
    int count[2] = {0, 0};
};
// Die eine Figur auf `sq` wie in extract_features, nur dass side ihre FARBE ist
PieceFeature piece_feature(const VariantTables& t, const vmg::Cell& c, int sq, const RoyalSquares& royals);

// Handgeschriebene Bewertung aus Sicht der Seite am Zug (Centibauern). Das ist
// auch der Vorgabewert der Netze ("residual") - sie darf sich nie aendern,
// sonst passen die trainierten Netze nicht mehr.
int handcrafted_eval(const VariantTables& t, const vmg::Position& p);
// Die Bewertung des Computers ohne Netz: handcrafted_eval und dazu, was die
// Sperr- und Abwehrfelder in genau dieser Stellung bewirken (Beweglichkeit,
// geschuetzte Figuren). Ohne solche Felder dasselbe wie handcrafted_eval.
int rules_eval(const VariantTables& t, const vmg::Position& p);

} // namespace gnn
