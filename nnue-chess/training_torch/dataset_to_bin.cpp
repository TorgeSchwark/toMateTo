// Turns "fen;cp;stm[;result]" dataset lines into the 32-byte records
// nnue_model.py trains on.
//
//   g++ -O3 -std=c++20 -o data/dataset_to_bin dataset_to_bin.cpp
//   data/dataset_to_bin OUT_DIR SHARDS file.dataset [more.dataset ...]
//
// Writes OUT_DIR/train_00.bin ... and OUT_DIR/val.bin. Training positions go to
// a random shard each, so every shard is a random sample of everything. Every
// 100th block of 10000 lines is held out as val.bin: whole blocks, because
// positions of one game sit next to each other in the file.
// SHARDS 0 writes everything into OUT_DIR/all.bin in the order of the input.
//
// Record (little endian):
//   u64 occupancy      bit s = square s occupied, a1 = 0, b1 = 1, ... h8 = 63
//   u8  pieces[16]     one 4-bit code per occupied square in ascending order,
//                      low half first: type * 2 + colour, type P N B R Q K = 0..5
//   i16 cp             search score, side to move
//   u8  stm            0 white, 1 black
//   i8  result         1 won, 0 draw, -1 lost (side to move), 2 unknown
//   u32 reserved       0

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <random>
#include <string>
#include <string_view>
#include <vector>

namespace {

#pragma pack(push, 1)
struct Record {
    std::uint64_t occupancy;
    std::uint8_t pieces[16];
    std::int16_t cp;
    std::uint8_t stm;
    std::int8_t result;
    std::uint32_t reserved;
};
#pragma pack(pop)
static_assert(sizeof(Record) == 32);

constexpr long kBlockLines = 10000;
constexpr long kValEvery = 100;

int piece_code(char c) {
    static const char* order = "PpNnBbRrQqKk";
    const char* at = std::strchr(order, c);
    return at && c ? int(at - order) : -1;
}

bool parse_line(std::string_view line, Record& r) {
    const auto p1 = line.find(';');
    if (p1 == std::string_view::npos) return false;
    const auto p2 = line.find(';', p1 + 1);
    if (p2 == std::string_view::npos || p2 + 1 >= line.size()) return false;
    const auto p3 = line.find(';', p2 + 1);

    int board[64];
    std::fill(board, board + 64, -1);
    int square = 56, pieces = 0, kings[2] = {0, 0};
    for (char c : line.substr(0, p1)) {
        if (c == ' ') break;
        if (c == '/') {
            square -= 16;
        } else if (c >= '1' && c <= '8') {
            square += c - '0';
        } else {
            const int code = piece_code(c);
            if (code < 0 || square < 0 || square > 63) return false;
            board[square++] = code;
            if (code / 2 == 5) ++kings[code & 1];
            ++pieces;
        }
    }
    if (pieces < 2 || pieces > 32 || kings[0] != 1 || kings[1] != 1) return false;

    r = Record{};
    int n = 0;
    for (int s = 0; s < 64; ++s) {
        if (board[s] < 0) continue;
        r.occupancy |= 1ULL << s;
        r.pieces[n / 2] |= std::uint8_t(board[s] << (4 * (n % 2)));
        ++n;
    }

    char* end = nullptr;
    const std::string cp_text(line.substr(p1 + 1, p2 - p1 - 1));
    const long cp = std::strtol(cp_text.c_str(), &end, 10);
    if (end == cp_text.c_str()) return false;
    r.cp = std::int16_t(std::clamp(cp, -32000L, 32000L));

    const char stm = line[p2 + 1];
    if (stm != 'w' && stm != 'b') return false;
    r.stm = stm == 'b';

    r.result = 2;
    if (p3 != std::string_view::npos) {
        const std::string_view res = line.substr(p3 + 1);
        if (res == "1") r.result = 1;
        else if (res == "0") r.result = 0;
        else if (res == "-1") r.result = -1;
    }
    return true;
}

} // namespace

int main(int argc, char** argv) {
    if (argc < 4) {
        std::fprintf(stderr, "usage: %s OUT_DIR SHARDS file.dataset [more.dataset ...]\n", argv[0]);
        return 2;
    }
    const std::string out_dir = argv[1];
    const int shard_count = std::atoi(argv[2]);
    if (shard_count < 0 || shard_count > 256) {
        std::fprintf(stderr, "SHARDS must be 0..256\n");
        return 2;
    }
    const bool in_order = shard_count == 0;
    std::vector<std::ofstream> shards;
    for (int i = 0; i < std::max(1, shard_count); ++i) {
        char name[32];
        std::snprintf(name, sizeof name, "/train_%02d.bin", i);
        shards.emplace_back(out_dir + (in_order ? "/all.bin" : name), std::ios::binary);
        if (!shards.back()) {
            std::fprintf(stderr, "cannot write into %s\n", out_dir.c_str());
            return 1;
        }
    }
    std::ofstream val;
    if (!in_order) val.open(out_dir + "/val.bin", std::ios::binary);

    std::mt19937 rng(1);
    std::uniform_int_distribution<int> pick(0, std::max(1, shard_count) - 1);
    long lines = 0, train_n = 0, val_n = 0, bad = 0, with_result = 0;
    for (int a = 3; a < argc; ++a) {
        std::ifstream in(argv[a]);
        if (!in) {
            std::fprintf(stderr, "cannot read %s\n", argv[a]);
            return 1;
        }
        std::string line;
        while (std::getline(in, line)) {
            if (in.eof()) break; // no newline yet: still being written
            const long block = lines++ / kBlockLines;
            Record r;
            if (!parse_line(line, r)) {
                ++bad;
                continue;
            }
            with_result += r.result != 2;
            const bool is_val = !in_order && block % kValEvery == kValEvery - 1;
            std::ofstream& out = is_val ? val : shards[std::size_t(pick(rng))];
            out.write(reinterpret_cast<const char*>(&r), sizeof r);
            ++(is_val ? val_n : train_n);
        }
    }
    // A short input has no 100th block: hold out nothing rather than guess.
    std::printf("%ld training positions in %d shards, %ld validation positions, %ld bad lines, %.1f%% with a game result\n",
                train_n, shard_count, val_n, bad, 100.0 * double(with_result) / double(std::max(1L, train_n + val_n)));
    return 0;
}
