#pragma once
// Beschreibung einer beliebigen Schach-Variante: Brettgroesse, Figurentypen
// mit ihren Zugregeln und die Startaufstellung. Alles, was movegen.cpp
// braucht - nichts davon ist auf Standardschach festgelegt.
//
// Koordinaten: x = Linie 0..width-1 (aus Sicht von Weiss von links),
// y = Reihe 0..height-1 (0 = Grundreihe von Weiss). Feldindex = y*width + x.
// Zugregeln gelten aus Sicht der ziehenden Figur (+y = vorwaerts) und werden
// fuer Schwarz in y gespiegelt; die Startfelder von Schwarz ebenso.

#include <array>
#include <bitset>
#include <cstdint>
#include <string>
#include <vector>

namespace vmg {

constexpr int kMinSize = 3;
constexpr int kMaxSize = 20;
constexpr int kMaxSquares = kMaxSize * kMaxSize;
constexpr int kMaxTypes = 20;
constexpr int kMaxRoyalsPerSide = 4;
constexpr int kLutWidth = 2 * kMaxSize - 1; // Versatz -19..19 je Achse

enum Color : uint8_t { WHITE = 0, BLACK = 1 };

inline Color other(Color c) { return c == WHITE ? BLACK : WHITE; }

// Richtungen aus Sicht der ziehenden Figur: N, NO, O, SO, S, SW, W, NW.
constexpr int kDirs = 8;
constexpr int kDirDx[kDirs] = {0, 1, 1, 1, 0, -1, -1, -1};
constexpr int kDirDy[kDirs] = {1, 1, 0, -1, -1, -1, 0, 1};

// Sprung auf ein festes relatives Feld (Figuren dazwischen sind egal).
struct Jump {
    int dx = 0, dy = 0;
    bool move = false;    // darf auf ein leeres Feld ziehen
    bool capture = false; // darf dort schlagen
};

// Erweiterte Regeln: Verwandlung beim Ziehen. Die Figur kommt als `to` auf
// dem Zielfeld an - freiwillig (der Zug geht auch ohne) oder als Pflicht.
enum class Change : uint8_t { Never = 0, Optional = 1, Forced = 2 };
// "beliebig": wie bei der Umwandlung beim Ziehen die neue Figur waehlen
constexpr int kAnyTarget = -2;
struct Transform {
    Change when = Change::Never;
    int to = -1; // Figurentyp-Index oder kAnyTarget; -1 genau dann, wenn when == Never
};

// Ein Feld relativ zur Figur, aus ihrer Sicht (+y = vorwaerts).
struct Offset {
    int dx = 0, dy = 0;
};

struct PieceType {
    bool royal = false;          // darf nicht im Schach stehen (Koenig)
    bool castle_partner = false; // der Koenig kann mit ihr rochieren (Turm)
    bool pawn = false;           // schaltet die drei folgenden Regeln frei
    bool double_step = false;    // vom Startfeld (noch nie gezogen) zwei Schritte
    bool en_passant = false;     // darf einen Doppelschritt en passant schlagen
    bool promotion = false;      // wird auf der letzten Reihe umgewandelt
    // Gleiten je Richtung: maximale Weite, 0 = nicht erlaubt. Getrennt fuer
    // "auf leeres Feld ziehen" und "schlagen" (Bauern brauchen das).
    std::array<int, kDirs> slide_move{};
    std::array<int, kDirs> slide_capture{};
    std::vector<Jump> jumps;

