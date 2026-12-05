// Training des RuleNNUE.
//
//   train --data data/runde1 [--data data/runde2] --out netz.gnn
//         [--epochs 12] [--threads 4] [--residual 1] [--lambda 0.5]
//
// Zwei Pruefmengen:
//   "neue Spiele": jede 10. Variante wird komplett zurueckgehalten - misst, ob
//                  das Netz auf nie gesehenen Regeln funktioniert,
//   "bekannte Spiele": 3 % der Stellungen aus Trainingsvarianten.
// Verglichen wird immer mit der Handbewertung (mit bestmoeglicher Skalierung).
//
// Weitertrainieren eines Netzes auf EINEM Spiel (pipeline.py):
//   train --data D [--data D2] --val V [--val V2] --init start.gnn --out neu.gnn
//         [--lr 0.0003] [--epochs 8]
// Dann ist die Pruefmenge genau --val (ganze Partien, die nicht trainiert
// werden), und gespeichert wird die beste Fassung - auch das unveraenderte
// Startnetz, falls kein Durchgang besser ist.
// Letzte Zeile: TRAIN initial=.. best=.. epoch=.. positions=.. val_positions=..

#if defined(__x86_64__) || defined(__i386__) || defined(_M_X64)
#include <pmmintrin.h>
#include <xmmintrin.h>
#endif

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <numeric>
#include <random>

#include "data_io.h"
#include "trainer.h"

using namespace gnn;

namespace {

// Denormale Zahlen (winzige Gradienten) bremsen die CPU um ein Vielfaches.
void flush_denormals_to_zero() {
#if defined(__x86_64__) || defined(__i386__) || defined(_M_X64)
    _MM_SET_FLUSH_ZERO_MODE(_MM_FLUSH_ZERO_ON);
    _MM_SET_DENORMALS_ZERO_MODE(_MM_DENORMALS_ZERO_ON);
#elif defined(__aarch64__)
    uint64_t control = 0;
    __asm__ __volatile__("mrs %0, fpcr" : "=r"(control));
    control |= uint64_t(1) << 24; // FZ: Ein- und Ausgaben wie 0 behandeln
    __asm__ __volatile__("msr fpcr, %0" : : "r"(control));
#endif
}

constexpr std::size_t kBlock = 64;       // Stellungen derselben Variante am Stueck
constexpr std::size_t kBlocksPerBatch = 24;

// Fehler gegen das Partieergebnis / gegen das Mischziel fuer die Handbewertung
// mit Skalierung k: p = sigmoid(k * Handwert / 400)
std::pair<double, double> hand_loss(const Dataset& d, const std::vector<uint32_t>& set, double k, double lambda) {
    double target_sum = 0, result_sum = 0;
    for (uint32_t i : set) {
        const Sample& s = d.samples[i];
        const double p = 1.0 / (1.0 + std::exp(-k * s.hand_logit));
        const double result = s.result / 2.0;
        const double target = lambda / (1.0 + std::exp(-s.score / static_cast<double>(kCentipawnsPerLogit))) +
                              (1.0 - lambda) * result;
        target_sum += (p - target) * (p - target);
        result_sum += (p - result) * (p - result);
    }
    const double n = std::max<std::size_t>(1, set.size());
    return {target_sum / n, result_sum / n};
}

double fit_scale(const Dataset& d, const std::vector<uint32_t>& set, double lambda) {
    double low = 0.05, high = 6.0;
    for (int i = 0; i < 40; ++i) {
        const double a = low + (high - low) / 3, b = high - (high - low) / 3;
        if (hand_loss(d, set, a, lambda).first < hand_loss(d, set, b, lambda).first) high = b;
        else low = a;
    }
    return (low + high) / 2;
}

std::pair<double, double> net_loss(BatchRunner<float>& runner, const Dataset& d, const std::vector<uint32_t>& set,
                                   double lambda) {
    // nach Variante sortiert, damit jede Tabellenzeile oft wiederverwendet wird
    std::vector<uint32_t> sorted = set;
    std::stable_sort(sorted.begin(), sorted.end(),
                     [&](uint32_t a, uint32_t b) { return d.samples[a].variant < d.samples[b].variant; });
    double loss = 0, result = 0;
    for (std::size_t first = 0; first < sorted.size(); first += kBlock * kBlocksPerBatch) {
        const std::vector<uint32_t> batch(sorted.begin() + static_cast<long>(first),
                                          sorted.begin() + static_cast<long>(std::min(sorted.size(),
                                                                                      first + kBlock * kBlocksPerBatch)));
        const BatchResult r = runner.run(d, batch, lambda, nullptr);
        loss += r.loss;
        result += r.result_loss;
    }
    const double n = std::max<std::size_t>(1, set.size());
    return {loss / n, result / n};
}

} // namespace

