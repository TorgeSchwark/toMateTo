#pragma once
// Spieler fuer das Messwerkzeug arena.cpp: die Massstaebe (Zufall, gierig,
// flache Materialsuche) und die Suche mit Netz oder Regel-Bewertung.

#include <map>
#include <memory>
#include <random>
#include <string>
#include <vector>

#include "levels.h"
#include "policy.h"
#include "search.h"

namespace gnn {

struct MoveStats {
    long searched = 0, depth = 0;
    uint64_t nodes = 0;
    double cpu_seconds = 0;
    void add(const MoveStats& o) {
        searched += o.searched;
        depth += o.depth;
        nodes += o.nodes;
        cpu_seconds += o.cpu_seconds;
    }
};

struct PlayerSpec {
    std::string kind; // random, greedy, material, hand, net
    std::string net, policy, search = "standard";
    bool has_level = false;
    Level level = Level::Strong;
    Limits limits;
    int material_depth = 2;
    static PlayerSpec parse(const std::string& text); // beendet das Programm bei Fehlern
};

struct Player {
    virtual ~Player() = default;
    virtual void new_game() {}
    virtual vmg::Move choose(const vmg::Position& p, const std::vector<uint64_t>& history, std::mt19937_64& rng,
                             MoveStats& stats) = 0;
};

// Beurteilt Zuege mit einer tieferen Suche.
struct Judge {
    virtual ~Judge() = default;
    virtual int best(const vmg::Position& p, const std::vector<uint64_t>& history, vmg::Move& move) = 0;
    virtual int value_of(const vmg::Position& p, const std::vector<uint64_t>& history, const vmg::Move& move) = 0;
};

// Netze werden einmal geladen und von allen Threads gelesen.
class PlayerResources {
public:
    void load(const PlayerSpec& spec);
    std::unique_ptr<Player> make(const PlayerSpec& spec, const VariantTables& tables);
    std::unique_ptr<Judge> make_judge(const PlayerSpec& spec, const VariantTables& tables);

private:
    std::map<std::string, std::unique_ptr<Model<float>>> nets_;
    std::map<std::string, std::unique_ptr<PolicyModel<float>>> policies_;
};

} // namespace gnn
