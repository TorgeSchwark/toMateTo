#pragma once
// Alpha-Beta-Suche fuer beliebige Varianten: iterative Vertiefung,
// Transpositionstabelle, Ruhesuche, Killer- und History-Sortierung.
// Die Bewertung ist austauschbar - so lassen sich Netz und Handbewertung mit
// genau derselben Suche vergleichen.
//
// Bei Spielen mit ueber hundert moeglichen Zuegen entscheidet, WELCHE Zweige
// ausgelassen oder flacher gerechnet werden. Jedes Verfahren dafuer ist
// einzeln zuschaltbar (SearchOptions), damit sich jedes in Partien messen
// laesst. Mit SearchOptions::classic() rechnet die Suche wie die erste Fassung.

#include <chrono>
#include <climits>
#include <cstdint>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include "encoding.h"
#include <array>
#include <atomic>

#include "model.h"
#include "movegen.h"
#include "policy.h"
#include "tactics.h"

namespace gnn {

constexpr int kMate = 100000;
constexpr int kMaxPly = 96;

struct Evaluator {
    virtual ~Evaluator() = default;
    virtual int evaluate(const vmg::Position& p) = 0; // Centibauern, Seite am Zug
};

struct HandEvaluator : Evaluator {
    explicit HandEvaluator(const VariantTables& tables) : t(tables) {}
    int evaluate(const vmg::Position& p) override { return rules_eval(t, p); }
    const VariantTables& t;
};

struct NetEvaluator : Evaluator {
    explicit NetEvaluator(const NetTables& tables) : net(tables) {}
    int evaluate(const vmg::Position& p) override {
        float globals[kGlobalDim];
        extract_features(net.tables(), p, features, globals);
        const float prior = net.residual() ? handcrafted_eval(net.tables(), p) / kCentipawnsPerLogit : 0.0f;
        const float logit = net.forward(features, globals, prior);
        return static_cast<int>(std::clamp(logit * kCentipawnsPerLogit, -30000.0f, 30000.0f));
    }
    const NetTables& net;
    std::vector<PieceFeature> features;
};

struct SearchOptions {
    bool see = false;      // Abtausch bewerten: Schlaege sortieren, schlechte kuerzen
    bool history = false;  // besseres Gedaechtnis fuer gute Zuege (Bonus und Malus, Konterzug)
    bool lmr = false;      // spaete Zuege je nach Tiefe und Nummer flacher rechnen
    bool lmp = false;      // bei kleiner Resttiefe spaete ruhige Zuege auslassen
    bool nmp = false;      // Nullzug: wer nichts tun muss und trotzdem gut steht, wird abgeschnitten
    bool rfp = false;      // Reverse Futility: weit ueber beta -> Ast beenden
    bool futility = false; // kurz vor dem Ende hoffnungslose ruhige Zuege auslassen
    bool qtt = false;        // Merktabelle auch in der Ruhesuche
    bool corr = false;       // Bewertung aus Erfahrung dieser Partie korrigieren (Correction History)
    bool aspiration = false; // an der Wurzel erst mit engem Fenster um den letzten Wert suchen
    bool iir = false;        // ohne Zug aus der Tabelle eine Tiefe weniger
    bool improving = false;  // steht die Seite besser als vor zwei Halbzuegen, wird weniger gekuerzt
    const PolicyTables* policy = nullptr; // Fokus-Netz (optional)
    // Das Fokus-Netz kostet je Knoten etwa so viel wie 4 Bewertungen. Darum
    // rechnet es erst, wenn weder Tabellenzug noch ein guter Schlag den Knoten
    // schon beendet hat. Die Voreinstellung ist die in Partien beste Variante
    // (README.md, "Das Fokus-Netz"): ab Resttiefe 1, beschneidet kraeftig.
    int policy_min_depth = 1;
    bool policy_prune = true; // klar schwaechere ruhige Zuege auslassen (braucht lmp)
    bool policy_lmr = true;   // Reduktion nach dem Abstand zum besten Zug
    bool policy_focus = true; // vom Netz sortiert: nur halb so viele ruhige Zuege ansehen
    // Sortierwert ruhiger Zuege: Netz * policy_weight + History / policy_history_divisor
    int policy_weight = 4096;
    int policy_history_divisor = 4;

