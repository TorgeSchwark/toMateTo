// Tests des generalisierten NNUE. Die wichtigsten:
//  * Gradient-Check: die handgeschriebene Rueckwaertsrechnung stimmt mit
//    numerischen Ableitungen ueberein (sonst lernt das Netz Unsinn),
//  * die Suche rechnet mit denselben Werten wie das Training,
//  * Symmetrien, auf denen die Verallgemeinerung beruht: Farben vertauschen
//    und die Reihenfolge der Figurentypen aendern nichts an der Bewertung.

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <numeric>
#include <random>
#include <unistd.h>

#include "../src/data_io.h"
#include "../src/games.h"
#include "../src/levels.h"
#include "../src/policy_trainer.h"
#include "../src/search.h"
#include "../src/trainer.h"
#include "standard.h"

using namespace gnn;

namespace {

int failures = 0;
void check(bool ok, const std::string& what) {
    if (!ok) {
        std::printf("FAIL: %s\n", what.c_str());
        ++failures;
    }
}

// Stellungen aus Zufallspartien einiger Varianten
Dataset sample_data(int variants, int per_variant, std::vector<std::vector<vmg::Position>>* positions = nullptr) {
    Dataset data;
    std::mt19937_64 rng(7);
    for (int n = 0; n < variants; ++n) {
        const vmg::Variant v = n == 0 ? vmg::standard_chess() : random_variant(100 + static_cast<uint64_t>(n));
        data.tables.push_back(std::make_unique<VariantTables>(v));
        data.seeds.push_back(100 + static_cast<uint64_t>(n));
        if (positions) positions->emplace_back();
        for (int made = 0; made < per_variant;) {
            vmg::Position p;
            std::vector<uint64_t> history;
            if (!random_opening(*data.tables.back(), static_cast<int>(rng() % 14), rng, p, history)) continue;
            data.add(static_cast<uint32_t>(n), p, static_cast<int>(rng() % 801) - 400, static_cast<int>(rng() % 3));
            if (positions) positions->back().push_back(p);
            ++made;
        }
    }
    return data;
}

void test_gradients() {
    const Dataset data = sample_data(3, 6);
    std::vector<uint32_t> batch(data.samples.size());
    std::iota(batch.begin(), batch.end(), 0u);
    Model<double> model;
    model.create(99);
    Pool pool(2);
    BatchRunner<double> runner(model, pool);
    auto parameters = model.parameters();
    std::mt19937_64 rng(3);
    // Ein untrainiertes Netz hat sehr kleine Gradienten in den hinteren
    // Schichten; Gewichte etwas vergroessern, damit alle messbar sind.
    for (double& w : model.head3.w) w *= 8;
    Gradients<double> gradient = zero_gradients(model);
    runner.run(data, batch, 0.5, &gradient);
    const char* names[] = {"type1.w", "type1.b", "type2.w", "type2.b", "piece1.w", "piece1.b", "piece2.w",
                           "piece2.b", "rel1.w", "rel1.b", "rel2.w", "rel2.b", "head1.w", "head1.b", "head2.w",
                           "head2.b", "head3.w", "head3.b", "acc_bias"};
    int compared = 0, bad = 0, nonzero = 0, meaningful = 0;
    double worst = 0;
    for (std::size_t t = 0; t < parameters.size(); ++t) {
        // die Gewichte mit den groessten Gradienten und ein paar zufaellige
        std::vector<std::size_t> picks;
        std::vector<std::size_t> order(parameters[t]->size());
        std::iota(order.begin(), order.end(), std::size_t(0));
        std::partial_sort(order.begin(), order.begin() + static_cast<long>(std::min<std::size_t>(6, order.size())),
                          order.end(),
                          [&](std::size_t a, std::size_t b) { return std::fabs(gradient[t][a]) > std::fabs(gradient[t][b]); });
        picks.assign(order.begin(), order.begin() + static_cast<long>(std::min<std::size_t>(6, order.size())));
        for (int i = 0; i < 4; ++i) picks.push_back(rng() % parameters[t]->size());
        double largest = 0;
        for (std::size_t i : picks) {
            double& w = (*parameters[t])[i];
            const double original = w, h = 1e-6;
            w = original + h;
            const double up = runner.run(data, batch, 0.5, nullptr).loss / batch.size();
            w = original - h;
            const double down = runner.run(data, batch, 0.5, nullptr).loss / batch.size();
            w = original;
            const double numeric = (up - down) / (2 * h);
            const double difference = std::fabs(numeric - gradient[t][i]);
            const double relative = difference / std::max({std::fabs(numeric), std::fabs(gradient[t][i]), 1e-7});
            ++compared;
            nonzero += std::fabs(numeric) > 1e-9;
            largest = std::max(largest, std::fabs(gradient[t][i]));
            if (relative > 1e-4 && difference > 2e-10) { // 2e-10: Rundung der Differenz
                ++bad;
                std::printf("  %s[%zu]: analytic %.10g numeric %.10g\n", names[t], i, gradient[t][i], numeric);
            } else if (std::fabs(numeric) > 1e-6) {
                ++meaningful;
                worst = std::max(worst, relative);
            }
        }
        check(largest > 0, std::string("gradient reaches ") + names[t]);
    }
    std::printf("gradient check: %d weights compared (%d with non-zero slope), %d mismatches; "
                "among %d with slope > 1e-6 the worst relative error is %.2g\n",
                compared, nonzero, bad, meaningful, worst);
    check(bad == 0, "backpropagation matches numerical gradients");
    check(meaningful > compared / 3 && worst < 1e-4, "enough clearly non-zero gradients were compared");
}

void test_inference_matches_training() {
    for (bool residual : {false, true}) {
        std::vector<std::vector<vmg::Position>> positions;
        const Dataset data = sample_data(4, 15, &positions);
        Model<float> model;
        model.create(5);
        model.residual = residual;
        for (float& w : model.head3.w) w *= 10;
        Pool pool(3);
        BatchRunner<float> runner(model, pool);
        std::vector<uint32_t> batch(data.samples.size());
        std::iota(batch.begin(), batch.end(), 0u);
        std::vector<float> outputs;
        runner.run(data, batch, 0.5, nullptr, &outputs);
        double worst = 0, spread = 0;
        std::size_t n = 0;
        for (std::size_t v = 0; v < positions.size(); ++v) {
            const NetTables tables(*data.tables[v], model);
            NetEvaluator evaluator(tables);
            for (const vmg::Position& p : positions[v]) {
                const double cp = evaluator.evaluate(p);
                worst = std::max(worst, std::fabs(cp - outputs[n] * kCentipawnsPerLogit));
                spread = std::max(spread, std::fabs(cp));
                ++n;
            }
        }
        std::printf("search vs. training forward (residual %d): max difference %.2f cp, values up to %.0f cp\n",
                    residual, worst, spread);
        check(worst <= 1.5 && spread > 5, "search evaluates exactly what training trains");
    }
}

void test_symmetries() {
    Model<float> model;
    model.create(11);
    for (float& w : model.head3.w) w *= 10;
    std::mt19937_64 rng(17);
    double worst_color = 0, worst_order = 0;
    for (int n = 0; n < 40; ++n) {
        const vmg::Variant v = n == 0 ? vmg::standard_chess() : random_variant(500 + static_cast<uint64_t>(n));
        const VariantTables t(v);
        vmg::Position p;
        std::vector<uint64_t> history;
        if (!random_opening(t, 6, rng, p, history)) continue;
        const NetTables nets(t, model);
        NetEvaluator eval(nets);

        // Farben tauschen + Brett spiegeln + anderer am Zug
        vmg::Position mirrored;
        mirrored.side = vmg::other(p.side);
        for (int sq = 0; sq < t.squares; ++sq) {
            const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
            if (c.empty()) continue;
            const int to = (t.height - 1 - sq / t.width) * t.width + sq % t.width;
            mirrored.cells[static_cast<std::size_t>(to)] = vmg::Cell{c.type, vmg::other(c.color), c.moved};
        }
        worst_color = std::max(worst_color, std::fabs(1.0 * eval.evaluate(p) - eval.evaluate(mirrored)));

        // Figurentypen umnummerieren: nur die Regeln zaehlen, nicht die Nummer
        std::vector<int> order(v.types.size());
        std::iota(order.begin(), order.end(), 0);
        std::shuffle(order.begin(), order.end(), rng);
        vmg::Variant shuffled = v;
        for (std::size_t old = 0; old < order.size(); ++old)
            shuffled.types[static_cast<std::size_t>(order[old])] = v.types[old];
        for (vmg::Placement& s : shuffled.white_start) s.type = order[static_cast<std::size_t>(s.type)];
        shuffled.finalize();
        vmg::Position renamed = p;
        for (int sq = 0; sq < t.squares; ++sq) {
            vmg::Cell& c = renamed.cells[static_cast<std::size_t>(sq)];
            if (!c.empty()) c.type = static_cast<int8_t>(order[static_cast<std::size_t>(c.type)]);
        }
        const VariantTables shuffled_tables(shuffled);
        const NetTables shuffled_nets(shuffled_tables, model);
        NetEvaluator shuffled_eval(shuffled_nets);
        worst_order = std::max(worst_order, std::fabs(1.0 * eval.evaluate(p) - shuffled_eval.evaluate(renamed)));
    }
    std::printf("symmetries: colour swap differs by %.0f cp, renumbering piece types by %.0f cp\n", worst_color,
                worst_order);
    check(worst_color <= 1, "colour-swapped mirror position has the same value");
    check(worst_order <= 1, "piece type numbering does not matter");
}

void test_variant_text() {
    for (uint64_t seed = 1; seed <= 300; ++seed) {
        const vmg::Variant v = random_variant(seed);
        check(v.validate().empty(), "random variant is valid");
        vmg::Variant back;
        std::string error;
        check(variant_from_text(variant_to_text(v), back, error), "variant text can be read: " + error);
        check(variant_to_text(back) == variant_to_text(v), "variant text round trip");
        check(variant_to_text(random_variant(seed)) == variant_to_text(v), "same seed, same variant");
    }
    vmg::Variant bad;
    std::string error;
    check(!variant_from_text("variant 99 8 2 1", bad, error), "bad text is rejected");
}

// Die Handbewertung des Computers ohne Netz: ohne Sperr- und Abwehrfelder ist sie
// genau die alte (die Netze rechnen mit ihr als Vorgabe und duerfen sich nicht
// aendern), mit ihnen kommt die Beweglichkeit dazu.
void test_rules_eval() {
    std::mt19937_64 rng(11);
    int walled = 0, differs = 0;
    for (uint64_t seed = 1; seed <= 120; ++seed) {
        vmg::Variant v = seed == 1 ? vmg::standard_chess() : random_variant(seed);
        std::mt19937_64 extra(seed * 5 + 1);
        if (seed % 2 == 0) extend_variant(v, extra);
        VariantTables tables(v);
        const bool has_walls = v.has_blocks || v.has_wards;
        walled += has_walls;
        for (int n = 0; n < 4; ++n) {
            vmg::Position p;
            std::vector<uint64_t> history;
            if (!random_opening(tables, 2 + static_cast<int>(rng() % 12), rng, p, history)) continue;
            const int plain = handcrafted_eval(tables, p), rules = rules_eval(tables, p);
            if (!has_walls) check(rules == plain, "without walls the rules evaluation is the old one");
            tables.wall_mobility = 0;
            tables.wall_ward = 0;
            check(rules_eval(tables, p) == plain, "mobility weight 0 gives the old evaluation");
            tables.wall_mobility = 10;
            tables.wall_ward = 10;
            if (has_walls) differs += rules != plain;
            check(std::abs(rules - plain) < 2500, "the wall terms stay small");
        }
    }
    check(walled > 5, "the test covers variants with walls");
    check(differs > 20, "walls change the evaluation");
}

void test_search() {
    // Matt in einem Zug: Dame h5 x f7 (Schaefermatt)
    const VariantTables t(vmg::standard_chess());
    vmg::Position p;
    std::string error;
    check(vmg::parse_fen("r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4", p, error), error);
    HandEvaluator hand(t);
    Searcher searcher(t, hand);
    Limits limits;
    limits.max_depth = 3;
    SearchResult r = searcher.search(p, limits, {});
    check(r.found && vmg::to_uci(r.best) == "h5f7" && r.score > kMate - 10, "finds mate in one: " + vmg::to_uci(r.best));

    // Auf zufaelligen Varianten nur legale Zuege, auch bei Knotengrenze
    std::mt19937_64 rng(23);
    int searched = 0;
    for (uint64_t seed = 900; seed < 960; ++seed) {
        const VariantTables vt(random_variant(seed));
        HandEvaluator e(vt);
        Searcher s(vt, e);
        vmg::Position q;
        std::vector<uint64_t> history;
        if (!random_opening(vt, 5, rng, q, history)) continue;
        for (int ply = 0; ply < 12 && vmg::status(vt.v, q) == vmg::Status::Ongoing; ++ply) {
            Limits l;
            l.max_depth = 4;
            l.max_nodes = 1500;
            const SearchResult found = s.search(q, l, history);
            bool legal = false;
            for (const vmg::Move& m : vmg::legal_moves(vt.v, q)) legal = legal || m.same_as(found.best);
            check(found.found && legal, "search returns a legal move");
            history.push_back(position_hash(vt, q));
            q = vmg::apply_move(vt.v, q, found.best);
            ++searched;
        }
    }
    std::printf("search: %d searches on random variants returned legal moves\n", searched);
}

// ---------------------------------------------------------------- Taktik

void test_static_exchange() {
    const VariantTables t(vmg::standard_chess());
    // Werte kommen aus den Regeln - deshalb in diesen Werten rechnen
    const int pawn = t.value[5], rook = t.value[2], queen = t.value[1], bishop = t.value[3];
    struct Case {
        const char* fen;
        const char* move;
        int expected;
        const char* what;
    };
    const Case cases[] = {
        {"4k3/8/8/3p4/4P3/8/8/4K3 w - - 0 1", "e4d5", pawn, "free pawn"},
        {"4k3/8/4p3/3p4/4P3/8/8/4K3 w - - 0 1", "e4d5", 0, "defended pawn, equal trade"},
        {"4k3/8/4p3/3p4/8/8/8/3QK3 w - - 0 1", "d1d5", pawn - queen, "queen takes a defended pawn"},
        {"3rk3/3r4/8/3p4/8/8/3R4/3RK3 w - - 0 1", "d2d5", pawn - rook, "rooks behind each other (x-ray)"},
        {"3rk3/8/8/3p4/8/8/3R4/3RK3 w - - 0 1", "d2d5", pawn, "two attackers against one defender"},
        {"4k3/8/8/8/3q4/8/1B6/4K3 w - - 0 1", "b2d4", queen, "bishop wins an undefended queen"},
        {"4k3/8/8/4p3/3q4/8/1B6/4K3 w - - 0 1", "b2d4", queen - bishop, "bishop takes a defended queen"},
        {"8/8/3k4/3p4/8/8/8/3RK3 w - - 0 1", "d1d5", pawn - rook, "the king recaptures"},
        {"8/8/3k4/3p4/8/8/3R4/3RK3 w - - 0 1", "d2d5", pawn, "the king may not recapture a defended square"},
        {"4k3/8/8/8/8/2p5/8/1N2K3 w - - 0 1", "b1d2", pawn - t.value[4], "knight into a pawn attack, king recaptures"},
        {"4k3/8/8/8/8/2p5/8/1N5K w - - 0 1", "b1d2", -t.value[4], "knight moves into a pawn attack, nobody helps"},
    };
    for (const Case& c : cases) {
        vmg::Position p;
        std::string error;
        check(vmg::parse_fen(c.fen, p, error), error);
        PieceList pieces;
        pieces.build(t, p);
        bool found = false;
        for (const vmg::Move& m : vmg::legal_moves(t.v, p))
            if (vmg::to_uci(m) == c.move) {
                const int value = static_exchange(t, p, pieces, m);
                check(value == c.expected, std::string("exchange value: ") + c.what + " got " + std::to_string(value) +
                                               " expected " + std::to_string(c.expected));
                found = true;
            }
        check(found, std::string("move exists: ") + c.move);
    }
    // Angriffskarte gegen den Zuggenerator, auf Zufallsspielen
    std::mt19937_64 rng(31);
    long compared = 0, wrong = 0;
    for (uint64_t seed = 700; seed < 760; ++seed) {
        const VariantTables vt(random_variant(seed));
        vmg::Position p;
        std::vector<uint64_t> history;
        if (!random_opening(vt, 6, rng, p, history)) continue;
        PieceList pieces;
        pieces.build(vt, p);
        AttackMap attacks;
        attacks.build(vt, p, pieces);
        for (int sq = 0; sq < vt.squares; ++sq)
            for (int color = 0; color < 2; ++color) {
                const bool ours = attacks.count[static_cast<std::size_t>(color)][static_cast<std::size_t>(sq)] > 0;
                wrong += ours != vmg::is_attacked(vt.v, p, sq, static_cast<vmg::Color>(color));
                ++compared;
            }
    }
    std::printf("attack map vs. move generator: %ld squares compared, %ld mismatches\n", compared, wrong);
    check(wrong == 0, "attack map matches the move generator");
}

// ---------------------------------------------------------------- Fokus-Netz

PolicyDataset policy_sample(int variants, int per_variant) {
    PolicyDataset data;
    std::mt19937_64 rng(41);
    for (int n = 0; n < variants; ++n) {
        data.tables.push_back(std::make_unique<VariantTables>(n == 0 ? vmg::standard_chess()
                                                                     : random_variant(100 + static_cast<uint64_t>(n))));
        data.seeds.push_back(100 + static_cast<uint64_t>(n));
        const VariantTables& t = *data.tables.back();
        for (int made = 0, tries = 0; made < per_variant && tries < 200; ++tries) {
            vmg::Position p;
            std::vector<uint64_t> history;
            if (!random_opening(t, static_cast<int>(rng() % 14), rng, p, history)) continue;
            const std::vector<vmg::Move> legal = vmg::legal_moves(t.v, p);
            made += data.add(static_cast<uint32_t>(n), p, legal[rng() % legal.size()]);
        }
    }
    return data;
}

void test_policy_gradients() {
    const PolicyDataset data = policy_sample(3, 5);
    std::vector<uint32_t> batch(data.examples.size());
    std::iota(batch.begin(), batch.end(), 0u);
    PolicyModel<double> model;
    model.create(7);
    for (double& w : model.output.w) w *= 3;
    Pool pool(2);
    PolicyRunner<double> runner(model, pool);
    auto parameters = model.parameters();
    std::vector<std::vector<double>> gradient;
    runner.run(data, batch, &gradient);
    std::mt19937_64 rng(3);
    int compared = 0, bad = 0, meaningful = 0;
    double worst = 0;
    for (std::size_t t = 0; t < parameters.size(); ++t) {
        std::vector<std::size_t> order(parameters[t]->size());
        std::iota(order.begin(), order.end(), std::size_t(0));
        const std::size_t top = std::min<std::size_t>(6, order.size());
        std::partial_sort(order.begin(), order.begin() + static_cast<long>(top), order.end(),
                          [&](std::size_t a, std::size_t b) { return std::fabs(gradient[t][a]) > std::fabs(gradient[t][b]); });
        std::vector<std::size_t> picks(order.begin(), order.begin() + static_cast<long>(top));
        for (int i = 0; i < 3; ++i) picks.push_back(rng() % parameters[t]->size());
        double largest = 0;
        for (std::size_t i : picks) {
            double& w = (*parameters[t])[i];
            const double original = w, h = 1e-6;
            w = original + h;
            const double up = runner.run(data, batch, nullptr).loss / batch.size();
            w = original - h;
            const double down = runner.run(data, batch, nullptr).loss / batch.size();
            w = original;
            const double numeric = (up - down) / (2 * h);
            const double difference = std::fabs(numeric - gradient[t][i]);
            const double relative = difference / std::max({std::fabs(numeric), std::fabs(gradient[t][i]), 1e-7});
            ++compared;
            largest = std::max(largest, std::fabs(gradient[t][i]));
            if (relative > 1e-4 && difference > 2e-9) {
                ++bad;
                std::printf("  parameter %zu[%zu]: analytic %.10g numeric %.10g\n", t, i, gradient[t][i], numeric);
            } else if (std::fabs(numeric) > 1e-6) {
                ++meaningful;
                worst = std::max(worst, relative);
            }
        }
        check(largest > 0, "policy gradient reaches parameter list " + std::to_string(t));
    }
    std::printf("policy gradient check: %d weights compared, %d mismatches; worst relative error %.2g\n", compared, bad,
                worst);
    check(bad == 0, "policy backpropagation matches numerical gradients");
    check(meaningful > compared / 4 && worst < 1e-4, "enough clearly non-zero policy gradients were compared");
}

// Die Suche rechnet mit Tabellen - dasselbe Ergebnis wie das Training?
void test_policy_tables_match_training() {
    const PolicyDataset data = policy_sample(5, 8);
    std::vector<uint32_t> batch(data.examples.size());
    std::iota(batch.begin(), batch.end(), 0u);
    PolicyModel<float> model;
    model.create(13);
    for (float& w : model.output.w) w *= 3;
    Pool pool(3);
    PolicyRunner<float> runner(model, pool);
    const double trained = runner.run(data, batch, nullptr).loss;
    double searched = 0, spread = 0;
    for (const PolicyExample& e : data.examples) {
        const VariantTables& t = *data.tables[e.variant];
        const PolicyTables tables(t, model);
        const vmg::Position p = data.position(e);
        MoveContext context;
        context.build(t, p);
        std::vector<vmg::Move> moves;
        for (uint32_t k = 0; k < e.moves; ++k) moves.push_back(data.moves[e.first_move + k].move());
        std::vector<float> logit(moves.size());
        tables.score(p, context, moves.data(), static_cast<int>(moves.size()), logit.data());
        const float highest = *std::max_element(logit.begin(), logit.end());
        double sum = 0;
        for (float value : logit) sum += std::exp(value - highest);
        searched += -(logit[e.best] - highest - std::log(sum));
        spread = std::max(spread, static_cast<double>(highest - *std::min_element(logit.begin(), logit.end())));
    }
    std::printf("policy tables vs. training: loss %.5f vs %.5f (logit spread up to %.2f)\n", searched, trained, spread);
    check(std::fabs(searched - trained) < 1e-3 * std::max(1.0, trained) && spread > 0.5,
          "search scores moves exactly as training does");
}

void test_policy_file_and_records() {
    PolicyModel<float> model, loaded;
    model.create(17);
    const std::string path = "/tmp/test_gnn_policy_" + std::to_string(getpid()) + ".pol";
    check(model.save(path) && loaded.load(path), "policy net can be saved and loaded");
    bool same = true;
    auto a = model.parameters(), b = loaded.parameters();
    for (std::size_t i = 0; i < a.size(); ++i) same = same && *a[i] == *b[i];
    check(same, "loaded policy net is identical");
    std::remove(path.c_str());

    const std::string prefix = "/tmp/test_gnn_moves_" + std::to_string(getpid());
    const VariantTables t(vmg::standard_chess());
    std::vector<char> bytes;
    vmg::Position p = vmg::start_position(t.v);
    const std::vector<vmg::Move> legal = vmg::legal_moves(t.v, p);
    encode_move_record(1, p, t.squares, legal[3], bytes);
    vmg::Move impossible = legal[3];
    impossible.to = 36;
    encode_move_record(1, p, t.squares, impossible, bytes); // unmoeglicher Zug wird verworfen
    bytes.insert(bytes.end(), {1, 0, 0});                   // abgeschnittenes Ende
    std::FILE* f = std::fopen((prefix + ".moves").c_str(), "wb");
    std::fwrite(bytes.data(), 1, bytes.size(), f);
    std::fclose(f);
    f = std::fopen((prefix + ".variants").c_str(), "w");
    std::fprintf(f, "1\t%s\n", variant_to_text(t.v).c_str());
    std::fclose(f);
    PolicyDataset data;
    std::string error;
    check(load_policy_data(prefix, data, error) && data.examples.size() == 1, "move records can be read: " + error);
    if (data.examples.size() == 1)
        check(data.moves[data.examples[0].first_move + data.examples[0].best].move().same_as(legal[3]),
              "the teacher move survives");
    std::remove((prefix + ".moves").c_str());
    std::remove((prefix + ".variants").c_str());
}

// Jede Kombination der Suchverfahren muss erlaubte Zuege liefern.
void test_search_options() {
    SearchOptions parsed;
    check(SearchOptions::parse("standard,-nmp", parsed) && parsed.lmr && !parsed.nmp, "options: remove one");
    check(SearchOptions::parse("standard,pmin=1,-pprune", parsed) && parsed.policy_min_depth == 1 &&
              !parsed.policy_prune && parsed.policy_lmr,
          "options: policy settings");
    check(SearchOptions::parse("see,lmp", parsed) && parsed.see && parsed.lmp && !parsed.lmr, "options: list");
    check(!SearchOptions::parse("see,quatsch", parsed), "unknown option is refused");

    PolicyModel<float> model;
    model.create(23);
    std::mt19937_64 rng(47);
    int searched = 0, mates = 0;
    const VariantTables chess(vmg::standard_chess());
    vmg::Position mate;
    std::string error;
    check(vmg::parse_fen("r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4", mate, error), error);
    for (const char* name : {"classic", "see", "history", "lmr", "lmp", "nmp", "rfp", "futility", "standard"}) {
        SearchOptions options;
        check(SearchOptions::parse(name, options), name);
        for (int with_policy = 0; with_policy < 2; ++with_policy) {
            const PolicyTables chess_policy(chess, model);
            options.policy = with_policy ? &chess_policy : nullptr;
            HandEvaluator hand(chess);
            Searcher mater(chess, hand, 16, options);
            Limits limits;
            limits.max_depth = 4;
            const SearchResult r = mater.search(mate, limits, {});
            mates += r.found && vmg::to_uci(r.best) == "h5f7";
            for (uint64_t seed = 930; seed < 945; ++seed) {
                const VariantTables vt(random_variant(seed));
                const PolicyTables tables(vt, model);
                options.policy = with_policy ? &tables : nullptr;
                HandEvaluator e(vt);
                Searcher s(vt, e, 14, options);
                vmg::Position q;
                std::vector<uint64_t> history;
                if (!random_opening(vt, 5, rng, q, history)) continue;
                for (int ply = 0; ply < 6 && vmg::status(vt.v, q) == vmg::Status::Ongoing; ++ply) {
                    Limits l;
                    l.max_depth = 5;
                    l.max_nodes = 2500;
                    const SearchResult found = s.search(q, l, history);
                    bool legal = false;
                    for (const vmg::Move& m : vmg::legal_moves(vt.v, q)) legal = legal || m.same_as(found.best);
                    check(found.found && legal, std::string("legal move with ") + name);
                    history.push_back(position_hash(vt, q));
                    q = vmg::apply_move(vt.v, q, found.best);
                    ++searched;
                }
            }
        }
    }
    std::printf("search options: %d searches legal, mate in one found by %d of 18 setups\n", searched, mates);
    check(mates == 18, "every search setup finds the mate in one");
}

void test_levels() {
    std::mt19937_64 rng(53);
    int moves = 0;
    for (uint64_t seed = 960; seed < 975; ++seed) {
        const VariantTables vt(random_variant(seed));
        HandEvaluator e(vt);
        Searcher s(vt, e, 14);
        vmg::Position q;
        std::vector<uint64_t> history;
        if (!random_opening(vt, 4, rng, q, history)) continue;
        for (int ply = 0; ply < 10 && vmg::status(vt.v, q) == vmg::Status::Ongoing; ++ply) {
            Limits l;
            l.max_nodes = 3000;
            const Level level = static_cast<Level>(ply % 3);
            const SearchResult r = choose_move(s, vt, q, history, level, l, rng);
            bool legal = false;
            for (const vmg::Move& m : vmg::legal_moves(vt.v, q)) legal = legal || m.same_as(r.best);
            check(r.found && legal, std::string("level returns a legal move: ") + level_name(level));
            history.push_back(position_hash(vt, q));
            q = vmg::apply_move(vt.v, q, r.best);
            ++moves;
        }
    }
    // Auch die schwaechste Stufe nimmt ein Matt in einem Zug
    const VariantTables chess(vmg::standard_chess());
    vmg::Position mate;
    std::string error;
    check(vmg::parse_fen("r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4", mate, error), error);
    HandEvaluator hand(chess);
    Searcher searcher(chess, hand);
    for (Level level : {Level::Beginner, Level::Intermediate, Level::Strong}) {
        Limits l;
        l.max_nodes = 20000;
        const std::vector<uint64_t> long_game(20, 1); // nach der Eroeffnung
        const SearchResult r = choose_move(searcher, chess, mate, long_game, level, l, rng);
        check(vmg::to_uci(r.best) == "h5f7", std::string("level takes the mate: ") + level_name(level));
    }
    Level level;
    check(parse_level("mittel", level) && level == Level::Intermediate && !parse_level("profi", level), "level names");
    std::printf("levels: %d moves legal, all levels take a mate in one\n", moves);
}

} // namespace

int main() {
    test_variant_text();
    test_gradients();
    test_inference_matches_training();
    test_symmetries();
    test_rules_eval();
    test_search();
    test_static_exchange();
    test_policy_gradients();
    test_policy_tables_match_training();
    test_policy_file_and_records();
    test_search_options();
    test_levels();
    std::printf(failures ? "%d FAILURES\n" : "ALL GENERALIZED-NNUE TESTS PASSED\n", failures);
    return failures ? 1 : 0;
}
