// Ein Zug des generalisierten NNUE - der Computergegner der Website fuer
// eigene Spiele. Pro Zug ein Aufruf, ohne Zustand (wie vmg_cli).
//
//   play --net netz.gnn|hand [--policy fokus.pol] [--movetime-ms 2000]
//        [--level anfaenger|mittel|stark] [--seed N]
//        [--analyse N]  statt eines Zugs die N besten mit je 2 Folgezuegen:
//                       {"ok":true,"lines":[{"moves":[[von,nach,u,art],..],"score":cp,"depth":d}],"nodes":n}
//        [--variety CP] Stufe stark: ab und zu einen Zug, der hoechstens CP
//                       Centibauern schlechter ist (fuer Engine-Duelle)
// --net hand: Bewertung nach den Spielregeln, ohne Netz. Sie rechnet doppelt
// so schnell und ist bei gleicher Zeit staerker als das allgemeine Startnetz
// (README.md, "Sofort-Gegner"). Trainierte Netze eines Spiels gehen mit Datei.
//   stdin:  Zeile 1: die Spielregeln (Format von vmg_cli, "variant ... start ...")
//           Zeile 2: history N  (von nach umwandlung art) je Zug der Partie
//   stdout: {"ok":true,"move":[von,nach,umwandlung,art],"score":cp,"depth":d,"nodes":n}
//           oder {"ok":false,"error":"..."}
// score ist die Bewertung aus Sicht der Seite, die gerade zieht.

#include <algorithm>
#include <cstdio>
#include <iostream>
#include <sstream>
#include <string>
#include <atomic>
#include <thread>
#include <vector>

#include "analyse.h"
#include "games.h"
#include "levels.h"
#include "model.h"

using namespace gnn;

