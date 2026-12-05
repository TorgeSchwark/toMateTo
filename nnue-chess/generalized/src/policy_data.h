#pragma once
// Trainingsdaten des Fokus-Netzes: Stellung + der Zug, den die Lehrer-Suche
// gewaehlt hat. PRAEFIX.variants wie bei den Bewertungsdaten, die Stellungen
// in PRAEFIX.moves (nur anhaengen; ein abgeschnittenes Ende stoert nicht).

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <memory>
#include <string>
#include <unordered_map>
#include <vector>

#include "data_io.h"
#include "games.h"

namespace gnn {

#pragma pack(push, 1)
struct MoveHeader {
    uint32_t seed;
    uint8_t side;
    uint16_t ep_square, ep_victim; // Feld + 1, 0 = keins
    uint16_t from, to;
    int8_t promo;
    uint8_t kind;
    uint16_t pieces;
};
#pragma pack(pop)

inline void encode_move_record(uint32_t seed, const vmg::Position& p, int squares, const vmg::Move& best,
                               std::vector<char>& out) {
    std::vector<RecordPiece> pieces;
    for (int sq = 0; sq < squares; ++sq) {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
        if (!c.empty())
            pieces.push_back({static_cast<uint8_t>(sq & 255),
                              static_cast<uint8_t>(c.type | (c.color << 5) | ((c.moved ? 1 : 0) << 6) | ((sq >> 8) << 7))});
    }
    const MoveHeader header{seed,
                            static_cast<uint8_t>(p.side),
                            static_cast<uint16_t>(p.ep_square + 1),
                            static_cast<uint16_t>(p.ep_victim + 1),
                            static_cast<uint16_t>(best.from),
                            static_cast<uint16_t>(best.to),
                            static_cast<int8_t>(best.promo),
                            static_cast<uint8_t>(best.kind),
                            static_cast<uint16_t>(pieces.size())};
    const char* h = reinterpret_cast<const char*>(&header);
    out.insert(out.end(), h, h + sizeof(header));
    const char* b = reinterpret_cast<const char*>(pieces.data());
    out.insert(out.end(), b, b + pieces.size() * sizeof(RecordPiece));
}

// Ein Zug in 8 Bytes (fuer die Merkmale reichen Start, Ziel, Umwandlung, Art)
struct SmallMove {
    uint16_t from, to;
    int8_t promo;
    uint8_t kind;
    vmg::Move move() const {
        vmg::Move m;
        m.from = from;
        m.to = to;
        m.promo = promo;
        m.kind = static_cast<vmg::Kind>(kind);
        return m;
    }
};

struct PolicyExample {
    uint32_t variant = 0;
    uint8_t side = 0;
    int16_t ep_square = -1, ep_victim = -1;
    uint32_t first_piece = 0, first_move = 0;
    uint16_t pieces = 0, moves = 0, best = 0;
};

struct PolicyDataset {
    std::vector<std::unique_ptr<VariantTables>> tables;
    std::vector<uint64_t> seeds;
    std::vector<RecordPiece> pieces;
    std::vector<SmallMove> moves;
    std::vector<PolicyExample> examples;

