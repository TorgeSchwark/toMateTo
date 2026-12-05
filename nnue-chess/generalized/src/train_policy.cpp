// Training des Fokus-Netzes: sagt den Zug voraus, den die (tiefere) Suche
// waehlt.
//
//   train_policy --data D [--data D2] [--val V] [--init start.pol] --out neu.pol
//                [--epochs 6] [--threads 4] [--lr 0.003] [--limit 0]
//
// Ohne --val wird jedes 10. Spiel komplett zurueckgehalten (nie gesehene
// Regeln). Gespeichert wird die beste Fassung auf den Pruefstellungen - mit
// --init auch das unveraenderte Startnetz, falls kein Durchgang besser ist.
// Gemessen wird, auf welchem Platz der Lehrerzug landet.
// Letzte Zeile: POLICY initial=.. best=.. epoch=.. top1=.. top3=.. rank=.. positions=.. val_positions=..

#if defined(__x86_64__) || defined(__i386__) || defined(_M_X64)
#include <pmmintrin.h>
#include <xmmintrin.h>
#endif

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <numeric>
#include <random>

#include "policy_trainer.h"

using namespace gnn;

namespace {

constexpr std::size_t kBlock = 32, kBlocksPerBatch = 16; // 512 Stellungen je Schritt

void flush_denormals_to_zero() {
#if defined(__x86_64__) || defined(__i386__) || defined(_M_X64)
    _MM_SET_FLUSH_ZERO_MODE(_MM_FLUSH_ZERO_ON);
    _MM_SET_DENORMALS_ZERO_MODE(_MM_DENORMALS_ZERO_ON);
#elif defined(__aarch64__)
    uint64_t control = 0;
    __asm__ __volatile__("mrs %0, fpcr" : "=r"(control));
    control |= uint64_t(1) << 24;
    __asm__ __volatile__("msr fpcr, %0" : : "r"(control));
#endif
}

PolicyBatchResult evaluate(PolicyRunner<float>& runner, const PolicyDataset& d, const std::vector<uint32_t>& set) {
    std::vector<uint32_t> sorted = set;
    std::stable_sort(sorted.begin(), sorted.end(),
                     [&](uint32_t a, uint32_t b) { return d.examples[a].variant < d.examples[b].variant; });
    PolicyBatchResult total;
    for (std::size_t first = 0; first < sorted.size(); first += kBlock * kBlocksPerBatch) {
        const std::vector<uint32_t> batch(
            sorted.begin() + static_cast<long>(first),
            sorted.begin() + static_cast<long>(std::min(sorted.size(), first + kBlock * kBlocksPerBatch)));
        const PolicyBatchResult r = runner.run(d, batch, nullptr);
        total.loss += r.loss;
        total.top1 += r.top1;
        total.top3 += r.top3;
        total.rank += r.rank;
        total.count += r.count;
    }
    return total;
}

void report(const char* title, const PolicyBatchResult& r) {
    const double n = std::max(1L, r.count);
    std::printf("%s Fehler %.4f | Lehrerzug auf Platz 1: %.1f %%, unter den ersten 3: %.1f %%, mittlerer Platz %.2f\n",
                title, r.loss / n, 100.0 * r.top1 / n, 100.0 * r.top3 / n, r.rank / n);
}

// Zum Vergleich ohne Netz: Schlaege zuerst (wertvollstes Opfer, billigster
// Angreifer), ruhige Zuege in zufaelliger Reihenfolge.
double simple_order_rank(const PolicyDataset& d, const std::vector<uint32_t>& set) {
    double total = 0;
    for (uint32_t index : set) {
        const PolicyExample& e = d.examples[index];
        const VariantTables& t = *d.tables[e.variant];
        const vmg::Position p = d.position(e);
        auto key = [&](const vmg::Move& m) {
            const vmg::Cell victim = m.kind == vmg::Kind::Evolve || m.kind == vmg::Kind::Castle ? vmg::Cell{} : p.cells[static_cast<std::size_t>(m.to)];
            if (victim.empty() && m.promo < 0) return 0;
            const int gain = victim.empty() ? 0 : t.value[static_cast<std::size_t>(victim.type)];
            return 1'000'000 + 16 * gain -
                   t.value[static_cast<std::size_t>(p.cells[static_cast<std::size_t>(m.from)].type)];
        };
        const int best = key(d.moves[e.first_move + e.best].move());
        int better = 0, equal = 0;
        for (uint32_t k = 0; k < e.moves; ++k) {
            const int other = key(d.moves[e.first_move + k].move());
            better += other > best;
            equal += other == best;
        }
        total += better + (equal + 1) / 2.0;
    }
    return total / std::max<std::size_t>(1, set.size());
}

} // namespace

