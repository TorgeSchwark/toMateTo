#pragma once
// Zufaellige Spielvarianten, Varianten als Text (dasselbe Format wie
// vmg_cli und die Website) und komplette Partien zwischen zwei Bewertungen.

#include <random>
#include <string>
#include <vector>

#include "encoding.h"
#include "search.h"

namespace gnn {

// Eine zufaellige, spielbare Variante. Derselbe Seed liefert dieselbe Variante.
vmg::Variant random_variant(uint64_t seed);

// Dieselbe Variante mit erweiterten Regeln (Sperrfelder, Verwandlungen,
// Eigene schlagen). false, wenn das nicht geht.
bool extend_variant(vmg::Variant& v, std::mt19937_64& rng);

std::string variant_to_text(const vmg::Variant& v);
// false bei ungueltigem Text. "standard" liefert Standardschach.
bool variant_from_text(const std::string& text, vmg::Variant& out, std::string& error);

// Spielt `plies` zufaellige legale Zuege ab der Startstellung. false, wenn die
// Partie dabei schon zu Ende ging.
bool random_opening(const VariantTables& t, int plies, std::mt19937_64& rng, vmg::Position& p,
                    std::vector<uint64_t>& history);

struct RecordedPosition {
    vmg::Position position;
    int score = 0; // Suchwert aus Sicht der Seite am Zug
};

// Stellung und der Zug der Suche - Lernbeispiel fuer das Fokus-Netz
struct PolicySample {
    vmg::Position position;
    vmg::Move best;
};

struct GameSetup {
    Searcher* white = nullptr;
    Searcher* black = nullptr;
    Limits limits;
    int max_plies = 200;
    int adjudicate_score = 0;   // 0 = nie abschaetzen
    double random_move = 0.0;   // Wahrscheinlichkeit eines Zufallszugs (nur Datenerzeugung)
    int* plies_played = nullptr; // optional: wie viele Halbzuege die Partie hatte
    std::vector<PolicySample>* policy_record = nullptr; // optional: Lehrerzuege
};

// Ergebnis aus Sicht von Weiss: 1, 0.5 oder 0. `record` (optional) sammelt
// ruhige Stellungen mit ihrem Suchwert.
double play_game(const VariantTables& t, vmg::Position p, std::vector<uint64_t> history, const GameSetup& setup,
                 std::mt19937_64& rng, std::vector<RecordedPosition>* record);

} // namespace gnn
