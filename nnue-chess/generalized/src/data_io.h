#pragma once
// Datensatz auf der Platte: PRAEFIX.variants (je Zeile "seed<TAB>Variante")
// und PRAEFIX.bin (Stellungen). Beide werden nur angehaengt, immer eine ganze
// Variante auf einmal - ein abgebrochener Lauf laesst sich weiterverwenden.

#include <cstdint>
#include <cstdio>
#include <fstream>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

#include "games.h"
#include "trainer.h"

namespace gnn {

#pragma pack(push, 1)
struct RecordHeader {
    uint32_t seed;
    int16_t score;
    uint8_t result; // 0 verloren, 1 remis, 2 gewonnen (Seite am Zug)
    uint8_t side;
    uint16_t pieces;
};
struct RecordPiece {
    uint8_t square;
    uint8_t info; // Typ (5 Bit) | Farbe << 5 | gezogen << 6 | Feld >= 256 << 7
};
#pragma pack(pop)

inline void encode_record(uint32_t seed, const vmg::Position& p, int squares, int score, int result,
                          std::vector<char>& out) {
    std::vector<RecordPiece> pieces;
    for (int sq = 0; sq < squares; ++sq) {
        const vmg::Cell& c = p.cells[static_cast<std::size_t>(sq)];
        if (!c.empty())
            pieces.push_back({static_cast<uint8_t>(sq & 255),
                              static_cast<uint8_t>(c.type | (c.color << 5) | ((c.moved ? 1 : 0) << 6) | ((sq >> 8) << 7))});
    }
    RecordHeader header{seed, static_cast<int16_t>(std::clamp(score, -30000, 30000)), static_cast<uint8_t>(result),
                        static_cast<uint8_t>(p.side), static_cast<uint16_t>(pieces.size())};
    const char* h = reinterpret_cast<const char*>(&header);
    out.insert(out.end(), h, h + sizeof(header));
    const char* b = reinterpret_cast<const char*>(pieces.data());
    out.insert(out.end(), b, b + pieces.size() * sizeof(RecordPiece));
}

// Stellung aus einem Datensatz; false, wenn sie nicht zum Spiel passt
inline bool decode_record(const RecordHeader& header, const std::vector<RecordPiece>& pieces, int squares, int types,
                          vmg::Position& p) {
    p = vmg::Position{};
    p.side = header.side ? vmg::BLACK : vmg::WHITE;
    for (const RecordPiece& r : pieces) {
        const int type = r.info & 31;
        const int square = r.square | ((r.info >> 7) << 8);
        if (square >= squares || type >= types) return false;
        p.cells[static_cast<std::size_t>(square)] =
            vmg::Cell{static_cast<int8_t>(type), static_cast<vmg::Color>((r.info >> 5) & 1),
                      static_cast<uint8_t>((r.info >> 6) & 1)};
    }
    return true;
}

// Alle Stellungen von PRAEFIX.bin eines einzelnen Spiels; false, wenn die
// Datei fehlt. use(stellung, suchwert, ergebnis) - alles aus Sicht der Seite am Zug.
template <class Use>
inline bool for_each_position(const std::string& prefix, int squares, int types, Use&& use) {
    std::FILE* f = std::fopen((prefix + ".bin").c_str(), "rb");
    if (!f) return false;
    RecordHeader header;
    std::vector<RecordPiece> pieces;
    vmg::Position p;
    while (std::fread(&header, sizeof(header), 1, f) == 1) {
        pieces.resize(header.pieces);
        if (header.pieces > vmg::kMaxSquares ||
            std::fread(pieces.data(), sizeof(RecordPiece), pieces.size(), f) != pieces.size())
            break; // abgeschnittenes Ende eines unterbrochenen Laufs
        if (decode_record(header, pieces, squares, types, p)) use(p, static_cast<int>(header.score), static_cast<int>(header.result));
    }
    std::fclose(f);
    return true;
}

// Haengt alle Stellungen aus PRAEFIX an `data` an. false bei Fehlern.
inline bool load_dataset(const std::string& prefix, Dataset& data, std::string& error) {
    std::ifstream variants(prefix + ".variants");
    if (!variants) {
        error = "cannot open " + prefix + ".variants";
        return false;
    }
    std::unordered_map<uint64_t, uint32_t> index;
    for (std::size_t i = 0; i < data.seeds.size(); ++i) index[data.seeds[i]] = static_cast<uint32_t>(i);
    std::string line;
    while (std::getline(variants, line)) {
        const std::size_t tab = line.find('\t');
        if (tab == std::string::npos) continue;
        const uint64_t seed = std::stoull(line.substr(0, tab));
        if (index.count(seed)) continue;
        vmg::Variant v;
        std::string problem;
        if (!variant_from_text(line.substr(tab + 1), v, problem)) {
            error = "bad variant for seed " + std::to_string(seed) + ": " + problem;
            return false;
        }
        index[seed] = static_cast<uint32_t>(data.tables.size());
        data.seeds.push_back(seed);
        data.tables.push_back(std::make_unique<VariantTables>(v));
    }
    std::FILE* f = std::fopen((prefix + ".bin").c_str(), "rb");
    if (!f) {
        error = "cannot open " + prefix + ".bin";
        return false;
    }
    RecordHeader header;
    std::vector<RecordPiece> pieces;
    while (std::fread(&header, sizeof(header), 1, f) == 1) {
        pieces.resize(header.pieces);
        if (header.pieces > vmg::kMaxSquares ||
            std::fread(pieces.data(), sizeof(RecordPiece), pieces.size(), f) != pieces.size())
            break; // abgeschnittenes Ende eines unterbrochenen Laufs
        const auto found = index.find(header.seed);
        if (found == index.end()) continue;
        const VariantTables& t = *data.tables[found->second];
        vmg::Position p;
        if (decode_record(header, pieces, t.squares, t.types, p)) data.add(found->second, p, header.score, header.result);
    }
    std::fclose(f);
    return true;
}

} // namespace gnn
