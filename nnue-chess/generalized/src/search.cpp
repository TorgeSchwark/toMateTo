#include "search.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdlib>
#include <ctime>
#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#endif
#include <random>
#include <sstream>

namespace gnn {

namespace {

struct Zobrist {
    std::array<uint64_t, vmg::kMaxSquares * vmg::kMaxTypes * 4> piece;
    std::array<uint64_t, vmg::kMaxSquares> en_passant;
    uint64_t side;
    Zobrist() {
        std::mt19937_64 rng(0x5eed5eedULL);
        for (auto& v : piece) v = rng();
        for (auto& v : en_passant) v = rng();
        side = rng();
    }
};

const Zobrist& zobrist() {
    static const Zobrist z;
    return z;
}

bool same_move(const vmg::Move& a, const vmg::Move& b) {
    return a.from == b.from && a.to == b.to && a.promo == b.promo && a.kind == b.kind;
}

bool has_piece(const VariantTables& t, const vmg::Position& p, vmg::Color color) {
    for (int sq = 0; sq < t.squares; ++sq) {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
        if (!c.empty() && c.color == color) return true;
    }
    return false;
}

// Liegen die Felder auf einer Linie, Reihe oder Diagonale?
bool aligned(const vmg::Variant& v, int a, int b) {
    const int dx = v.file_of[static_cast<std::size_t>(a)] - v.file_of[static_cast<std::size_t>(b)];
    const int dy = v.rank_of[static_cast<std::size_t>(a)] - v.rank_of[static_cast<std::size_t>(b)];
    return dx == 0 || dy == 0 || std::abs(dx) == std::abs(dy);
}

// Mattwerte in der Tabelle relativ zum Knoten speichern
int to_table(int score, int ply) {
    if (score > kMate - 1000) return score + ply;
    if (score < -kMate + 1000) return score - ply;
    return score;
}
int from_table(int score, int ply) {
    if (score > kMate - 1000) return score - ply;
    if (score < -kMate + 1000) return score + ply;
    return score;
}

// ---- Stellschrauben (in Partien gemessen, siehe generalized/README.md) ----
constexpr int kRfpDepth = 6, kRfpMargin = 90;          // je Resttiefe
constexpr int kFutilityDepth = 4, kFutilityBase = 120, kFutilityStep = 100;
constexpr int kLmpDepth = 4;
constexpr int lmp_limit(int depth) { return 4 + 2 * depth * depth; } // ruhige Zuege
constexpr int kSeePruneDepth = 3, kSeeCapture = -100, kSeeQuiet = -50;
constexpr float kPolicyPruneGap[4] = {0.0f, 3.5f, 4.5f, 5.5f};      // je Resttiefe
constexpr int kHistoryLimit = 16384;
constexpr int kCorrectionSize = 16384;                 // Eintraege je Farbe
constexpr int kCorrectionScale = 256, kCorrectionLimit = 128 * kCorrectionScale;
constexpr int kAspirationDepth = 5, kAspirationWindow = 30;
constexpr int kUnknownEval = INT_MIN;

struct Reductions {
    std::array<std::array<int8_t, 64>, 64> table{};
    Reductions() {
        for (int d = 1; d < 64; ++d)
            for (int m = 1; m < 64; ++m)
                table[static_cast<std::size_t>(d)][static_cast<std::size_t>(m)] =
                    static_cast<int8_t>(0.75 + std::log(d) * std::log(m) / 2.25);
    }
    int operator()(int depth, int number) const {
        return table[static_cast<std::size_t>(std::min(depth, 63))][static_cast<std::size_t>(std::min(number, 63))];
    }
};

const Reductions& reductions() {
    static const Reductions r;
    return r;
}

// Nur Bewertungen, die in 16 Bit passen, kommen in die Tabelle
int16_t cacheable(int value) {
    return value > INT16_MIN && value < INT16_MAX ? static_cast<int16_t>(value) : static_cast<int16_t>(INT16_MIN);
}

// h bewegt sich auf +-kHistoryLimit zu; alte Eintraege verblassen von selbst
void learn(int& h, int bonus) { h += bonus - h * std::abs(bonus) / kHistoryLimit; }

} // namespace

uint64_t position_hash(const VariantTables& t, const vmg::Position& p) {
    const Zobrist& z = zobrist();
    uint64_t h = p.side == vmg::BLACK ? z.side : 0;
    vmg::for_each_piece(p, t.squares, [&](int sq) {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
        const int moved = c.moved && (t.moved_mask >> c.type & 1u) ? 1 : 0;
        h ^= z.piece[static_cast<std::size_t>(((sq * vmg::kMaxTypes + c.type) * 2 + c.color) * 2 + moved)];
    });
    if (p.ep_square >= 0) h ^= z.en_passant[static_cast<std::size_t>(p.ep_square)];
    return h;
}

#ifdef _WIN32
double thread_cpu_seconds() {
    FILETIME created, exited, kernel, user;
    GetThreadTimes(GetCurrentThread(), &created, &exited, &kernel, &user);
    const auto ticks = [](const FILETIME& f) { return static_cast<double>((static_cast<uint64_t>(f.dwHighDateTime) << 32) | f.dwLowDateTime); };
    return 1e-7 * (ticks(kernel) + ticks(user));
}
#else
double thread_cpu_seconds() {
    timespec now{};
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &now);
    return static_cast<double>(now.tv_sec) + 1e-9 * static_cast<double>(now.tv_nsec);
}
#endif

SearchOptions SearchOptions::standard() {
    SearchOptions o;
    o.see = o.history = o.lmr = o.lmp = o.nmp = o.rfp = o.futility = true;
    // gemessen (README.md, "Suche, Stand 29.11."): zusammen +35 Elo in
    // Zufallsvarianten, +108 mit Netz in Standardschach
    o.corr = o.aspiration = o.iir = true;
    return o;
}

