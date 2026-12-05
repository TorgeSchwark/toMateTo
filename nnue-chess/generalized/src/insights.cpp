// Was hat das Training ueber ein Spiel gelernt? Aus dem Netz und den
// Self-Play-Stellungen eines Spiels entstehen die Zahlen der Info-Seite:
//
//   insights --game spiel.txt --net netz.gnn --data runs/x/data/round_001 [--data ...]
//            --out insights.json [--positions 60000] [--seed 1]
//
// Spielphasen nach dem Material, das noch auf dem Brett steht (Handwerte, ohne
// Koenige): frueh ueber 75 %, spaet hoechstens 35 % der Startsumme.
// Figurenwert: wie viel die Bewertung verliert, wenn eine solche Figur
// verschwindet. Feldwert: dieselbe Figur in echten Stellungen nacheinander auf
// jedes freie Feld gestellt, Abweichung vom Mittel aller Felder. Alle Felder
// aus Sicht des Besitzers (eigene Grundreihe unten).

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <fstream>
#include <memory>
#include <numeric>
#include <random>
#include <sstream>
#include <string>
#include <vector>

#include "data_io.h"
#include "games.h"
#include "model.h"
#include "search.h"

using namespace gnn;

namespace {

constexpr int kPhases = 3;
constexpr double kEarlyAbove = 0.75, kLateAtMost = 0.35;
constexpr int kValueSamples = 1500;     // Stellungen je Phase fuer Figurenwerte
constexpr long kHeatEvaluations = 40000; // Bewertungen je Phase und Figur

struct Recorded {
    vmg::Position p;
    int result = 1; // aus Sicht der Seite am Zug: 0, 1, 2
};

struct Sum {
    double total = 0;
    long count = 0;
    void add(double x) {
        total += x;
        ++count;
    }
    double mean() const { return count ? total / static_cast<double>(count) : 0.0; }
};

int view_square(const VariantTables& t, int sq, int color) {
    return color == vmg::WHITE ? sq : (t.height - 1 - sq / t.width) * t.width + sq % t.width;
}

// Wo die Figur ueberhaupt stehen kann (Sicht des Besitzers): von ihren
// Startfeldern aus auf leerem Brett erreichbar; ein Bauer nie auf der letzten
// Reihe. Koenige und Figuren, die erst durch Verwandlung entstehen: ueberall.
std::vector<char> allowed_squares(const VariantTables& t, int type) {
    const vmg::PieceType& piece = t.v.types[static_cast<std::size_t>(type)];
    std::vector<char> seen(static_cast<std::size_t>(t.squares), 0);
    std::vector<int> stack;
    for (const vmg::Placement& s : t.v.white_start)
        if (s.type == type) {
            const int sq = s.y * t.width + s.x;
            if (!seen[static_cast<std::size_t>(sq)]) stack.push_back(sq);
            seen[static_cast<std::size_t>(sq)] = 1;
        }
    if (stack.empty() || piece.royal) return std::vector<char>(static_cast<std::size_t>(t.squares), 1);
    while (!stack.empty()) {
        const int sq = stack.back();
        stack.pop_back();
        for (int to = 0; to < t.squares; ++to) {
            if (seen[static_cast<std::size_t>(to)]) continue;
            const int dx = to % t.width - sq % t.width, dy = to / t.width - sq / t.width;
            if (!t.reaches(type, dx, dy, false) && !t.reaches(type, dx, dy, true)) continue;
            seen[static_cast<std::size_t>(to)] = 1;
            stack.push_back(to);
        }
    }
    if (piece.pawn && piece.promotion)
        for (int x = 0; x < t.width; ++x) seen[static_cast<std::size_t>((t.height - 1) * t.width + x)] = 0;
    return seen;
}

double material_share(const VariantTables& t, const vmg::Position& p, double start) {
    double sum = 0;
    for (int sq = 0; sq < t.squares; ++sq) {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
        if (!c.empty()) sum += t.value[static_cast<std::size_t>(c.type)];
    }
    return start > 0 ? sum / start : 1.0;
}

int phase_of(double share) { return share > kEarlyAbove ? 0 : share > kLateAtMost ? 1 : 2; }

std::string number(double x, int decimals = 1) {
    char buffer[32];
    std::snprintf(buffer, sizeof(buffer), "%.*f", decimals, std::isfinite(x) ? x : 0.0);
    return buffer;
}

std::string move_json(const vmg::Move& m) {
    return "[" + std::to_string(m.from) + "," + std::to_string(m.to) + "," + std::to_string(m.promo) + "," +
           std::to_string(static_cast<int>(m.kind)) + "]";
}

} // namespace