    bool any() const {
        return see || history || lmr || lmp || nmp || rfp || futility || qtt || corr || aspiration || iir ||
               improving || policy;
    }
    static SearchOptions classic() { return {}; }
    static SearchOptions standard(); // die in Partien bewaehrte Auswahl
    // "classic", "standard", "all" oder eine Liste wie "see,history,lmr";
    // "standard,-nmp" nimmt einzelne wieder heraus. Fuer das Fokus-Netz:
    // "pmin=3", "pprune", "plmr", "pfocus" (mit "-" abschalten), "pw=4096",
    // "phd=4". false bei unbekannten Namen.
    static bool parse(const std::string& text, SearchOptions& out);
    std::string describe() const;
};

struct Limits {
    int max_depth = 64;
    uint64_t max_nodes = 0;     // 0 = unbegrenzt
    double max_seconds = 0.0;   // 0 = unbegrenzt
    double max_cpu_seconds = 0.0; // Rechenzeit dieses Threads - faire Messung auch auf vollem Rechner
};

struct SearchResult {
    bool found = false;
    vmg::Move best;
    int score = 0;
    int depth = 0;
    uint64_t nodes = 0;
};

uint64_t position_hash(const VariantTables& t, const vmg::Position& p);
double thread_cpu_seconds();

class Searcher {
public:
    Searcher(const VariantTables& tables, Evaluator& evaluator, int table_bits = 16);
    Searcher(const VariantTables& tables, Evaluator& evaluator, int table_bits, const SearchOptions& options);
    // history: Hashes der bisherigen Partiestellungen (Wiederholung = Remis)
    SearchResult search(const vmg::Position& root, const Limits& limits, const std::vector<uint64_t>& history);
    // Jeder Wurzelzug mit seinem genauen Wert bei fester Tiefe (fuer
    // abgeschwaechte Spielstufen und zum Beurteilen von Zuegen).
    std::vector<std::pair<vmg::Move, int>> score_moves(const vmg::Position& root, int depth,
                                                       const std::vector<uint64_t>& history, const Limits& limits);
    void clear();
    // Mehrere Kerne (Lazy SMP): Helfer suchen dieselbe Stellung und benutzen
    // die Merktabelle der Hauptsuche. Ein Eintrag kann dabei selten halb
    // geschrieben gelesen werden; Zuege daraus dienen nur zum Sortieren der
    // erzeugten erlaubten Zuege.
    void share_table_with(const Searcher& main) { table_ = main.table_; }
    void set_stop(const std::atomic<bool>* stop) { external_stop_ = stop; }
    // Analyse: search() laesst diese Wurzelzuege aus (fuer die zweit- und
    // drittbeste Linie) und rechnet auch mit nur einem Zug weiter. Die Liste
    // muss waehrend der Suche bestehen. nullptr = normales Spielen.
    void set_analysis(const std::vector<vmg::Move>* excluded) { analysis_ = excluded; }
    uint64_t searched_nodes() const { return nodes_; } // Knoten der letzten Suche
    const SearchOptions& options() const { return options_; }
    void set_options(const SearchOptions& options) { options_ = options; }

private:
    struct Entry {
        uint64_t key = 0;
        int32_t score = 0;
        int16_t depth = -1;
        uint8_t bound = 0; // 0 exakt, 1 untere, 2 obere Schranke
        uint8_t kind = 0;
        int16_t from = -1, to = -1, promo = -1;
        int16_t eval = kNoEval; // Bewertung der Stellung (spart die Berechnung beim naechsten Besuch)
    };
    static constexpr int16_t kNoEval = INT16_MIN;
    // Schluessel fuer die Korrektur: Bauern- und Koenigsstellung, Material
    struct Keys {
        uint64_t structure = 0, material = 0;
    };
    struct Scored {
        vmg::Move move;
        int order = 0;
        float logit = 0.0f; // Fokus-Netz
        int exchange = 0;   // Ergebnis der Abtauschbewertung, wenn sie negativ ist
        bool judged = false; // hat das Fokus-Netz diesen Zug bewertet?
        bool noisy = false;  // Schlag oder materialgewinnende Umwandlung
    };
    // Die Koenigsfelder der Seite am Zug - einmal je Knoten gesucht
    struct Royals {
        std::array<uint16_t, vmg::kMaxRoyalsPerSide * 4> square;
        int count = 0;
    };
    // Arbeitsspeicher je Tiefe im Baum
    struct Frame {
        std::vector<vmg::Move> scratch;
        std::vector<Scored> list;
        std::vector<vmg::Move> tried_quiet, tried_noisy;
        MoveContext context;
        bool has_context = false;
        float best_logit = 0.0f;
        int moved_type = -1, moved_to = -1; // Zug, der HIERHER gefuehrt hat
    };