bool SearchOptions::parse(const std::string& text, SearchOptions& out) {
    SearchOptions o;
    std::stringstream in(text);
    std::string word;
    while (std::getline(in, word, ',')) {
        bool value = true;
        if (!word.empty() && word[0] == '-') {
            value = false;
            word.erase(0, 1);
        }
        if (word == "classic") o = classic();
        else if (word == "standard") o = standard();
        else if (word == "all") o.see = o.history = o.lmr = o.lmp = o.nmp = o.rfp = o.futility = true;
        else if (word == "see") o.see = value;
        else if (word == "history") o.history = value;
        else if (word == "lmr") o.lmr = value;
        else if (word == "lmp") o.lmp = value;
        else if (word == "nmp") o.nmp = value;
        else if (word == "rfp") o.rfp = value;
        else if (word == "futility") o.futility = value;
        else if (word == "qtt") o.qtt = value;
        else if (word == "corr") o.corr = value;
        else if (word == "asp") o.aspiration = value;
        else if (word == "iir") o.iir = value;
        else if (word == "improving") o.improving = value;
        else if (word == "pprune") o.policy_prune = value;
        else if (word == "plmr") o.policy_lmr = value;
        else if (word == "pfocus") o.policy_focus = value;
        else if (word.rfind("pmin=", 0) == 0) o.policy_min_depth = std::clamp(std::atoi(word.c_str() + 5), 1, 64);
        else if (word.rfind("pw=", 0) == 0) o.policy_weight = std::clamp(std::atoi(word.c_str() + 3), 0, 65536);
        else if (word.rfind("phd=", 0) == 0)
            o.policy_history_divisor = std::clamp(std::atoi(word.c_str() + 4), 1, 1024);
        else return false;
    }
    out = o;
    return true;
}

std::string SearchOptions::describe() const {
    std::string text;
    auto add = [&](bool on, const char* name) {
        if (on) text += (text.empty() ? "" : ",") + std::string(name);
    };
    add(see, "see");
    add(history, "history");
    add(lmr, "lmr");
    add(lmp, "lmp");
    add(nmp, "nmp");
    add(rfp, "rfp");
    add(futility, "futility");
    add(qtt, "qtt");
    add(corr, "corr");
    add(aspiration, "asp");
    add(iir, "iir");
    add(improving, "improving");
    add(policy != nullptr, "policy");
    return text.empty() ? "classic" : text;
}

Searcher::Searcher(const VariantTables& tables, Evaluator& evaluator, int table_bits)
    : Searcher(tables, evaluator, table_bits, SearchOptions::standard()) {}

Searcher::Searcher(const VariantTables& tables, Evaluator& evaluator, int table_bits, const SearchOptions& options)
    : t_(tables), eval_(evaluator), options_(options),
      table_(std::make_shared<std::vector<Entry>>(std::size_t(1) << table_bits)),
      history_score_(static_cast<std::size_t>(vmg::kMaxSquares * vmg::kMaxSquares), 0),
      piece_to_(static_cast<std::size_t>(2 * vmg::kMaxTypes * vmg::kMaxSquares), 0),
      capture_history_(static_cast<std::size_t>(vmg::kMaxTypes * vmg::kMaxSquares * (vmg::kMaxTypes + 1)), 0),
      counter_(static_cast<std::size_t>(2 * vmg::kMaxTypes * vmg::kMaxSquares)),
      frames_(new Frame[kMaxPly + 1]), structure_correction_(2 * kCorrectionSize, 0),
      material_correction_(2 * kCorrectionSize, 0), eval_cache_(std::size_t(1) << kEvalCacheBits) {}

void Searcher::clear() {
    std::fill(table_->begin(), table_->end(), Entry{});
    std::fill(eval_cache_.begin(), eval_cache_.end(), EvalSlot{});
    std::fill(history_score_.begin(), history_score_.end(), 0);
    std::fill(piece_to_.begin(), piece_to_.end(), 0);
    std::fill(capture_history_.begin(), capture_history_.end(), 0);
    std::fill(counter_.begin(), counter_.end(), vmg::Move{});
    std::fill(structure_correction_.begin(), structure_correction_.end(), 0);
    std::fill(material_correction_.begin(), material_correction_.end(), 0);
}

Searcher::Keys Searcher::structure_keys(const vmg::Position& p) const {
    const Zobrist& z = zobrist();
    Keys keys;
    vmg::for_each_piece(p, t_.squares, [&](int sq) {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
        // Material zaehlt jede Figur (Summe: die Anzahl macht den Unterschied)
        keys.material += z.piece[static_cast<std::size_t>((c.type * 2 + c.color) * 4 + 3)];
        const vmg::PieceType& type = t_.v.types[static_cast<std::size_t>(c.type)];
        if (type.pawn || type.royal)
            keys.structure ^= z.piece[static_cast<std::size_t>(((sq * vmg::kMaxTypes + c.type) * 2 + c.color) * 2)];
    });
    keys.material ^= keys.material >> 29;
    return keys;
}

int Searcher::correction(const vmg::Position& p, const Keys& keys, int raw) const {
    const std::size_t side = static_cast<std::size_t>(p.side) * kCorrectionSize;
    const int learned = (structure_correction_[side + keys.structure % kCorrectionSize] +
                         material_correction_[side + keys.material % kCorrectionSize]) /
                        (2 * kCorrectionScale);
    return std::clamp(raw + learned, -kMate + 2000, kMate - 2000);
}

void Searcher::learn_correction(const vmg::Position& p, const Keys& keys, int difference, int depth) {
    const std::size_t side = static_cast<std::size_t>(p.side) * kCorrectionSize;
    const int target = std::clamp(difference * kCorrectionScale, -kCorrectionLimit, kCorrectionLimit);
    const int weight = std::min(depth + 1, 16);
    for (int32_t* value : {&structure_correction_[side + keys.structure % kCorrectionSize],
                           &material_correction_[side + keys.material % kCorrectionSize]})
        *value += (target - *value) * weight / 256;
}

