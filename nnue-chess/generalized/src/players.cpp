#include "players.h"

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <sstream>

#include "games.h"

namespace gnn {

namespace {

[[noreturn]] void die(const std::string& problem) {
    std::fprintf(stderr, "arena: %s\n", problem.c_str());
    std::exit(1);
}

struct RandomPlayer : Player {
    explicit RandomPlayer(const VariantTables& tables) : t(tables) {}
    vmg::Move choose(const vmg::Position& p, const std::vector<uint64_t>&, std::mt19937_64& rng, MoveStats&) override {
        const std::vector<vmg::Move> moves = vmg::legal_moves(t.v, p);
        return moves[rng() % moves.size()];
    }
    const VariantTables& t;
};

// "Nimmt gierig Material": der wertvollste Schlag (oder die beste Umwandlung)
// ohne jeden Blick auf die Antwort, sonst ein zufaelliger Zug.
struct GreedyPlayer : Player {
    explicit GreedyPlayer(const VariantTables& tables) : t(tables) {}
    vmg::Move choose(const vmg::Position& p, const std::vector<uint64_t>&, std::mt19937_64& rng, MoveStats&) override {
        const std::vector<vmg::Move> moves = vmg::legal_moves(t.v, p);
        int best = -1;
        std::vector<vmg::Move> equal;
        for (const vmg::Move& m : moves) {
            const vmg::Cell victim = m.kind == vmg::Kind::Evolve || m.kind == vmg::Kind::Castle ? vmg::Cell{} : p.cells[static_cast<std::size_t>(m.to)];
            int gain = victim.empty() ? 0 : t.value[static_cast<std::size_t>(victim.type)];
            if (!victim.empty() && victim.color == p.side) gain = -gain; // eigene Figur: Verlust
            if (m.kind == vmg::Kind::EnPassant) gain = 100;
            if (m.promo >= 0)
                gain += t.value[static_cast<std::size_t>(m.promo)] -
                        t.value[static_cast<std::size_t>(p.cells[static_cast<std::size_t>(m.from)].type)];
            if (gain > best) {
                best = gain;
                equal.clear();
            }
            if (gain == best) equal.push_back(m);
        }
        return equal[rng() % equal.size()];
    }
    const VariantTables& t;
};

// Zaehlt nur Material. Ein winziger Zufall je Stellung sorgt dafuer, dass
// unter gleich guten Zuegen nicht immer derselbe gewaehlt wird.
struct MaterialEvaluator : Evaluator {
    explicit MaterialEvaluator(const VariantTables& tables) : t(tables) {}
    int evaluate(const vmg::Position& p) override {
        int score = 0;
        for (int sq = 0; sq < t.squares; ++sq) {
            const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
            if (c.empty()) continue;
            const int worth = t.value[static_cast<std::size_t>(c.type)];
            score += c.color == p.side ? worth : -worth;
        }
        uint64_t h = position_hash(t, p) ^ salt;
        h *= 0x9E3779B97F4A7C15ULL;
        return score + static_cast<int>((h >> 40) % 7) - 3;
    }
    const VariantTables& t;
    uint64_t salt = 0;
};

struct MaterialPlayer : Player {
    MaterialPlayer(const VariantTables& tables, int d)
        : eval(tables), searcher(tables, eval, 14, SearchOptions::classic()), depth(d) {}
    void new_game() override {
        searcher.clear();
        fresh = true;
    }
    vmg::Move choose(const vmg::Position& p, const std::vector<uint64_t>& history, std::mt19937_64& rng,
                     MoveStats&) override {
        if (fresh) eval.salt = rng();
        fresh = false;
        searcher.clear();
        Limits limits;
        limits.max_depth = depth;
        limits.max_nodes = 2'000'000;
        return searcher.search(p, limits, history).best;
    }
    MaterialEvaluator eval;
    Searcher searcher;
    int depth;
    bool fresh = true;
};

struct SearchPlayer : Player, Judge {
    SearchPlayer(const VariantTables& tables, const PlayerSpec& s, const Model<float>* model,
                 const PolicyModel<float>* policy)
        : t(tables), spec(s) {
        if (model) {
            net_tables = std::make_unique<NetTables>(tables, *model);
            eval = std::make_unique<NetEvaluator>(*net_tables);
        } else {
            eval = std::make_unique<HandEvaluator>(tables);
        }
        SearchOptions options;
        if (!SearchOptions::parse(spec.search, options)) die("unknown search option in " + spec.search);
        if (policy) {
            policy_tables = std::make_unique<PolicyTables>(tables, *policy);
            options.policy = policy_tables.get();
        }
        searcher = std::make_unique<Searcher>(tables, *eval, 16, options);
    }
    void new_game() override { searcher->clear(); }