    // ---- erweiterte Regeln ----
    // Darf auch eigene Figuren schlagen (nie den eigenen Koenig), und zwar
    // genau dort, wo sie Gegner schlagen darf.
    bool captures_own = false;
    // Verwandlung bei einem Zug, der schlaegt (on_capture), bzw. bei jedem Zug
    // (on_move). Ein Koenig verwandelt sich nie und niemand wird zum Koenig;
    // die Verwandlungen fuehren nie im Kreis (siehe validate()).
    Transform on_capture;
    Transform on_move;
    // Evolution: statt zu ziehen verwandelt sie sich auf ihrem Feld (nie Pflicht).
    // Der Zug hat from == to, promo = neue Figur und kind = Evolve.
    Transform evolve;
    // Sperrfelder: wirken nur, solange sie LEER sind. Keine andere Figur -
    // auch keine eigene - darf dorthin ziehen oder hindurchgleiten. Wer dort
    // steht, kann ganz normal geschlagen werden; Springen darueber ist erlaubt.
    std::vector<Offset> blocks;
    // Abwehrfelder: wie Sperrfelder, aber nur gegen den GEGNER: Figuren der
    // eigenen Farbe duerfen hindurchgleiten und dorthin ziehen.
    std::vector<Offset> wards;

    std::bitset<kLutWidth * kLutWidth> capture_jump_lut; // von finalize() gefuellt
    std::bitset<kLutWidth * kLutWidth> block_lut;        // ebenso
    std::bitset<kLutWidth * kLutWidth> ward_lut;         // ebenso
    // von finalize(): was bei kAnyTarget zur Wahl steht - weder Koenig noch
    // Bauer noch sie selbst und nichts, was ueber seine Verwandlungen wieder
    // zu einer "beliebig"-Figur fuehrt (so fuehrt nie etwas im Kreis)
    std::vector<int> any_targets;
};

struct Placement {
    int type = 0, x = 0, y = 0;
};

struct Variant {
    int width = 8;
    int height = 8;
    int castle_step = 2; // so viele Felder zieht der Koenig bei der Rochade
    std::vector<PieceType> types;
    std::vector<Placement> white_start; // Schwarz wird gespiegelt aufgestellt

    std::vector<int> promotion_targets; // von finalize(): weder Koenig noch Bauer
    bool has_blocks = false;            // von finalize(): irgendeine Figur sperrt Felder
    bool has_wards = false;             // ... hat Abwehrfelder

    // ---- von finalize(): Nachschlagetabellen, damit die Zugerzeugung nicht
    // staendig dividieren und das ganze Brett ablaufen muss ----
    std::array<uint8_t, kMaxSquares> file_of{}, rank_of{};
    // Schritte vom Feld bis zum Brettrand, je Brettrichtung (Weiss-Sicht)
    std::array<std::array<uint8_t, kDirs>, kMaxSquares> to_edge{};
    uint32_t royal_mask = 0; // Bit je Figurentyp
    // Jeder Versatz, auf den IRGENDEINE Figur springend schlaegt (ihre Sicht)
    std::vector<Offset> capture_offsets;
    // Wer in Brettrichtung d vom Ziel aus gesehen steht, gleitet in seiner
    // eigenen Richtung ray_view[farbe][d] darauf zu - hoechstens ray_limit weit
    // (0: niemand dieser Farbe schlaegt je aus dieser Richtung).
    std::array<std::array<uint8_t, kDirs>, 2> ray_view{}, ray_limit{};

    void finalize();
    std::string validate() const; // "" wenn in Ordnung
};

struct Cell {
    int8_t type = -1; // -1 = leer
    Color color = WHITE;
    uint8_t moved = 0; // 0 = steht noch auf dem Startfeld (Doppelschritt, Rochade)
    bool empty() const { return type < 0; }
};

struct Position {
    std::array<Cell, kMaxSquares> cells{};
    Color side = WHITE;
    int ep_square = -1; // beim Doppelschritt uebersprungenes Feld (nur im naechsten Halbzug schlagbar)
    int ep_victim = -1; // Feld der Figur, die den Doppelschritt gemacht hat
    int halfmove = 0;
    int fullmove = 1;
};

enum class Kind : uint8_t { Normal = 0, Double = 1, EnPassant = 2, Castle = 3, Evolve = 4 };

struct Move {
    int from = 0, to = 0;
    int promo = -1; // Figurentyp-Index oder -1
    Kind kind = Kind::Normal;
    int partner_from = -1, partner_to = -1; // nur Rochade

    bool same_as(const Move& o) const {
        return from == o.from && to == o.to && promo == o.promo && kind == o.kind;
    }
};

} // namespace vmg