bool Searcher::out_of_budget() {
    if (limits_.max_nodes && nodes_ >= limits_.max_nodes) return true;
    if ((nodes_ & 255) != 0) return false;
    if (external_stop_ && external_stop_->load(std::memory_order_relaxed)) return true;
    if (limits_.max_seconds > 0 &&
        std::chrono::duration<double>(std::chrono::steady_clock::now() - start_).count() >= limits_.max_seconds)
        return true;
    return limits_.max_cpu_seconds > 0 && thread_cpu_seconds() - cpu_start_ >= limits_.max_cpu_seconds;
}

// Ist m die Umwandlung eines Bauern auf der letzten Reihe? Sonst ist ein Zug
// mit m.promo >= 0 eine Verwandlung (erweiterte Regeln).
static bool is_pawn_promotion(const vmg::Variant& v, const vmg::Position& p, const vmg::Move& m) {
    const vmg::Cell& c = p.cells[static_cast<std::size_t>(m.from)];
    const vmg::PieceType& type = v.types[static_cast<std::size_t>(c.type)];
    return type.pawn && type.promotion &&
           v.rank_of[static_cast<std::size_t>(m.to)] == (c.color == vmg::WHITE ? v.height - 1 : 0);
}

bool Searcher::is_noisy(const vmg::Position& p, const vmg::Move& m) const {
    if (m.kind == vmg::Kind::Evolve || m.kind == vmg::Kind::Castle) return false;
    if (!p.cells[static_cast<std::size_t>(m.to)].empty() || m.kind == vmg::Kind::EnPassant) return true;
    if (m.promo < 0) return false;
    // Eine Verwandlung ohne Schlag zaehlt nur, wenn sie Material gewinnt -
    // sonst waere jeder Zug einer sich verwandelnden Figur "unruhig".
    const int mover = p.cells[static_cast<std::size_t>(m.from)].type;
    return is_pawn_promotion(t_.v, p, m) ||
           t_.value[static_cast<std::size_t>(m.promo)] > t_.value[static_cast<std::size_t>(mover)];
}

bool Searcher::has_officer(const vmg::Position& p) const {
    for (int sq = 0; sq < t_.squares; ++sq) {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
        if (c.empty() || c.color != p.side) continue;
        const vmg::PieceType& type = t_.v.types[static_cast<std::size_t>(c.type)];
        if (!type.royal && !type.pawn) return true;
    }
    return false;
}

// Sortierwert eines Zuges (ohne Zug aus der Tabelle)
int Searcher::order_value(const vmg::Position& p, Frame& frame, const vmg::Move& m, bool noisy, int ply,
                          int& losing) const {
    const vmg::Cell& mover = p.cells[static_cast<std::size_t>(m.from)];
    if (noisy) {
        const vmg::Cell& victim = p.cells[static_cast<std::size_t>(m.to)];
        const int gain = !victim.empty() ? (victim.color == mover.color ? -1 : 1) *
                                               t_.value[static_cast<std::size_t>(victim.type)]
                         : m.kind == vmg::Kind::EnPassant ? 100 : 0;
        const int attacker = t_.value[static_cast<std::size_t>(mover.type)];
        // eine Verwandlung zaehlt mit dem, was sie an Material bringt oder kostet
        const int promoted = m.promo < 0 ? 0
                             : t_.value[static_cast<std::size_t>(m.promo)] - (is_pawn_promotion(t_.v, p, m) ? 0 : attacker);
        int order = (1 << 24) + (gain + promoted) * 16 - attacker;
        // Nur wenn die schlagende Figur mehr wert ist, kann der Abtausch verlieren
        if (options_.see && (victim.empty() || exchange_value(t_, mover.type) > gain)) {
            const int exchange = static_exchange(t_, p, frame.context.pieces, m);
            if (exchange < 0) {
                losing = exchange;
                return -(1 << 24) + exchange;
            }
        }
        if (options_.history)
            order += capture_history_[capture_index(mover.type, m.to, victim.empty() ? -1 : victim.type)] / 16;
        return order;
    }
    if (ply < kMaxPly && same_move(m, killers_[ply][0])) return 1 << 23;
    if (ply < kMaxPly && same_move(m, killers_[ply][1])) return (1 << 23) - 1;
    int history = history_score_[static_cast<std::size_t>(m.from * vmg::kMaxSquares + m.to)];
    if (options_.history) {
        history += piece_to_[piece_to_index(mover.color, mover.type, m.to)];
        if (frame.moved_type >= 0 &&
            same_move(m, counter_[piece_to_index(mover.color, frame.moved_type, frame.moved_to)]))
            return (1 << 23) - 2;
    }
    return history;
}

