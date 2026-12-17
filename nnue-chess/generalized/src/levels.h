#pragma once
// Spielstufen des Computergegners. Fuer neue Spiele gibt es keine Elo - die
// Stufen sind an messbaren Massstaeben geeicht (arena.cpp, README.md):
// Zufallszuege, "nimmt gierig Material" und flache Materialsuche.
//
//   anfaenger  sieht jeden Zug nur einen Halbzug weit (plus Schlagfolgen) und
//              waehlt mit viel Zufall unter den ordentlichen Zuegen
//   mittel     drei Halbzuege weit, wenig Zufall
//   stark      volle Suche in der verfuegbaren Zeit

#include <random>
#include <string>
#include <vector>

#include "search.h"

namespace gnn {

// Acht Stufen "l1" ... "l8" (die Website zeigt sie mit gemessener Elo); die drei
// alten Namen bleiben: anfaenger = l2, mittel = l4, stark = l8.
enum class Level { Beginner, Intermediate, Strong, L1, L3, L5, L6, L7 };

bool parse_level(const std::string& text, Level& out);
const char* level_name(Level level);

// Waehlt einen Zug. `limits` begrenzt die starke Stufe (und deckelt die
// anderen). In den ersten Zuegen waehlt auch "stark" unter fast gleich guten
// Zuegen, damit nicht jede Partie gleich beginnt.
SearchResult choose_move(Searcher& searcher, const VariantTables& tables, const vmg::Position& position,
                         const std::vector<uint64_t>& history, Level level, const Limits& limits,
                         std::mt19937_64& rng);

} // namespace gnn