namespace {

constexpr int kMaxHistory = 2000;

[[noreturn]] void fail(const std::string& message) {
    std::printf("{\"ok\":false,\"error\":\"%s\"}\n", message.c_str());
    std::exit(0);
}

// Partie nachspielen: jeder Zug muss erlaubt sein. history: Hashes davor.
bool replay(const VariantTables& tables, const std::string& line, vmg::Position& position,
            std::vector<uint64_t>& history, std::string& error) {
    position = vmg::start_position(tables.v);
    history.clear();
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

} // namespace

int main(int argc, char** argv) {
    std::string net_path, policy_path;
    int movetime_ms = 2000;
    Level level = Level::Strong;
    uint64_t seed = std::random_device{}();
    int threads = 1; // so viele Kerne nutzt die Stufe "stark"
    bool serve = false;
    int analyse_lines = 0, variety = 0;
    std::vector<char*> options_only{argv[0]};
    for (int i = 1; i < argc; ++i) {
        if (std::string(argv[i]) == "--serve") serve = true;
        else options_only.push_back(argv[i]);
    }
    argc = static_cast<int>(options_only.size());
    argv = options_only.data();
    for (int i = 1; i + 1 < argc; i += 2) {
        const std::string a = argv[i];
        if (a == "--net") net_path = argv[i + 1];
        else if (a == "--movetime-ms") movetime_ms = std::atoi(argv[i + 1]);
        else if (a == "--policy") policy_path = argv[i + 1];
        else if (a == "--level") {
            if (!parse_level(argv[i + 1], level)) fail("unknown level");
        } else if (a == "--seed") seed = std::strtoull(argv[i + 1], nullptr, 10);
        else if (a == "--threads") threads = std::clamp(std::atoi(argv[i + 1]), 1, 64);
        else if (a == "--analyse") analyse_lines = std::clamp(std::atoi(argv[i + 1]), 1, 5);
        else if (a == "--variety") variety = std::clamp(std::atoi(argv[i + 1]), 0, 200);
        else fail("unknown option");
    }
    movetime_ms = std::clamp(movetime_ms, 20, 60000);

    std::string rules, history_line;
    if (!std::getline(std::cin, rules)) fail("no rules");
    if (!serve) std::getline(std::cin, history_line);

    vmg::Variant variant;
    std::string error;
    if (!variant_from_text(rules, variant, error)) fail("invalid rules");
    const bool rules_only = net_path == "hand";
    Model<float> model;
    if (!rules_only && !model.load(net_path)) fail("cannot load net");
    const VariantTables tables(variant);

    std::unique_ptr<NetTables> net_tables;
    std::unique_ptr<Evaluator> evaluator;
    if (rules_only) {
        evaluator = std::make_unique<HandEvaluator>(tables);
    } else {
        net_tables = std::make_unique<NetTables>(tables, model);
        evaluator = std::make_unique<NetEvaluator>(*net_tables);
    }
    SearchOptions options = SearchOptions::standard();
    PolicyModel<float> policy;
    std::unique_ptr<PolicyTables> policy_tables;
    // Ein fehlendes oder kaputtes Fokus-Netz macht den Gegner nur etwas schwaecher
    if (!policy_path.empty() && policy.load(policy_path)) {
        policy_tables = std::make_unique<PolicyTables>(tables, policy);
        options.policy = policy_tables.get();
    }
    // Im Dauerlauf (--serve, ein Prozess je Partie) eine groessere Merktabelle:
    // sie bleibt von Zug zu Zug erhalten.
    Searcher searcher(tables, *evaluator, serve ? 21 : 19, options);

    // Helfer suchen dieselbe Stellung und fuellen die gemeinsame Merktabelle.
    auto start_helpers = [&](int count, const vmg::Position& at, const std::vector<uint64_t>& line,
                             const Limits& limits, std::atomic<bool>& stop, std::atomic<uint64_t>& nodes,
                             std::vector<std::thread>& helpers) {
        for (int i = 0; i < count; ++i) {
            helpers.emplace_back([&, at, line, limits] {
                std::unique_ptr<Evaluator> own;
                if (rules_only) own = std::make_unique<HandEvaluator>(tables);
                else own = std::make_unique<NetEvaluator>(*net_tables);
                Searcher helper(tables, *own, 4, options);
                helper.share_table_with(searcher);
                helper.set_stop(&stop);
                helper.search(at, limits, line);
                nodes += helper.searched_nodes();
            });
        }
    };

    auto move_text = [](const vmg::Move& m) {
        return "[" + std::to_string(m.from) + "," + std::to_string(m.to) + "," + std::to_string(m.promo) + "," +
               std::to_string(static_cast<int>(m.kind)) + "]";
    };
    auto print_lines = [&](const Analysis& analysis) {
        std::string out = "{\"ok\":true,\"lines\":[";
        for (std::size_t i = 0; i < analysis.lines.size(); ++i) {
            const AnalysisLine& line = analysis.lines[i];
            out += (i ? ",{\"moves\":[" : "{\"moves\":[");
            for (std::size_t k = 0; k < line.moves.size(); ++k) out += (k ? "," : "") + move_text(line.moves[k]);
            out += "],\"score\":" + std::to_string(line.score) + ",\"depth\":" + std::to_string(line.depth) + "}";
        }
        out += "],\"nodes\":" + std::to_string(analysis.nodes) + "}";
        std::printf("%s\n", out.c_str());
    };

    auto answer = [&](const vmg::Position& position, const std::vector<uint64_t>& history, Level wanted, int ms) {
        if (analyse_lines > 0) {
            print_lines(analyse(searcher, tables, position, history, ms / 1000.0, analyse_lines));
            std::fflush(stdout);
            return;
        }
        if (variety > 0 && wanted == Level::Strong) {
            const Analysis analysis = analyse(searcher, tables, position, history, ms / 1000.0, 3, 1);
            if (analysis.lines.empty()) {
                std::printf("{\"ok\":false,\"error\":\"no legal move\"}\n");
            } else {
                std::mt19937_64 rng(seed ^ (static_cast<uint64_t>(history.size()) * 0x9E3779B97F4A7C15ULL));
                const AnalysisLine& line = pick_with_variety(analysis, variety, rng);
                std::printf("{\"ok\":true,\"move\":%s,\"score\":%d,\"depth\":%d,\"nodes\":%llu}\n",
                            move_text(line.moves.front()).c_str(), line.score, line.depth,
                            static_cast<unsigned long long>(analysis.nodes));
            }
            std::fflush(stdout);
            return;
        }
        Limits limits;
        limits.max_seconds = std::clamp(ms, 20, 300000) / 1000.0;
        std::mt19937_64 rng(seed ^ (static_cast<uint64_t>(history.size()) * 0x9E3779B97F4A7C15ULL));
        // Auf der starken Stufe rechnen Helfer mit; die schwaecheren Stufen
        // bleiben, wie sie geeicht sind.
        std::atomic<bool> stop{false};
        std::atomic<uint64_t> helper_nodes{0};
        std::vector<std::thread> helpers;
        if (wanted == Level::Strong)
            start_helpers(threads - 1, position, history, limits, stop, helper_nodes, helpers);
        SearchResult result = choose_move(searcher, tables, position, history, wanted, limits, rng);
        stop = true;
        for (std::thread& helper : helpers) helper.join();
        result.nodes += helper_nodes;
        if (!result.found) {
            std::printf("{\"ok\":false,\"error\":\"no legal move\"}\n");
        } else {
            std::printf("{\"ok\":true,\"move\":[%d,%d,%d,%d],\"score\":%d,\"depth\":%d,\"nodes\":%llu}\n",
                        result.best.from, result.best.to, result.best.promo, static_cast<int>(result.best.kind),
                        result.score, result.depth, static_cast<unsigned long long>(result.nodes));
        }
        std::fflush(stdout);
    };

    if (!serve) {
        vmg::Position position;
        std::vector<uint64_t> history;
        if (!replay(tables, history_line, position, history, error)) fail(error);
        answer(position, history, level, movetime_ms);
        return 0;
    }

    // Befehle, je eine Zeile, je eine Antwortzeile:
    //   go <ms> <stufe> history ...       Zug berechnen
    //   ponder <sekunden> history ...     weiterrechnen, bis die naechste Zeile kommt
    //   quit
    std::atomic<bool> ponder_stop{false};
    std::atomic<uint64_t> ponder_nodes{0};
    std::vector<std::thread> pondering;
    auto end_pondering = [&] {
        ponder_stop = true;
        for (std::thread& worker : pondering) worker.join();
        pondering.clear();
        ponder_stop = false;
    };
    std::string line;
    while (std::getline(std::cin, line)) {
        end_pondering();
        std::istringstream in(line);
        std::string command, level_text, rest;
        in >> command;
        if (command == "quit") break;
        int amount = 0;
        Level wanted = Level::Strong;
        if (command == "go") {
            if (!(in >> amount >> level_text) || !parse_level(level_text, wanted)) fail("bad command");
        } else if (command != "ponder" || !(in >> amount)) {
            fail("bad command");
        }
        std::getline(in, rest);
        vmg::Position position;
        std::vector<uint64_t> history;
        if (!replay(tables, rest, position, history, error)) fail(error);
        if (command == "go") {
            answer(position, history, wanted, amount);
            continue;
        }
        const uint64_t before = ponder_nodes.exchange(0);
        if (!vmg::legal_moves(tables.v, position).empty()) {
            Limits limits;
            limits.max_seconds = std::clamp(amount, 1, 600);
            start_helpers(threads, position, history, limits, ponder_stop, ponder_nodes, pondering);
        }
        // Knoten des vorigen Vorausrechnens (zum Nachsehen, dass es lief)
        std::printf("{\"ok\":true,\"pondered\":%llu}\n", static_cast<unsigned long long>(before));
        std::fflush(stdout);
    }
    end_pondering();
    return 0;
}