void Searcher::generate(const vmg::Position& p, int ply, bool noisy_only, const Entry* tt_entry) {
    Frame& frame = frames_[ply];
    frame.scratch.clear();
    // Sperr- und Abwehrfelder nur einmal fuer alle Figuren ausrechnen (die
    // Figurenliste fuer den Abtausch bringt sie mit); nur Schlaege gesucht: die
    // sicher ruhigen Zuege gar nicht erst erzeugen
    frame.has_context = false;
    const vmg::Zones* zones = &frame.zones;
    if (options_.see) {
        frame.context.pieces.build(t_, p);
        zones = &frame.context.pieces.zones;
    } else {
        frame.zones.build(t_.v, p);
    }
    if (options_.see) {
        // die eigenen Figuren stehen schon in der Liste (in derselben Reihenfolge)
        const auto side = static_cast<std::size_t>(p.side);
        for (int i = 0; i < frame.context.pieces.count[side]; ++i)
            vmg::pseudo_moves(t_.v, p, frame.context.pieces.squares[side][static_cast<std::size_t>(i)], frame.scratch,
                              *zones, noisy_only);
    } else {
        vmg::for_each_piece(p, t_.squares, [&](int sq) {
            if (p.cells[static_cast<std::size_t>(sq)].color == p.side)
                vmg::pseudo_moves(t_.v, p, sq, frame.scratch, *zones, noisy_only);
        });
    }
    frame.list.clear();
    for (const vmg::Move& m : frame.scratch) {
        const bool noisy = is_noisy(p, m);
        if (noisy_only && !noisy) continue;
        Scored& s = frame.list.emplace_back();
        s.move = m;
        s.noisy = noisy;
    }
    for (Scored& s : frame.list) {
        const vmg::Move& m = s.move;
        if (tt_entry && m.from == tt_entry->from && m.to == tt_entry->to && m.promo == tt_entry->promo &&
            static_cast<int>(m.kind) == tt_entry->kind) {
            s.order = 1 << 30;
            continue;
        }
        s.order = order_value(p, frame, m, s.noisy, ply, s.exchange);
    }
}

void Searcher::pick(std::vector<Scored>& list, std::size_t i) {
    std::size_t best = i;
    for (std::size_t j = i + 1; j < list.size(); ++j)
        if (list[j].order > list[best].order) best = j;
    if (best != i) {
        const auto at = [&](std::size_t n) { return list.begin() + static_cast<std::ptrdiff_t>(n); };
        std::rotate(at(i), at(best), at(best + 1));
    }
}

void Searcher::sort_from(std::vector<Scored>& list, std::size_t first) {
    if (list.size() <= first + 1) return;
    if (list.size() - first > 48) {
        std::stable_sort(list.begin() + static_cast<std::ptrdiff_t>(first), list.end(),
                         [](const Scored& a, const Scored& b) { return a.order > b.order; });
        return;
    }
    // Kurze Listen: Einfuegesortieren braucht keinen Zwischenspeicher
    for (std::size_t i = first + 1; i < list.size(); ++i) {
        if (list[i].order <= list[i - 1].order) continue;
        const Scored moved = list[i];
        std::size_t j = i;
        for (; j > first && list[j - 1].order < moved.order; --j) list[j] = list[j - 1];
        list[j] = moved;
    }
}

void Searcher::next_move(std::vector<Scored>& list, std::size_t i) {
    // Meist reicht einer der ersten Zuege fuer einen Abschneider - erst danach
    // lohnt es sich, den ganzen Rest zu sortieren
    if (i < kPickMoves) pick(list, i);
    else if (i == kPickMoves) sort_from(list, i);
}

void Searcher::find_royals(const vmg::Position& p, Royals& out) const {
    out.count = 0;
    vmg::for_each_piece(p, t_.squares, [&](int sq) {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
        if (c.color == p.side && (t_.v.royal_mask >> c.type & 1u) && out.count < static_cast<int>(out.square.size()))
            out.square[static_cast<std::size_t>(out.count++)] = static_cast<uint16_t>(sq);
    });
}

bool Searcher::attacked(const vmg::Position& p, const Royals& royals) const {
    for (int i = 0; i < royals.count; ++i)
        if (vmg::is_attacked(t_.v, p, royals.square[static_cast<std::size_t>(i)], vmg::other(p.side))) return true;
    return false;
}

bool Searcher::legal_after(const vmg::Position& p, const vmg::Position& next, const vmg::Move& m,
                           const Royals& royals, bool checked) const {
    const bool king_moves = (t_.v.royal_mask >> p.cells[static_cast<std::size_t>(m.from)].type & 1u) != 0;
    // Wer nicht im Schach steht und eine Figur zieht, die auf keiner Geraden
    // zu einem eigenen Koenig liegt, kann ihn nicht entbloessen: Springer
    // brauchen keine freie Bahn, und Gleiter nur entlang der Geraden. Sperr-
    // und Abwehrfelder halten nur auf; oeffnen kann sich eine Linie erst, wenn
    // eine Figur MIT solchen Feldern wegzieht oder geschlagen wird. (Nicht beim
    // en passant, das ein drittes Feld leert.)
    const auto casts_zone = [&](int sq) {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
        return !c.empty() && (t_.v.zone_mask >> c.type & 1u) != 0;
    };
    if (!checked && !king_moves && m.kind != vmg::Kind::EnPassant && !casts_zone(m.from) && !casts_zone(m.to)) {
        bool exposed = false;
        for (int i = 0; i < royals.count && !exposed; ++i)
            exposed = aligned(t_.v, m.from, royals.square[static_cast<std::size_t>(i)]);
        if (!exposed) return true;
    }
    for (int i = 0; i < royals.count; ++i) {
        int square = royals.square[static_cast<std::size_t>(i)];
        if (square == m.from) square = m.to;
        if (vmg::is_attacked(t_.v, next, square, next.side)) return false;
    }
    return true;
}

void Searcher::apply_policy(const vmg::Position& p, int ply, std::size_t first) {
    Frame& frame = frames_[ply];
    frame.context.build(t_, p, options_.see); // die Figurenliste hat generate() schon gebaut
    frame.has_context = true;
    frame.best_logit = -1e9f;
    MoveFeatures features;
    sort_from(frame.list, first); // bei Gleichstand zaehlt die bisherige Reihenfolge
    for (std::size_t i = first; i < frame.list.size(); ++i) {
        Scored& s = frame.list[i];
        // Schlaege behalten ihre Reihenfolge; ruhige Zuege ordnet das Fokus-
        // Netz, die Erfahrung dieser Suche hilft mit
        if (s.noisy || s.order >= (1 << 23) - 2) continue;
        move_features(t_, p, frame.context, s.move, features);
        s.logit = options_.policy->score_features(features);
        s.judged = true;
        frame.best_logit = std::max(frame.best_logit, s.logit);
        s.order = static_cast<int>(s.logit * static_cast<float>(options_.policy_weight)) +
                  std::clamp(s.order, -2 * kHistoryLimit, 2 * kHistoryLimit) / options_.policy_history_divisor;
    }
    sort_from(frame.list, first);
}