    SearchResult think(const vmg::Position& p, const std::vector<uint64_t>& history, std::mt19937_64& rng) {
        if (spec.has_level) return choose_move(*searcher, t, p, history, spec.level, spec.limits, rng);
        return searcher->search(p, spec.limits, history);
    }
    vmg::Move choose(const vmg::Position& p, const std::vector<uint64_t>& history, std::mt19937_64& rng,
                     MoveStats& stats) override {
        const double before = thread_cpu_seconds();
        const SearchResult r = think(p, history, rng);
        stats.cpu_seconds += thread_cpu_seconds() - before;
        stats.nodes += r.nodes;
        stats.depth += r.depth;
        ++stats.searched;
        return r.best;
    }

    int best(const vmg::Position& p, const std::vector<uint64_t>& history, vmg::Move& move) override {
        searcher->clear();
        const SearchResult r = searcher->search(p, spec.limits, history);
        move = r.best;
        return r.score;
    }
    int value_of(const vmg::Position& p, const std::vector<uint64_t>& history, const vmg::Move& move) override {
        const vmg::Position next = vmg::apply_move(t.v, p, move);
        const vmg::Status status = vmg::status(t.v, next);
        if (status == vmg::Status::Checkmate || status == vmg::Status::NoPieces) return kMate - 1;
        if (status == vmg::Status::Stalemate) return 0;
        std::vector<uint64_t> longer = history;
        longer.push_back(position_hash(t, p));
        searcher->clear();
        return -searcher->search(next, spec.limits, longer).score;
    }

    const VariantTables& t;
    PlayerSpec spec;
    std::unique_ptr<NetTables> net_tables;
    std::unique_ptr<PolicyTables> policy_tables;
    std::unique_ptr<Evaluator> eval;
    std::unique_ptr<Searcher> searcher;
};

} // namespace

PlayerSpec PlayerSpec::parse(const std::string& text) {
    PlayerSpec spec;
    std::stringstream in(text);
    std::string word;
    while (in >> word) {
        const std::size_t equals = word.find('=');
        const std::string key = word.substr(0, equals);
        const std::string value = equals == std::string::npos ? "" : word.substr(equals + 1);
        if (value.empty() && (key == "random" || key == "greedy" || key == "material" || key == "hand"))
            spec.kind = key;
        else if (key == "net") {
            spec.kind = "net";
            spec.net = value;
        } else if (key == "policy") spec.policy = value;
        else if (key == "search") spec.search = value;
        else if (key == "nodes") spec.limits.max_nodes = std::strtoull(value.c_str(), nullptr, 10);
        else if (key == "cpu") spec.limits.max_cpu_seconds = std::atof(value.c_str()) / 1000.0;
        else if (key == "time") spec.limits.max_seconds = std::atof(value.c_str()) / 1000.0;
        else if (key == "depth") {
            spec.limits.max_depth = std::atoi(value.c_str());
            spec.material_depth = spec.limits.max_depth;
        } else if (key == "level") {
            spec.has_level = true;
            if (!parse_level(value, spec.level)) die("unknown level " + value);
        } else die("unknown player word " + word);
    }
    if (spec.kind.empty()) die("player needs a kind: " + text);
    const bool searching = spec.kind == "hand" || spec.kind == "net";
    const bool limited = spec.limits.max_nodes || spec.limits.max_cpu_seconds > 0 || spec.limits.max_seconds > 0 ||
                         spec.limits.max_depth < 64;
    if (searching && !limited && !spec.has_level) die("search player needs nodes=, cpu=, time= or depth=: " + text);
    return spec;
}

void PlayerResources::load(const PlayerSpec& spec) {
    if (!spec.net.empty() && !nets_.count(spec.net)) {
        auto model = std::make_unique<Model<float>>();
        if (!model->load(spec.net)) die("cannot load net " + spec.net);
        nets_[spec.net] = std::move(model);
    }
    if (!spec.policy.empty() && !policies_.count(spec.policy)) {
        auto model = std::make_unique<PolicyModel<float>>();
        if (!model->load(spec.policy)) die("cannot load policy " + spec.policy);
        policies_[spec.policy] = std::move(model);
    }
}

std::unique_ptr<Player> PlayerResources::make(const PlayerSpec& spec, const VariantTables& tables) {
    if (spec.kind == "random") return std::make_unique<RandomPlayer>(tables);
    if (spec.kind == "greedy") return std::make_unique<GreedyPlayer>(tables);
    if (spec.kind == "material") return std::make_unique<MaterialPlayer>(tables, spec.material_depth);
    const Model<float>* net = spec.net.empty() ? nullptr : nets_.at(spec.net).get();
    const PolicyModel<float>* policy = spec.policy.empty() ? nullptr : policies_.at(spec.policy).get();
    return std::make_unique<SearchPlayer>(tables, spec, net, policy);
}

std::unique_ptr<Judge> PlayerResources::make_judge(const PlayerSpec& spec, const VariantTables& tables) {
    if (spec.kind != "hand" && spec.kind != "net") die("the judge must be a search player");
    const Model<float>* net = spec.net.empty() ? nullptr : nets_.at(spec.net).get();
    const PolicyModel<float>* policy = spec.policy.empty() ? nullptr : policies_.at(spec.policy).get();
    return std::make_unique<SearchPlayer>(tables, spec, net, policy);
}

} // namespace gnn