    vmg::Position position(const PolicyExample& e) const {
        vmg::Position p;
        p.side = e.side ? vmg::BLACK : vmg::WHITE;
        p.ep_square = e.ep_square;
        p.ep_victim = e.ep_victim;
        for (uint32_t i = e.first_piece; i < e.first_piece + e.pieces; ++i)
            p.cells[pieces[i].square | ((pieces[i].info >> 7) << 8)] = vmg::Cell{static_cast<int8_t>(pieces[i].info & 31),
                                                  static_cast<vmg::Color>((pieces[i].info >> 5) & 1),
                                                  static_cast<uint8_t>((pieces[i].info >> 6) & 1)};
        return p;
    }
    // Nimmt die Stellung auf, wenn der Lehrerzug erlaubt ist und es eine Wahl gab.
    bool add(uint32_t variant, const vmg::Position& p, const vmg::Move& best) {
        const VariantTables& t = *tables[variant];
        const std::vector<vmg::Move> legal = vmg::legal_moves(t.v, p);
        if (legal.size() < 2 || legal.size() > 65000) return false;
        PolicyExample e;
        e.variant = variant;
        e.side = static_cast<uint8_t>(p.side);
        e.ep_square = static_cast<int16_t>(p.ep_square);
        e.ep_victim = static_cast<int16_t>(p.ep_victim);
        int found = -1;
        for (std::size_t i = 0; i < legal.size(); ++i)
            if (legal[i].same_as(best)) found = static_cast<int>(i);
        if (found < 0) return false;
        e.best = static_cast<uint16_t>(found);
        e.first_move = static_cast<uint32_t>(moves.size());
        e.moves = static_cast<uint16_t>(legal.size());
        for (const vmg::Move& m : legal)
            moves.push_back({static_cast<uint16_t>(m.from), static_cast<uint16_t>(m.to), static_cast<int8_t>(m.promo),
                             static_cast<uint8_t>(m.kind)});
        e.first_piece = static_cast<uint32_t>(pieces.size());
        for (int sq = 0; sq < t.squares; ++sq) {
            const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
            if (!c.empty())
                pieces.push_back({static_cast<uint8_t>(sq & 255),
                                  static_cast<uint8_t>(c.type | (c.color << 5) | ((c.moved ? 1 : 0) << 6) | ((sq >> 8) << 7))});
        }
        e.pieces = static_cast<uint16_t>(pieces.size() - e.first_piece);
        examples.push_back(e);
        return true;
    }
};

// Haengt alle Beispiele aus PRAEFIX an; hoechstens `limit` (0 = alle).
inline bool load_policy_data(const std::string& prefix, PolicyDataset& data, std::string& error,
                             std::size_t limit = 0) {
    std::ifstream variants(prefix + ".variants");
    if (!variants) {
        error = "cannot open " + prefix + ".variants";
        return false;
    }
    std::unordered_map<uint64_t, uint32_t> index;
    for (std::size_t i = 0; i < data.seeds.size(); ++i) index[data.seeds[i]] = static_cast<uint32_t>(i);
    std::unordered_map<uint64_t, std::string> texts;
    std::string line;
    while (std::getline(variants, line)) {
        const std::size_t tab = line.find('\t');
        if (tab != std::string::npos) texts[std::stoull(line.substr(0, tab))] = line.substr(tab + 1);
    }
    std::FILE* f = std::fopen((prefix + ".moves").c_str(), "rb");
    if (!f) {
        error = "cannot open " + prefix + ".moves";
        return false;
    }
    MoveHeader header;
    std::vector<RecordPiece> pieces;
    const std::size_t before = data.examples.size();
    while (std::fread(&header, sizeof(header), 1, f) == 1) {
        pieces.resize(header.pieces);
        if (header.pieces > vmg::kMaxSquares ||
            std::fread(pieces.data(), sizeof(RecordPiece), pieces.size(), f) != pieces.size())
            break;
        auto found = index.find(header.seed);
        if (found == index.end()) {
            const auto text = texts.find(header.seed);
            if (text == texts.end()) continue;
            vmg::Variant v;
            std::string problem;
            if (!variant_from_text(text->second, v, problem)) {
                error = "bad variant for seed " + std::to_string(header.seed) + ": " + problem;
                std::fclose(f);
                return false;
            }
            found = index.emplace(header.seed, static_cast<uint32_t>(data.tables.size())).first;
            data.seeds.push_back(header.seed);
            data.tables.push_back(std::make_unique<VariantTables>(v));
        }
        const VariantTables& t = *data.tables[found->second];
        vmg::Position p;
        p.side = header.side ? vmg::BLACK : vmg::WHITE;
        p.ep_square = static_cast<int>(header.ep_square) - 1;
        p.ep_victim = static_cast<int>(header.ep_victim) - 1;
        bool ok = p.ep_square < t.squares && p.ep_victim < t.squares;
        for (const RecordPiece& r : pieces) {
            const int type = r.info & 31;
            const int square = r.square | ((r.info >> 7) << 8);
            if (square >= t.squares || type >= t.types) {
                ok = false;
                break;
            }
            p.cells[square] = vmg::Cell{static_cast<int8_t>(type), static_cast<vmg::Color>((r.info >> 5) & 1),
                                          static_cast<uint8_t>((r.info >> 6) & 1)};
        }
        if (!ok) continue;
        vmg::Move best;
        best.from = header.from;
        best.to = header.to;
        best.promo = header.promo;
        best.kind = static_cast<vmg::Kind>(header.kind);
        data.add(found->second, p, best);
        if (limit && data.examples.size() - before >= limit) break;
    }
    std::fclose(f);
    return true;
}

} // namespace gnn