int Searcher::quiescence(const vmg::Position& p, int alpha, int beta, int ply, int qply) {
    ++nodes_;
    if (out_of_budget()) {
        stop_ = true;
        return 0;
    }
    if (!has_piece(t_, p, p.side)) return -kMate + ply;
    Entry* entry = nullptr;
    Entry remembered;
    uint64_t key = 0;
    bool hit = false;
    if (options_.qtt) {
        key = position_hash(t_, p);
        entry = &(*table_)[key & (table_->size() - 1)];
        hit = entry->key == key;
        if (hit) {
            remembered = *entry;
            const int score = from_table(remembered.score, ply);
            if (remembered.bound == 0 || (remembered.bound == 1 && score >= beta) ||
                (remembered.bound == 2 && score <= alpha))
                return score;
        }
    }
    const int original_alpha = alpha;
    int raw = hit ? remembered.eval : kNoEval; // Bewertung ohne Korrektur
    const auto stand_pat = [&] {
        const uint64_t at = options_.qtt ? key : position_hash(t_, p);
        EvalSlot& slot = eval_slot(at);
        if (raw == kNoEval) raw = cached_eval(slot, p);
        return options_.corr ? correction(p, cached_keys(slot, p), raw) : raw;
    };
    // Im Schach muss man reagieren - dort (am Anfang der Ruhesuche) alle Zuege
    Royals royals;
    int really_checked = -1; // -1 = noch nicht geprueft
    if (qply < 2) {
        find_royals(p, royals);
        really_checked = attacked(p, royals) ? 1 : 0;
    }
    const bool checked = really_checked == 1;
    int best = -kMate + ply;
    if (!checked) {
        best = stand_pat();
        if (best >= beta || ply >= kMaxPly || qply >= 8) return best;
        alpha = std::max(alpha, best);
    } else if (ply >= kMaxPly) {
        return stand_pat();
    }
    const int stand = best;
    generate(p, ply, !checked, hit ? &remembered : nullptr);
    Frame& frame = frames_[ply];
    int legal = 0;
    vmg::Move best_move;
    best_move.from = -1;
    for (std::size_t i = 0; i < frame.list.size(); ++i) {
        next_move(frame.list, i);
        const vmg::Move m = frame.list[i].move;
        if (!checked && m.promo < 0) {
            // Delta-Pruning: selbst mit diesem Schlag nicht mehr interessant
            const vmg::Cell& victim = p.cells[static_cast<std::size_t>(m.to)];
            const int gain = victim.empty() ? 100
                             : victim.color == p.side ? -t_.value[static_cast<std::size_t>(victim.type)]
                                                      : t_.value[static_cast<std::size_t>(victim.type)];
            if (stand + gain + 200 < alpha) continue;
        }
        // Verlierende Abtausche gar nicht erst durchrechnen
        if (!checked && frame.list[i].exchange < 0) continue;
        if (really_checked < 0) {
            find_royals(p, royals);
            really_checked = attacked(p, royals) ? 1 : 0;
        }
        const vmg::Position next = vmg::apply_move(t_.v, p, m);
        if (!legal_after(p, next, m, royals, really_checked == 1)) continue;
        ++legal;
        const int score = -quiescence(next, -beta, -alpha, ply + 1, qply + 1);
        if (stop_) return 0;
        if (score > best) {
            best = score;
            if (score > original_alpha) best_move = m;
        }
        if (score >= beta) break;
        alpha = std::max(alpha, score);
    }
    if (checked && legal == 0) return -kMate + ply; // matt
    // Ergebnisse der Hauptsuche (mit Tiefe) werden dabei nicht verdraengt
    if (options_.qtt && entry->depth <= 0) {
        entry->key = key;
        entry->depth = 0;
        entry->score = to_table(best, ply);
        entry->bound = best >= beta ? 1 : (best <= original_alpha ? 2 : 0);
        entry->from = static_cast<int16_t>(best_move.from);
        entry->to = static_cast<int16_t>(best_move.to);
        entry->promo = static_cast<int16_t>(best_move.promo);
        entry->kind = static_cast<uint8_t>(best_move.kind);
        entry->eval = cacheable(raw);
    }
    return best;
}

void Searcher::remember_cutoff(const vmg::Position& p, const vmg::Move& m, bool noisy, int depth, int ply) {
    if (!noisy && !same_move(m, killers_[ply][0])) {
        killers_[ply][1] = killers_[ply][0];
        killers_[ply][0] = m;
    }
    if (!options_.history) {
        if (!noisy) {
            int& h = butterfly(m);
            h = std::min(h + depth * depth, 1 << 20);
        }
        return;
    }
    Frame& frame = frames_[ply];
    const int bonus = std::min(1600, 32 * depth * depth + 32);
    auto quiet_entry = [&](const vmg::Move& q, int change) {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(q.from)];
        learn(butterfly(q), change);
        learn(piece_to_[piece_to_index(c.color, c.type, q.to)], change);
    };
    auto noisy_entry = [&](const vmg::Move& n, int change) {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(n.from)];
        const vmg::Cell& victim = p.cells[static_cast<std::size_t>(n.to)];
        learn(capture_history_[capture_index(c.type, n.to, victim.empty() ? -1 : victim.type)], change);
    };
    if (noisy) {
        noisy_entry(m, bonus);
    } else {
        quiet_entry(m, bonus);
        for (const vmg::Move& q : frame.tried_quiet)
            if (!same_move(q, m)) quiet_entry(q, -bonus);
        if (frame.moved_type >= 0) {
            const vmg::Cell& c = p.cells[static_cast<std::size_t>(m.from)];
            counter_[piece_to_index(c.color, frame.moved_type, frame.moved_to)] = m;
        }
    }
    for (const vmg::Move& n : frame.tried_noisy)
        if (!same_move(n, m)) noisy_entry(n, -bonus);
}