int main(int argc, char** argv) {
    std::string game_file, net_path, out_path;
    std::vector<std::string> prefixes;
    std::size_t keep = 60000;
    uint64_t seed = 1;
    for (int i = 1; i + 1 < argc; i += 2) {
        const std::string a = argv[i], v = argv[i + 1];
        if (a == "--game") game_file = v;
        else if (a == "--net") net_path = v;
        else if (a == "--data") prefixes.push_back(v);
        else if (a == "--out") out_path = v;
        else if (a == "--positions") keep = std::stoul(v);
        else if (a == "--seed") seed = std::stoull(v);
        else { std::fprintf(stderr, "unknown option %s\n", a.c_str()); return 1; }
    }
    if (game_file.empty() || net_path.empty() || out_path.empty()) {
        std::fprintf(stderr, "usage: insights --game G --net N --data PREFIX ... --out FILE\n");
        return 1;
    }
    std::ifstream in(game_file);
    std::stringstream text;
    text << in.rdbuf();
    vmg::Variant variant;
    std::string error;
    if (!variant_from_text(text.str(), variant, error)) { std::fprintf(stderr, "%s\n", error.c_str()); return 1; }
    Model<float> model;
    if (!model.load(net_path)) { std::fprintf(stderr, "cannot load %s\n", net_path.c_str()); return 1; }
    const VariantTables tables(variant);
    const NetTables net_tables(tables, model);
    NetEvaluator net(net_tables);
    std::mt19937_64 rng(seed);

    // Stellungen: gleichmaessige Auswahl (Reservoir) aus allen Datensaetzen
    std::vector<Recorded> samples;
    std::size_t seen = 0;
    for (const std::string& prefix : prefixes) {
        const bool found = for_each_position(prefix, tables.squares, tables.types,
                                             [&](const vmg::Position& p, int, int result) {
                                                 ++seen;
                                                 if (samples.size() < keep) samples.push_back({p, result});
                                                 else {
                                                     const std::size_t at = rng() % seen;
                                                     if (at < keep) samples[at] = {p, result};
                                                 }
                                             });
        if (!found) std::fprintf(stderr, "warning: no data in %s\n", prefix.c_str());
    }
    if (samples.empty()) { std::fprintf(stderr, "no positions\n"); return 1; }
    std::shuffle(samples.begin(), samples.end(), rng);

    double start_material = 0;
    {
        const vmg::Position start = vmg::start_position(tables.v);
        for (int sq = 0; sq < tables.squares; ++sq) {
            const vmg::Cell& c = start.cells[static_cast<std::size_t>(sq)];
            if (!c.empty()) start_material += tables.value[static_cast<std::size_t>(c.type)];
        }
    }
    std::vector<std::vector<const Recorded*>> by_phase(kPhases);
    for (const Recorded& s : samples)
        by_phase[static_cast<std::size_t>(phase_of(material_share(tables, s.p, start_material)))].push_back(&s);

    const std::size_t types = static_cast<std::size_t>(tables.types), squares = static_cast<std::size_t>(tables.squares);
    // [phase][type] ...
    std::vector<std::vector<Sum>> value(kPhases, std::vector<Sum>(types)), mobility = value, count = value;
    std::vector<std::vector<std::vector<Sum>>> heat(kPhases, std::vector<std::vector<Sum>>(types, std::vector<Sum>(squares)));
    std::vector<std::vector<std::vector<double>>> visits(kPhases,
        std::vector<std::vector<double>>(types, std::vector<double>(squares, 0.0)));

    std::vector<std::vector<char>> allowed;
    for (int type = 0; type < tables.types; ++type) allowed.push_back(allowed_squares(tables, type));

    // wie viel ist es dem Besitzer wert? (die Bewertung ist aus Sicht der Seite am Zug)
    auto owner_eval = [&](const vmg::Position& p, int owner) {
        const int e = net.evaluate(p);
        return owner == p.side ? e : -e;
    };

    std::vector<vmg::Move> moves;
    for (int phase = 0; phase < kPhases; ++phase) {
        const auto& list = by_phase[static_cast<std::size_t>(phase)];
        // 1) Anwesenheit, Aufenthaltsorte
        for (const Recorded* s : list) {
            std::vector<int> present(types, 0);
            for (int sq = 0; sq < tables.squares; ++sq) {
                const vmg::Cell& c = s->p.cells[static_cast<std::size_t>(sq)];
                if (c.empty()) continue;
                ++present[static_cast<std::size_t>(c.type)];
                visits[phase][static_cast<std::size_t>(c.type)][static_cast<std::size_t>(view_square(tables, sq, c.color))] += 1;
            }
            for (std::size_t type = 0; type < types; ++type) count[phase][type].add(present[type] / 2.0);
        }
        // 2) Figurenwerte und Beweglichkeit
        const std::size_t used = std::min<std::size_t>(list.size(), kValueSamples);
        for (std::size_t k = 0; k < used; ++k) {
            const vmg::Position& p = list[k]->p;
            const int before = net.evaluate(p);
            for (std::size_t type = 0; type < types; ++type) {
                std::vector<int> here;
                for (int sq = 0; sq < tables.squares; ++sq) {
                    const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
                    if (!c.empty() && static_cast<std::size_t>(c.type) == type) here.push_back(sq);
                }
                if (here.empty()) continue;
                const int sq = here[rng() % here.size()];
                const int color = p.cells[static_cast<std::size_t>(sq)].color;
                vmg::Position mover = p;
                mover.side = static_cast<vmg::Color>(color);
                moves.clear();
                vmg::pseudo_moves(tables.v, mover, sq, moves);
                mobility[phase][type].add(static_cast<double>(moves.size()));
                if (tables.v.types[type].royal) continue;
                vmg::Position without = p;
                without.cells[static_cast<std::size_t>(sq)] = vmg::Cell{};
                const int after = net.evaluate(without);
                value[phase][type].add(color == p.side ? before - after : after - before);
            }
        }
        // 3) Feldwerte
        const long per_type = std::max<long>(40, kHeatEvaluations / std::max(1, tables.squares));
        for (std::size_t type = 0; type < types; ++type) {
            long done = 0;
            for (std::size_t k = 0; k < list.size() && done < per_type; ++k) {
                const vmg::Position& p = list[(k * 7919 + type) % list.size()]->p;
                std::vector<int> here;
                for (int sq = 0; sq < tables.squares; ++sq) {
                    const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
                    if (!c.empty() && static_cast<std::size_t>(c.type) == type) here.push_back(sq);
                }
                if (here.empty()) continue;
                ++done;
                const int from = here[rng() % here.size()];
                const vmg::Cell piece = p.cells[static_cast<std::size_t>(from)];
                vmg::Position base = p;
                base.cells[static_cast<std::size_t>(from)] = vmg::Cell{};
                std::vector<std::pair<int, int>> tried; // (Feld aus Besitzersicht, Wert)
                double total = 0;
                for (int sq = 0; sq < tables.squares; ++sq) {
                    if (!base.cells[static_cast<std::size_t>(sq)].empty()) continue;
                    const int view = view_square(tables, sq, piece.color);
                    if (!allowed[type][static_cast<std::size_t>(view)]) continue;
                    vmg::Position moved = base;
                    vmg::Cell cell = piece;
                    // "schon gezogen" nur, wo sie nicht (mehr) auf einem Startfeld steht
                    bool home = false;
                    for (const vmg::Placement& s : tables.v.white_start)
                        home = home || (s.type == static_cast<int>(type) && s.y * tables.width + s.x == view);
                    cell.moved = home ? 0 : 1;
                    moved.cells[static_cast<std::size_t>(sq)] = cell;
                    const int e = owner_eval(moved, piece.color);
                    tried.push_back({view, e});
                    total += e;
                }
                if (tried.size() < 2) continue;
                const double mean = total / static_cast<double>(tried.size());
                for (const auto& [view, e] : tried) heat[phase][type][static_cast<std::size_t>(view)].add(e - mean);
            }
        }
    }

    // Wert ueber alle Phasen, gewichtet mit den Stellungen
    std::vector<Sum> overall(types);
    for (std::size_t type = 0; type < types; ++type)
        for (int phase = 0; phase < kPhases; ++phase) {
            overall[type].total += value[phase][type].total;
            overall[type].count += value[phase][type].count;
        }
    // Rechengroesse: der Bauer, sonst die schwaechste Figur
    int unit = -1;
    for (std::size_t type = 0; type < types; ++type)
        if (tables.v.types[type].pawn && overall[type].count && overall[type].mean() > 10) {
            unit = static_cast<int>(type);
            break;
        }
    if (unit < 0)
        for (std::size_t type = 0; type < types; ++type)
            if (!tables.v.types[type].royal && overall[type].count && overall[type].mean() > 10 &&
                (unit < 0 || overall[type].mean() < overall[static_cast<std::size_t>(unit)].mean()))
                unit = static_cast<int>(type);
    const double unit_value = unit >= 0 ? overall[static_cast<std::size_t>(unit)].mean() : 100.0;

    // Materialvorsprung (in Einheiten, gelernte Werte) -> erzielte Punkte
    std::vector<Sum> outcome(13);
    for (const Recorded& s : samples) {
        double balance = 0;
        for (int sq = 0; sq < tables.squares; ++sq) {
            const vmg::Cell& c = s.p.cells[static_cast<std::size_t>(sq)];
            if (c.empty() || tables.v.types[static_cast<std::size_t>(c.type)].royal) continue;
            const double worth = std::max(0.0, overall[static_cast<std::size_t>(c.type)].mean()) / unit_value;
            balance += c.color == s.p.side ? worth : -worth;
        }
        const int bin = static_cast<int>(std::clamp(std::lround(balance), -6l, 6l)) + 6;
        outcome[static_cast<std::size_t>(bin)].add(s.result / 2.0);
    }

    // Startstellung: Bewertung und die besten ersten Zuege
    const vmg::Position start = vmg::start_position(tables.v);
    SearchResult best;
    std::vector<std::pair<vmg::Move, int>> ranked;
    int ranked_depth = 0;
    {
        Searcher searcher(tables, net, 20);
        Limits limits;
        limits.max_seconds = 3.0;
        best = searcher.search(start, limits, {});
        // jeder erste Zug einzeln, so tief es in etwa 6 Sekunden geht
        const auto begin = std::chrono::steady_clock::now();
        for (int depth = 3; depth <= std::max(3, best.depth - 2); ++depth) {
            Searcher fresh(tables, net, 20);
            Limits budget;
            budget.max_seconds = 8.0;
            auto scored = fresh.score_moves(start, depth, {}, budget);
            if (scored.size() == vmg::legal_moves(tables.v, start).size()) {
                ranked = std::move(scored);
                ranked_depth = depth;
            }
            if (std::chrono::duration<double>(std::chrono::steady_clock::now() - begin).count() > 4.0) break;
        }
        std::stable_sort(ranked.begin(), ranked.end(), [](const auto& a, const auto& b) { return a.second > b.second; });
    }

    // ---- JSON ----
    std::ostringstream out;
    const char* names[kPhases] = {"early", "mid", "late"};
    out << "{\"version\":1,\"positions\":" << samples.size() << ",\"width\":" << tables.width << ",\"height\":"
        << tables.height << ",\"unit_type\":" << unit << ",\"thresholds\":[" << number(kEarlyAbove, 2) << ","
        << number(kLateAtMost, 2) << "],\"phases\":[";
    for (int phase = 0; phase < kPhases; ++phase)
        out << (phase ? "," : "") << "{\"id\":\"" << names[phase] << "\",\"positions\":" << by_phase[phase].size() << "}";
    out << "],\"types\":[";
    auto per_phase = [&](const std::vector<std::vector<Sum>>& sums, std::size_t type, long least) {
        std::string json = "{";
        for (int phase = 0; phase < kPhases; ++phase) {
            const Sum& s = sums[phase][type];
            json += std::string(phase ? "," : "") + "\"" + names[phase] + "\":" +
                    (s.count >= least ? number(s.mean()) : "null");
        }
        return json + "}";
    };
    for (std::size_t type = 0; type < types; ++type) {
        out << (type ? "," : "") << "{\"royal\":" << (tables.v.types[type].royal ? "true" : "false")
            << ",\"pawn\":" << (tables.v.types[type].pawn ? "true" : "false") << ",\"rules_value\":" << tables.value[type]
            << ",\"value\":" << (overall[type].count >= 30 ? number(overall[type].mean()) : "null")
            << ",\"phase_value\":" << per_phase(value, type, 30) << ",\"count\":" << per_phase(count, type, 1)
            << ",\"mobility\":" << per_phase(mobility, type, 10) << ",\"heat\":{";
        for (int phase = 0; phase < kPhases; ++phase) {
            out << (phase ? "," : "") << "\"" << names[phase] << "\":[";
            for (std::size_t sq = 0; sq < squares; ++sq) {
                const Sum& s = heat[phase][type][sq];
                out << (sq ? "," : "") << (s.count >= 8 ? number(s.mean(), 0) : "null");
            }
            out << "]";
        }
        out << "},\"seen\":{";
        for (int phase = 0; phase < kPhases; ++phase) {
            const double total = std::accumulate(visits[phase][type].begin(), visits[phase][type].end(), 0.0);
            out << (phase ? "," : "") << "\"" << names[phase] << "\":[";
            for (std::size_t sq = 0; sq < squares; ++sq)
                out << (sq ? "," : "") << (total >= 50 ? number(100.0 * visits[phase][type][sq] / total, 1) : "null");
            out << "]";
        }
        out << "}}";
    }
    out << "],\"material\":[";
    bool first = true;
    for (int bin = 0; bin < 13; ++bin) {
        if (outcome[static_cast<std::size_t>(bin)].count < 50) continue;
        out << (first ? "" : ",") << "{\"lead\":" << bin - 6 << ",\"score\":"
            << number(outcome[static_cast<std::size_t>(bin)].mean(), 3) << ",\"positions\":"
            << outcome[static_cast<std::size_t>(bin)].count << "}";
        first = false;
    }
    out << "],\"opening\":{\"score\":" << best.score << ",\"depth\":" << best.depth << ",\"best\":"
        << (best.found ? move_json(best.best) : "null") << ",\"moves_depth\":" << ranked_depth << ",\"moves\":[";
    for (std::size_t i = 0; i < std::min<std::size_t>(8, ranked.size()); ++i)
        out << (i ? "," : "") << "{\"move\":" << move_json(ranked[i].first) << ",\"score\":" << ranked[i].second << "}";
    out << "]}}";

    const std::string temporary = out_path + ".tmp";
    std::ofstream file(temporary);
    file << out.str() << "\n";
    file.close();
    if (!file || std::rename(temporary.c_str(), out_path.c_str()) != 0) {
        std::fprintf(stderr, "cannot write %s\n", out_path.c_str());
        return 1;
    }
    std::printf("INSIGHTS positions=%zu early=%zu mid=%zu late=%zu\n", samples.size(), by_phase[0].size(),
                by_phase[1].size(), by_phase[2].size());
    return 0;
}