int main(int argc, char** argv) {
    flush_denormals_to_zero();
    std::vector<std::string> prefixes, validation_prefixes;
    std::string out, init;
    int epochs = 6, threads = 4;
    double lr = 3e-3;
    std::size_t limit = 0;
    for (int i = 1; i < argc; ++i) {
        const std::string a = argv[i];
        if (i + 1 >= argc) { std::fprintf(stderr, "value missing for %s\n", a.c_str()); return 1; }
        const std::string v = argv[++i];
        if (a == "--data") prefixes.push_back(v);
        else if (a == "--val") validation_prefixes.push_back(v);
        else if (a == "--init") init = v;
        else if (a == "--out") out = v;
        else if (a == "--epochs") epochs = std::stoi(v);
        else if (a == "--threads") threads = std::stoi(v);
        else if (a == "--lr") lr = std::stod(v);
        else if (a == "--limit") limit = std::stoull(v);
        else { std::fprintf(stderr, "unknown option %s\n", a.c_str()); return 1; }
    }
    if (prefixes.empty() || out.empty()) {
        std::fprintf(stderr, "usage: train_policy --data PREFIX [--val PREFIX] [--init FILE] --out FILE\n");
        return 1;
    }

    PolicyDataset data;
    std::string error;
    for (const std::string& prefix : prefixes)
        if (!load_policy_data(prefix, data, error, limit)) { std::fprintf(stderr, "%s\n", error.c_str()); return 1; }
    const std::size_t first_validation = data.examples.size();
    for (const std::string& prefix : validation_prefixes)
        if (!load_policy_data(prefix, data, error, limit)) { std::fprintf(stderr, "%s\n", error.c_str()); return 1; }

    std::vector<uint32_t> held_out;
    std::vector<std::vector<uint32_t>> training(data.tables.size());
    for (uint32_t i = 0; i < data.examples.size(); ++i) {
        const uint32_t variant = data.examples[i].variant;
        const bool validation = validation_prefixes.empty() ? data.seeds[variant] % 10 == 0 : i >= first_validation;
        if (validation) held_out.push_back(i);
        else training[variant].push_back(i);
    }
    std::size_t training_count = 0;
    for (const auto& list : training) training_count += list.size();
    if (!training_count || held_out.empty()) {
        std::fprintf(stderr, "not enough data (need training and held-out positions)\n");
        return 1;
    }
    double average_moves = 0;
    for (uint32_t i : held_out) average_moves += data.examples[i].moves;
    average_moves /= static_cast<double>(held_out.size());
    std::printf("%zu Stellungen zum Lernen, %zu zum Pruefen aus %zu Spielen; im Schnitt %.1f erlaubte Zuege\n",
                training_count, held_out.size(), data.tables.size(), average_moves);
    const double simple = simple_order_rank(data, held_out);
    std::printf("ohne Netz (nur Schlaege vorn): mittlerer Platz %.2f\n", simple);

    PolicyModel<float> model;
    model.create(2026);
    if (!init.empty() && !model.load(init)) { std::fprintf(stderr, "cannot load %s\n", init.c_str()); return 1; }
    Pool pool(threads);
    PolicyRunner<float> runner(model, pool);
    auto parameters = model.parameters();
    std::vector<std::vector<float>> gradient, m, v;
    for (auto* p : parameters) {
        m.emplace_back(p->size(), 0.0f);
        v.emplace_back(p->size(), 0.0f);
    }

    double best = 1e30, initial = 0;
    int best_epoch = 0;
    PolicyBatchResult best_result;
    if (!init.empty()) {
        best_result = evaluate(runner, data, held_out);
        initial = best = best_result.loss / best_result.count;
        if (!model.save(out)) { std::fprintf(stderr, "cannot write %s\n", out.c_str()); return 1; }
        report("Ausgang:", best_result);
    }
    std::mt19937_64 rng(12345);
    const std::size_t steps_per_epoch = std::max<std::size_t>(1, training_count / (kBlock * kBlocksPerBatch));
    const double total_steps = static_cast<double>(steps_per_epoch) * epochs;
    long step = 0;
    const auto start = std::chrono::steady_clock::now();
    for (int epoch = 1; epoch <= epochs; ++epoch) {
        std::vector<std::vector<uint32_t>> blocks;
        for (auto& list : training) {
            std::shuffle(list.begin(), list.end(), rng);
            for (std::size_t first = 0; first < list.size(); first += kBlock)
                blocks.emplace_back(list.begin() + static_cast<long>(first),
                                    list.begin() + static_cast<long>(std::min(list.size(), first + kBlock)));
        }
        std::shuffle(blocks.begin(), blocks.end(), rng);
        PolicyBatchResult epoch_result;
        std::vector<uint32_t> batch;
        for (std::size_t b = 0; b < blocks.size(); ++b) {
            batch.insert(batch.end(), blocks[b].begin(), blocks[b].end());
            if (batch.size() < kBlock * kBlocksPerBatch && b + 1 < blocks.size()) continue;
            const PolicyBatchResult r = runner.run(data, batch, &gradient);
            epoch_result.loss += r.loss;
            epoch_result.count += r.count;
            batch.clear();
            ++step;
            const double progress = std::min(1.0, step / total_steps);
            const double rate = lr * (0.05 + 0.95 * 0.5 * (1.0 + std::cos(3.14159265358979 * progress))) *
                                std::min(1.0, step / 20.0);
            const double c1 = 1.0 - std::pow(0.9, step), c2 = 1.0 - std::pow(0.999, step);
            for (std::size_t t = 0; t < parameters.size(); ++t) {
                std::vector<float>& w = *parameters[t];
                for (std::size_t i = 0; i < w.size(); ++i) {
                    const float g = gradient[t][i];
                    m[t][i] = 0.9f * m[t][i] + 0.1f * g;
                    v[t][i] = 0.999f * v[t][i] + 0.001f * g * g;
                    w[i] -= static_cast<float>(rate * (m[t][i] / c1) / (std::sqrt(v[t][i] / c2) + 1e-8));
                }
            }
        }
        const PolicyBatchResult check = evaluate(runner, data, held_out);
        const double loss = check.loss / check.count;
        const bool improved = loss < best;
        if (improved) {
            best = loss;
            best_epoch = epoch;
            best_result = check;
            if (!model.save(out)) { std::fprintf(stderr, "cannot write %s\n", out.c_str()); return 1; }
        }
        char title[80];
        std::snprintf(title, sizeof(title), "Durchgang %d (gelernt %.4f, %.0f s)%s:", epoch,
                      epoch_result.loss / std::max(1L, epoch_result.count),
                      std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count(),
                      improved ? " -> gespeichert" : "");
        report(title, check);
        std::fflush(stdout);
    }
    const double n = std::max(1L, best_result.count);
    std::printf("POLICY initial=%.4f best=%.4f epoch=%d top1=%.2f top3=%.2f rank=%.3f simple=%.3f positions=%zu "
                "val_positions=%zu\n",
                initial, best, best_epoch, 100.0 * best_result.top1 / n, 100.0 * best_result.top3 / n,
                best_result.rank / n, simple, training_count, held_out.size());
}