int Searcher::negamax(const vmg::Position& p, int depth, int alpha, int beta, int ply, bool allow_null) {
    if (depth <= 0 || ply >= kMaxPly - 12) return quiescence(p, alpha, beta, ply, 0);
    ++nodes_;
    if (out_of_budget()) {
        stop_ = true;
        return 0;
    }
    const uint64_t key = position_hash(t_, p);
    if (ply > 0) {
        if (p.halfmove >= 100) return 0;
        if (std::find(path_.begin(), path_.end(), key) != path_.end()) return 0;
    }
    const bool pv = beta - alpha > 1;
    if (options_.any() && ply > 0) { // kuerzeres Matt ist schon sicher
        alpha = std::max(alpha, -kMate + ply);
        beta = std::min(beta, kMate - ply - 1);
        if (alpha >= beta) return alpha;
    }
    Entry& entry = (*table_)[key & (table_->size() - 1)];
    const bool hit = entry.key == key;
    if (hit && ply > 0 && entry.depth >= depth) {
        const int score = from_table(entry.score, ply);
        if (entry.bound == 0 || (entry.bound == 1 && score >= beta) || (entry.bound == 2 && score <= alpha))
            return score;
    }
    const Entry remembered = entry;
    Royals royals;
    find_royals(p, royals);
    const bool checked = attacked(p, royals);
    Frame& frame = frames_[ply];

    // Ohne Zug aus der Tabelle ist die Sortierung schlecht - lieber erst flacher
    if (options_.iir && ply > 0 && depth >= 4 && !(hit && remembered.from >= 0)) --depth;

    const bool decided = std::abs(beta) > kMate - 1000;
    int static_eval = 0;
    const bool wants_eval = !checked && !pv && ply > 0 && !decided &&
                            ((options_.rfp && depth <= kRfpDepth) || (options_.nmp && allow_null && depth >= 3) ||
                             (options_.futility && depth <= kFutilityDepth));
    int raw = hit ? remembered.eval : kNoEval; // Bewertung ohne Korrektur
    Keys keys;
    bool improving = false;
    stack_eval_[static_cast<std::size_t>(ply)] = kUnknownEval;
    if (!checked && (wants_eval || options_.corr || options_.improving)) {
        EvalSlot& slot = eval_slot(key);
        if (raw == kNoEval) raw = cached_eval(slot, p);
        static_eval = raw;
        if (options_.corr) {
            keys = cached_keys(slot, p);
            static_eval = correction(p, keys, raw);
        }
        stack_eval_[static_cast<std::size_t>(ply)] = static_eval;
        const int before = ply >= 2 ? stack_eval_[static_cast<std::size_t>(ply - 2)] : kUnknownEval;
        improving = options_.improving && before != kUnknownEval && static_eval > before;
    }
    if (wants_eval) {
        if (options_.rfp && depth <= kRfpDepth && static_eval - kRfpMargin * (depth - (improving ? 1 : 0)) >= beta)
            return static_eval;
        if (options_.nmp && allow_null && depth >= 3 && static_eval >= beta && has_officer(p)) {
            vmg::Position passed = p;
            passed.side = vmg::other(p.side);
            passed.ep_square = passed.ep_victim = -1;
            ++passed.halfmove;
            const int reduction = 3 + depth / 4 + std::min(2, (static_eval - beta) / 300);
            path_.push_back(key);
            frames_[ply + 1].moved_type = -1;
            const int score = -negamax(passed, depth - 1 - reduction, -beta, -beta + 1, ply + 1, false);
            path_.pop_back();
            if (stop_) return 0;
            if (score >= beta) return score > kMate - 1000 ? beta : score;
        }
    }

    generate(p, ply, false, hit ? &remembered : nullptr);
    bool policy_pending = options_.policy && depth >= options_.policy_min_depth && frame.list.size() > 1;
    frame.tried_quiet.clear();
    frame.tried_noisy.clear();

    path_.push_back(key);
    const int original_alpha = alpha;
    int best = -kMate - 1;
    vmg::Move best_move;
    int legal = 0;
    for (std::size_t i = 0; i < frame.list.size(); ++i) {
        next_move(frame.list, i);
        // Erst wenn Tabellenzug, gute Schlaege und Killer nicht gereicht haben,
        // lohnt sich das Fokus-Netz
        if (policy_pending && frame.list[i].order < (1 << 23) - 2) {
            apply_policy(p, ply, i);
            policy_pending = false;
        }
        const vmg::Move m = frame.list[i].move;
        const bool noisy = frame.list[i].noisy;
        const int order = frame.list[i].order;
        const int exchange = frame.list[i].exchange;
        const bool judged = frame.list[i].judged;
        const float gap = judged ? frame.best_logit - frame.list[i].logit : 0.0f;

        // Beschneiden: erst wenn ein Zug sicher nicht matt endet
        if (ply > 0 && !checked && legal > 0 && best > -kMate + 1000 && !pv && order < (1 << 30)) {
            if (!noisy) {
                const int quiet_limit = !options_.improving || improving ? lmp_limit(depth)
                                                                           : 2 * lmp_limit(depth) / 3 + 1;
                if (options_.lmp && depth <= kLmpDepth &&
                    static_cast<int>(frame.tried_quiet.size()) >=
                        (options_.policy_focus && judged ? quiet_limit / 2 + 1 : quiet_limit))
                    continue;
                // Das Fokus-Netz haelt den Zug fuer weit schlechter als den besten
                if (options_.lmp && options_.policy_prune && judged && depth <= 3 && legal >= 3 &&
                    gap > kPolicyPruneGap[depth])
                    continue;
                if (options_.futility && wants_eval && depth <= kFutilityDepth &&
                    static_eval + kFutilityBase + kFutilityStep * depth <= alpha)
                    continue;
            }
            if (options_.see && depth <= kSeePruneDepth && order < (1 << 23) - 2) {
                if (noisy ? exchange < kSeeCapture * depth
                          : static_exchange(t_, p, frame.context.pieces, m) < kSeeQuiet * depth)
                    continue;
            }
        }

        const vmg::Position next = vmg::apply_move(t_.v, p, m);
        if (!legal_after(p, next, m, royals, checked)) continue;
        ++legal;
        const int extension = checked && ply < 24 ? 1 : 0;
        frames_[ply + 1].moved_type = p.cells[static_cast<std::size_t>(m.from)].type;
        frames_[ply + 1].moved_to = m.to;
        int score;
        if (legal == 1) {
            score = -negamax(next, depth - 1 + extension, -beta, -alpha, ply + 1, true);
        } else {
            // spaete Zuege erst flacher ansehen
            int reduction = 0;
            if (!options_.lmr) {
                reduction = (depth >= 3 && legal > 4 && !noisy && !checked) ? 1 : 0;
            } else if (depth >= 3 && legal > (pv ? 4 : 2) && !checked && (!noisy || exchange < 0)) {
                reduction = reductions()(depth, legal);
                if (order >= (1 << 23) - 2 && order < (1 << 24)) --reduction; // Killer, Konterzug
                if (options_.policy_lmr && judged) {
                    if (gap < 1.0f) --reduction;
                    else if (gap > 4.0f) ++reduction;
                }
                if (options_.history && !noisy) {
                    const vmg::Cell& c = p.cells[static_cast<std::size_t>(m.from)];
                    const int h = butterfly(m) + piece_to_[piece_to_index(c.color, c.type, m.to)];
                    reduction -= std::clamp(h / 12000, -2, 2);
                }
                if (options_.improving && !improving && !noisy) ++reduction;
                if (pv) --reduction;
                if (reduction > 0 && vmg::in_check(t_.v, next, next.side)) --reduction;
                reduction = std::clamp(reduction, 0, depth - 2);
            }
            score = -negamax(next, depth - 1 + extension - reduction, -alpha - 1, -alpha, ply + 1, true);
            if (!options_.lmr) {
                if (!stop_ && score > alpha && (reduction || score < beta))
                    score = -negamax(next, depth - 1 + extension, -beta, -alpha, ply + 1, true);
            } else {
                // erst nur nachpruefen, ob der Zug auch ungekuerzt etwas taugt
                if (!stop_ && score > alpha && reduction)
                    score = -negamax(next, depth - 1 + extension, -alpha - 1, -alpha, ply + 1, true);
                if (!stop_ && score > alpha && score < beta)
                    score = -negamax(next, depth - 1 + extension, -beta, -alpha, ply + 1, true);
            }
        }
        if (stop_) break;
        if (score > best) {
            best = score;
            best_move = m;
        }
        if (score > alpha) alpha = score;
        if (alpha >= beta) {
            remember_cutoff(p, m, noisy, depth, ply);
            break;
        }
        (noisy ? frame.tried_noisy : frame.tried_quiet).push_back(m);
    }
    path_.pop_back();
    if (stop_) return 0;
    if (legal == 0) {
        if (!has_piece(t_, p, p.side)) return -kMate + ply; // keine Figuren mehr
        return checked ? -kMate + ply : 0;
    }
    entry.key = key;
    entry.depth = static_cast<int16_t>(depth);
    entry.score = to_table(best, ply);
    entry.bound = best >= beta ? 1 : (best <= original_alpha ? 2 : 0);
    entry.from = static_cast<int16_t>(best_move.from);
    entry.to = static_cast<int16_t>(best_move.to);
    entry.promo = static_cast<int16_t>(best_move.promo);
    entry.kind = static_cast<uint8_t>(best_move.kind);
    entry.eval = cacheable(raw);
    // Lernen, wie falsch die Bewertung hier lag - nur aus ruhigen Stellungen
    // und nur, wenn die Schranke in die passende Richtung zeigt
    if (options_.corr && !checked && raw != kNoEval && std::abs(best) < kMate - 1000 &&
        !(entry.bound != 2 && best_move.from >= 0 && is_noisy(p, best_move)) &&
        !(entry.bound == 1 && best <= static_eval) && !(entry.bound == 2 && best >= static_eval))
        learn_correction(p, keys, best - raw, depth);
    return best;
}