    int negamax(const vmg::Position& p, int depth, int alpha, int beta, int ply, bool allow_null);
    int quiescence(const vmg::Position& p, int alpha, int beta, int ply, int qply);
    // Die Zuege mit Sortierwert - noch unsortiert, pick() holt den jeweils besten
    void generate(const vmg::Position& p, int ply, bool noisy_only, const Entry* tt_entry);
    // Stellt den besten Zug ab Stelle i an die Stelle i (wie stabiles Sortieren,
    // nur erst dann, wenn der Zug auch gebraucht wird)
    static void pick(std::vector<Scored>& list, std::size_t i);
    static void sort_from(std::vector<Scored>& list, std::size_t first);
    static constexpr std::size_t kPickMoves = 3;
    // vor Zug i aufrufen (i = 0, 1, 2, ...): danach steht der richtige an Stelle i
    static void next_move(std::vector<Scored>& list, std::size_t i);
    void find_royals(const vmg::Position& p, Royals& out) const;
    bool attacked(const vmg::Position& p, const Royals& royals) const;
    // Ist der pseudo-legale Zug m erlaubt? next: die Stellung danach.
    // checked: steht die ziehende Seite VOR dem Zug im Schach?
    bool legal_after(const vmg::Position& p, const vmg::Position& next, const vmg::Move& m, const Royals& royals,
                     bool checked) const;
    // bewertet die Zuege ab `first` mit dem Fokus-Netz und sortiert sie neu
    void apply_policy(const vmg::Position& p, int ply, std::size_t first);
    int order_value(const vmg::Position& p, Frame& frame, const vmg::Move& m, bool noisy, int ply,
                    int& exchange) const;
    bool is_noisy(const vmg::Position& p, const vmg::Move& m) const;
    bool has_officer(const vmg::Position& p) const;
    Keys structure_keys(const vmg::Position& p) const;
    int correction(const vmg::Position& p, const Keys& keys, int raw) const;
    void learn_correction(const vmg::Position& p, const Keys& keys, int difference, int depth);
    bool out_of_budget();
    void remember_cutoff(const vmg::Position& p, const vmg::Move& m, bool noisy, int depth, int ply);

    int& butterfly(const vmg::Move& m) { return history_score_[static_cast<std::size_t>(m.from * vmg::kMaxSquares + m.to)]; }
    std::size_t piece_to_index(int color, int type, int to) const {
        return static_cast<std::size_t>((color * vmg::kMaxTypes + type) * vmg::kMaxSquares + to);
    }
    std::size_t capture_index(int type, int to, int victim) const {
        return static_cast<std::size_t>((type * vmg::kMaxSquares + to) * (vmg::kMaxTypes + 1) + victim + 1);
    }

    const VariantTables& t_;
    Evaluator& eval_;
    SearchOptions options_;
    std::shared_ptr<std::vector<Entry>> table_;
    const std::atomic<bool>* external_stop_ = nullptr; // Helfer hoeren auf, wenn die Hauptsuche fertig ist
    const std::vector<vmg::Move>* analysis_ = nullptr; // siehe set_analysis()
    std::vector<uint64_t> path_;
    std::vector<int> history_score_;
    std::vector<int> piece_to_;
    std::vector<int> capture_history_;
    std::vector<vmg::Move> counter_;
    vmg::Move killers_[kMaxPly][2];
    std::unique_ptr<Frame[]> frames_;
    std::vector<int32_t> structure_correction_, material_correction_;
    std::array<int, kMaxPly + 2> stack_eval_{}; // korrigierte Bewertung je Halbzug (fuer "improving")

    Limits limits_;
    std::chrono::steady_clock::time_point start_;
    double cpu_start_ = 0.0;
    uint64_t nodes_ = 0;
    bool stop_ = false;
};

} // namespace gnn