int main(int argc, char** argv) {
    flush_denormals_to_zero(); // vor dem ersten Thread: neue Threads erben die Einstellung

    std::vector<std::string> prefixes, validation_prefixes;
    std::string out, init;
    int epochs = 12, threads = 4;
    bool residual = true, keep_last = false;
    double lambda = 0.5, lr = 1.5e-3;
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
        else if (a == "--residual") residual = std::stoi(v) != 0;
        else if (a == "--lambda") lambda = std::stod(v);
        else if (a == "--lr") lr = std::stod(v);
        // fuer Versuche: die LETZTE Fassung speichern - ob sie besser ist, zeigen
        // dann Partien (bei verschiedenem --lambda sind die Pruffehler nicht
        // vergleichbar)
        else if (a == "--keep-last") keep_last = std::stoi(v) != 0;
        else { std::fprintf(stderr, "unknown option %s\n", a.c_str()); return 1; }
    }
    if (prefixes.empty() || out.empty()) {
        std::fprintf(stderr, "usage: train --data PREFIX [--data PREFIX] --out FILE\n");
        return 1;
    }

    Dataset data;
    for (const std::string& prefix : prefixes) {
        std::string error;
        if (!load_dataset(prefix, data, error)) {
            std::fprintf(stderr, "%s\n", error.c_str());
            return 1;
        }
    }
    const uint32_t first_validation = static_cast<uint32_t>(data.samples.size());
    const bool own_validation = !validation_prefixes.empty();
    for (const std::string& prefix : validation_prefixes) {
        std::string error;
        if (!load_dataset(prefix, data, error)) {
            std::fprintf(stderr, "%s\n", error.c_str());
            return 1;
        }
    }
    std::printf("%zu positions from %zu variants\n", data.samples.size(), data.tables.size());

    std::mt19937_64 rng(12345);
    std::vector<uint32_t> unseen, seen;
    std::vector<std::vector<uint32_t>> training(data.tables.size());
    for (uint32_t i = 0; i < data.samples.size(); ++i) {
        const uint32_t variant = data.samples[i].variant;
        if (own_validation) {
            if (i >= first_validation) unseen.push_back(i);
            else training[variant].push_back(i);
        } else if (data.seeds[variant] % 10 == 0) unseen.push_back(i);
        else if (rng() % 100 < 3) seen.push_back(i);
        else training[variant].push_back(i);
    }
    std::vector<uint32_t> all_training;
    for (const auto& list : training) all_training.insert(all_training.end(), list.begin(), list.end());
    if (all_training.empty() || unseen.empty()) {
        std::fprintf(stderr, "not enough data (need training and held-out positions)\n");
        return 1;
    }
    if (own_validation) {
        // nur zur Anzeige: ein Teil der Trainingsstellungen, um Auswendiglernen zu sehen
        seen = all_training;
        std::shuffle(seen.begin(), seen.end(), rng);
        seen.resize(std::min<std::size_t>(seen.size(), 20000));
    }
    std::vector<uint32_t> fit_set = all_training;
    std::shuffle(fit_set.begin(), fit_set.end(), rng);
    fit_set.resize(std::min<std::size_t>(fit_set.size(), 100000));
    const double scale = fit_scale(data, fit_set, lambda);
    const auto hand_unseen = hand_loss(data, unseen, scale, lambda);
    const auto hand_seen = hand_loss(data, seen, scale, lambda);
    std::printf("training %zu | held out: %zu from new games, %zu from known games\n", all_training.size(),
                unseen.size(), seen.size());
    std::printf("handcrafted baseline (scale %.2f): new games target %.5f result %.5f | known games target %.5f result %.5f\n",
                scale, hand_unseen.first, hand_unseen.second, hand_seen.first, hand_seen.second);

    Model<float> model;
    model.create(2026);
    model.residual = residual;
    if (!init.empty() && !model.load(init)) {
        std::fprintf(stderr, "cannot load %s\n", init.c_str());
        return 1;
    }

    Pool pool(threads);
    BatchRunner<float> runner(model, pool);
    auto parameters = model.parameters();
    Gradients<float> gradient = zero_gradients(model), m = zero_gradients(model), v = zero_gradients(model);
    const double beta1 = 0.9, beta2 = 0.999;
    long step = 0;

    const std::size_t steps_per_epoch = std::max<std::size_t>(1, all_training.size() / (kBlock * kBlocksPerBatch));
    const double total_steps = static_cast<double>(steps_per_epoch) * epochs;
    double best = 1e9, initial = 0;
    int best_epoch = 0;
    if (!init.empty()) {
        // Das Startnetz ist die erste "beste" Fassung: Weitertrainieren darf nie schlechter speichern.
        initial = best = net_loss(runner, data, unseen, lambda).first;
        if (!model.save(out)) { std::fprintf(stderr, "cannot write %s\n", out.c_str()); return 1; }
        std::printf("start net: held-out target loss %.5f\n", initial);
    }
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
        double loss = 0;
        std::size_t count = 0;
        std::vector<uint32_t> batch;
        for (std::size_t b = 0; b < blocks.size(); ++b) {
            batch.insert(batch.end(), blocks[b].begin(), blocks[b].end());
            if (batch.size() < kBlock * kBlocksPerBatch && b + 1 < blocks.size()) continue;
            const BatchResult r = runner.run(data, batch, lambda, &gradient);
            loss += r.loss;
            count += batch.size();
            batch.clear();
            ++step;
            const double progress = std::min(1.0, step / total_steps);
            const double rate = lr * (0.05 + 0.95 * 0.5 * (1.0 + std::cos(3.14159265358979 * progress))) *
                                std::min(1.0, step / 50.0);
            const double c1 = 1.0 - std::pow(beta1, step), c2 = 1.0 - std::pow(beta2, step);
            for (std::size_t t = 0; t < parameters.size(); ++t) {
                std::vector<float>& w = *parameters[t];
                for (std::size_t i = 0; i < w.size(); ++i) {
                    const float g = gradient[t][i];
                    m[t][i] = static_cast<float>(beta1) * m[t][i] + static_cast<float>(1 - beta1) * g;
                    v[t][i] = static_cast<float>(beta2) * v[t][i] + static_cast<float>(1 - beta2) * g * g;
                    w[i] -= static_cast<float>(rate * (m[t][i] / c1) / (std::sqrt(v[t][i] / c2) + 1e-8));
                }
            }
        }
        const auto on_new = net_loss(runner, data, unseen, lambda);
        const auto on_known = net_loss(runner, data, seen, lambda);
        const bool improved = on_new.first < best;
        if (improved) {
            best = on_new.first;
            best_epoch = epoch;
        }
        if ((improved || keep_last) && !model.save(out)) {
            std::fprintf(stderr, "cannot write %s\n", out.c_str());
            return 1;
        }
        std::printf("epoch %2d: train %.5f | new games target %.5f result %.5f | known games target %.5f result %.5f%s  (%.0f s)\n",
                    epoch, loss / std::max<std::size_t>(1, count), on_new.first, on_new.second, on_known.first,
                    on_known.second, improved ? "  -> saved" : "",
                    std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count());
        std::fflush(stdout);
    }
    std::printf("best loss on new games %.5f (handcrafted %.5f) -> %s\n", best, hand_unseen.first, out.c_str());
    std::printf("TRAIN initial=%.5f best=%.5f epoch=%d positions=%zu val_positions=%zu hand=%.5f\n", initial, best,
                best_epoch, all_training.size(), unseen.size(), hand_unseen.first);
}