SearchResult Searcher::search(const vmg::Position& root, const Limits& limits, const std::vector<uint64_t>& history) {
    limits_ = limits;
    start_ = std::chrono::steady_clock::now();
    cpu_start_ = limits.max_cpu_seconds > 0 ? thread_cpu_seconds() : 0.0;
    nodes_ = 0;
    stop_ = false;
    for (auto& k : killers_) k[0] = k[1] = vmg::Move{};
    if (!options_.history) // die neue History verblasst von selbst
        for (int& h : history_score_) h /= 4;
    frames_[0].moved_type = -1;

    SearchResult result;
    std::vector<vmg::Move> moves = vmg::legal_moves(t_.v, root);
    if (analysis_)
        moves.erase(std::remove_if(moves.begin(), moves.end(),
                                   [&](const vmg::Move& m) {
                                       return std::any_of(analysis_->begin(), analysis_->end(),
                                                          [&](const vmg::Move& x) { return m.same_as(x); });
                                   }),
                    moves.end());
    if (moves.empty()) return result;
    result.found = true;
    result.best = moves.front();

    const bool modern = options_.any();
    if (modern) {
        // erste Reihenfolge wie im Inneren des Baums (Schlaege, Fokus-Netz)
        generate(root, 0, false, nullptr);
        if (options_.policy) apply_policy(root, 0, 0);
        else sort_from(frames_[0].list, 0);
        std::vector<vmg::Move> ordered;
        for (const Scored& s : frames_[0].list)
            for (const vmg::Move& m : moves)
                if (m.same_as(s.move)) {
                    ordered.push_back(m);
                    break;
                }
        if (ordered.size() == moves.size()) moves = ordered;
        result.best = moves.front();
    }

    const uint64_t root_key = position_hash(t_, root);
    stack_eval_[0] = options_.improving && !vmg::in_check(t_.v, root, root.side) ? eval_.evaluate(root) : kUnknownEval;
    std::vector<int> scores(moves.size(), 0);
    std::vector<uint64_t> effort(moves.size(), 0); // Knoten je Zug in der letzten Tiefe
    for (int depth = 1; depth <= limits.max_depth; ++depth) {
        // Bester Zug der letzten Tiefe zuerst
        std::vector<std::size_t> order(moves.size());
        for (std::size_t i = 0; i < order.size(); ++i) order[i] = i;
        if (modern)
            std::stable_sort(order.begin(), order.end(), [&](std::size_t a, std::size_t b) {
                const bool first_a = scores[a] > kMate, first_b = scores[b] > kMate;
                return first_a != first_b ? first_a : effort[a] > effort[b];
            });
        else
            std::stable_sort(order.begin(), order.end(),
                             [&](std::size_t a, std::size_t b) { return scores[a] > scores[b]; });
        // Fenster: sonst alles; mit "asp" erst eng um den Wert der letzten Tiefe
        int low = -kMate - 1, high = kMate + 1, window = kAspirationWindow;
        if (options_.aspiration && depth >= kAspirationDepth && std::abs(result.score) < kMate - 1000) {
            low = result.score - window;
            high = result.score + window;
        }
        int best = -kMate - 1;
        std::size_t best_index = order.front();
        while (true) {
            int alpha = low;
            best = -kMate - 1;
            best_index = order.front();
            path_ = history;
            path_.push_back(root_key);
            for (std::size_t n = 0; n < order.size(); ++n) {
                const std::size_t i = order[n];
                const vmg::Position next = vmg::apply_move(t_.v, root, moves[i]);
                frames_[1].moved_type = root.cells[static_cast<std::size_t>(moves[i].from)].type;
                frames_[1].moved_to = moves[i].to;
                const uint64_t before = nodes_;
                int score;
                if (n == 0) {
                    score = -negamax(next, depth - 1, -high, -alpha, 1, true);
                } else {
                    int reduction = 0;
                    if (options_.lmr && depth >= 3 && n >= 4 && !is_noisy(root, moves[i]))
                        reduction = std::clamp(reductions()(depth, static_cast<int>(n)) - 1, 0, depth - 2);
                    score = -negamax(next, depth - 1 - reduction, -alpha - 1, -alpha, 1, true);
                    if (!stop_ && reduction && score > alpha)
                        score = -negamax(next, depth - 1, -alpha - 1, -alpha, 1, true);
                    if (!stop_ && score > alpha) score = -negamax(next, depth - 1, -high, -alpha, 1, true);
                }
                effort[i] = nodes_ - before;
                if (stop_) break;
                scores[i] = score > alpha ? score : -kMate - 1;
                if (score > best) {
                    best = score;
                    best_index = i;
                }
                alpha = std::max(alpha, score);
                if (alpha >= high) break; // Fenster nach oben zu eng
            }
            if (stop_) break;
            window *= 3;
            if (best <= low && low > -kMate - 1) {
                low = window > 500 ? -kMate - 1 : std::max(best - window, -kMate - 1);
                continue;
            }
            if (best >= high && high < kMate + 1) {
                // besser als erwartet: schon jetzt merken und zuerst weitersuchen
                result.best = moves[best_index];
                result.score = best;
                const auto at = std::find(order.begin(), order.end(), best_index);
                std::rotate(order.begin(), at, at + 1);
                high = window > 500 ? kMate + 1 : std::min(best + window, kMate + 1);
                continue;
            }
            break;
        }
        // Eine abgebrochene Tiefe zaehlt nicht - ausser es gibt noch gar nichts.
        if (stop_ && depth > 1) break;
        result.best = moves[best_index];
        result.score = best;
        result.depth = depth;
        if (modern) std::fill(scores.begin(), scores.end(), 0);
        scores[best_index] = kMate + 1;
        if (stop_ || std::abs(best) > kMate - 1000 || (moves.size() == 1 && !analysis_)) break;
    }
    result.nodes = nodes_;
    return result;
}

std::vector<std::pair<vmg::Move, int>> Searcher::score_moves(const vmg::Position& root, int depth,
                                                             const std::vector<uint64_t>& history,
                                                             const Limits& limits) {
    limits_ = limits;
    start_ = std::chrono::steady_clock::now();
    cpu_start_ = limits.max_cpu_seconds > 0 ? thread_cpu_seconds() : 0.0;
    nodes_ = 0;
    stop_ = false;
    for (auto& k : killers_) k[0] = k[1] = vmg::Move{};
    frames_[0].moved_type = -1;
    stack_eval_[0] = kUnknownEval;
    std::vector<std::pair<vmg::Move, int>> scored;
    const uint64_t root_key = position_hash(t_, root);
    for (const vmg::Move& m : vmg::legal_moves(t_.v, root)) {
        const vmg::Position next = vmg::apply_move(t_.v, root, m);
        path_ = history;
        path_.push_back(root_key);
        frames_[1].moved_type = root.cells[static_cast<std::size_t>(m.from)].type;
        frames_[1].moved_to = m.to;
        const int score = -negamax(next, depth - 1, -kMate - 1, kMate + 1, 1, true);
        if (stop_) break;
        scored.push_back({m, score});
    }
    return scored;
}

} // namespace gnn
