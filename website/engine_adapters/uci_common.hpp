#pragma once
// Minimaler UCI-Rahmen um die Suchfunktion einer toMateTo-Engine. Die Website
// spricht mit Engines ausschliesslich UCI ueber stdin/stdout - dadurch ist ihr
// egal, wie eine Version innen aussieht (anderes Netz, andere Architektur,
// komplett andere Engine). Neue Versionen sind einfach neue Programme.

#include <fcntl.h>
#include <unistd.h>

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <functional>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

#include "toMateTo_engine/move_generation/chess_board.h"
#include "toMateTo_engine/table_generation/TT.h"
#include "toMateTo_engine/table_generation/knight_tables.h"
#include "toMateTo_engine/table_generation/magic_gen.h"
#include "toMateTo_engine/table_generation/magic_king_tables.h"

namespace uci {

// Eine Variante der Analyse: der Zug und bis zu zwei Folgezuege.
struct Line {
    std::vector<std::string> pv;
    bool mate = false;
    int score = 0; // Sicht der Seite am Zug: Centibauern, bei mate Matt in so vielen Zuegen (negativ: gegen sie)
    int depth = 0;
};

struct Engine {
    std::string name;
    // Bester Zug in UCI-Notation, "" wenn es keinen gibt.
    std::function<std::string(const std::string& fen, double seconds)> search;
    // Erreichte Suchtiefe der letzten Suche; leer lassen, wenn unbekannt.
    std::function<int()> last_depth;
    // Die `lines` besten Zuege mit Folgezuegen (Befehl "analyse"); leer, wenn
    // die Engine das nicht kann.
    std::function<std::vector<Line>(const std::string& fen, double seconds, int lines)> analyse = {};
};

// Die Engine erzeugt ihre Magic-Tabellen beim Start, schreibt sie nach
// TABLE_DIR_PATH (hier ".") und liest sie von dort wieder ein. Jeder Prozess
// macht das in einem eigenen temporaeren Verzeichnis: sonst koennte eine
// gleichzeitig startende zweite Engine (genau das passiert beim Hot-Swap)
// eine halb geschriebene Datei lesen. Die Meldungen der Tabellenerzeugung
// gehen dabei nach /dev/null, damit stdout reines UCI bleibt.
inline void init_move_tables() {
    namespace fs = std::filesystem;
    const fs::path original = fs::current_path();

    std::string pattern = (fs::temp_directory_path() / "tomateto-tables-XXXXXX").string();
    std::vector<char> buffer(pattern.begin(), pattern.end());
    buffer.push_back('\0');
    if (!mkdtemp(buffer.data())) {
        std::perror("mkdtemp");
        std::exit(1);
    }
    const fs::path scratch = buffer.data();
    fs::current_path(scratch);

    std::fflush(stdout);
    const int saved_stdout = dup(STDOUT_FILENO);
    const int dev_null = open("/dev/null", O_WRONLY);
    dup2(dev_null, STDOUT_FILENO);
    close(dev_null);

    init_knight_table();
    init_magic_rook_or_bishop("rook");
    init_magic_rook_or_bishop("bishop");
    init_squares_in_between_table();
    init_square_on_the_line_table();
    init_king_mask();
    init_pinned_tables_rook_and_bishop();
    init_pawn_attack_lookup();
    init_direction_rays();
    init_rows();

    std::fflush(stdout);
    std::cout.flush();
    dup2(saved_stdout, STDOUT_FILENO);
    close(saved_stdout);

    fs::current_path(original);
    // Nur die beiden selbst erzeugten Dateien und das dann leere Verzeichnis.
    std::error_code ignored;
    fs::remove(scratch / "magic_table_rook.bin", ignored);
    fs::remove(scratch / "magic_table_bishop.bin", ignored);
    fs::remove(scratch, ignored);
}

// Beide Seiten brauchen genau einen Koenig - sonst stuerzt die Suche ab.
inline bool has_both_kings(const chess_board& board) {
    return __builtin_popcountll(board.white.king) == 1 && __builtin_popcountll(board.black.king) == 1;
}

// Der erlaubte Zug mit dieser UCI-Schreibweise; false, wenn es keinen gibt.
inline bool find_uci_move(chess_board& board, const std::string& text, Move& out) {
    MoveStacks stacks;
    find_all_moves(&stacks, &board);
    auto try_range = [&](Move* begin, Move* end) {
        for (Move* m = begin; m != end; ++m) {
            if (m->move_to_string(board.whites_turn) == text) {
                out = *m;
                return true;
            }
        }
        return false;
    };
    return try_range(stacks.capture_moves, stacks.capture_end) || try_range(stacks.normal_moves, stacks.normal_end);
}

inline bool apply_uci_move(chess_board& board, const std::string& text) {
    Move move;
    if (!find_uci_move(board, text, move)) return false;
    StateInfo state;
    make_move(&board, move, state);
    return true;
}

constexpr const char* kStartFen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";

// "position (startpos | fen <6 Felder>) [moves ...]" -> FEN; "" bei Fehlern.
inline std::string parse_position(std::istringstream& in) {
    std::string word, fen;
    if (!(in >> word)) return "";
    bool more = false;
    if (word == "startpos") {
        fen = kStartFen;
        more = static_cast<bool>(in >> word);
    } else if (word == "fen") {
        std::vector<std::string> fields;
        while ((more = static_cast<bool>(in >> word)) && word != "moves") fields.push_back(word);
        if (fields.size() < 2) return "";
        const char* defaults[6] = {"", "w", "-", "-", "0", "1"};
        for (std::size_t i = fields.size(); i < 6; ++i) fields.push_back(defaults[i]);
        for (std::size_t i = 0; i < 6; ++i) fen += (i ? " " : "") + fields[i];
    } else {
        return "";
    }

    chess_board board{};
    setup_fen_position(board, fen);
    if (!has_both_kings(board)) return "";
    if (more && word == "moves") {
        std::string move;
        while (in >> move)
            if (!apply_uci_move(board, move)) return "";
        fen = board_to_fen(board);
    }
    return fen;
}

// Bedenkzeit in Sekunden aus einem "go"-Befehl.
inline double think_time(std::istringstream& in, bool white_to_move) {
    long movetime = -1, wtime = -1, btime = -1, winc = 0, binc = 0;
    bool infinite = false;
    std::string word;
    while (in >> word) {
        if (word == "movetime") in >> movetime;
        else if (word == "wtime") in >> wtime;
        else if (word == "btime") in >> btime;
        else if (word == "winc") in >> winc;
        else if (word == "binc") in >> binc;
        else if (word == "infinite") infinite = true;
    }
    if (movetime >= 0) return std::max(0.01, movetime / 1000.0);
    const long left = white_to_move ? wtime : btime;
    if (left >= 0) {
        const double seconds = left / 1000.0;
        const double increment = (white_to_move ? winc : binc) / 1000.0;
        return std::clamp(seconds / 30.0 + 0.8 * increment, 0.01, std::max(0.01, seconds - 0.05));
    }
    return infinite ? 5.0 : 1.0;
}

// Die Suche laeuft synchron; "stop" hat deshalb keine Wirkung, die Zeit wird
// ueber "go movetime" begrenzt.
inline int loop(const Engine& engine) {
    std::string fen = kStartFen;
    std::string line;
    while (std::getline(std::cin, line)) {
        std::istringstream in(line);
        std::string command;
        if (!(in >> command)) continue;
        if (command == "uci") {
            std::cout << "id name " << engine.name << "\nid author toMateTo\nuciok" << std::endl;
        } else if (command == "isready") {
            std::cout << "readyok" << std::endl;
        } else if (command == "ucinewgame") {
            std::fill(transposition_table.begin(), transposition_table.end(), TTEntry{});
        } else if (command == "position") {
            fen = parse_position(in);
            if (fen.empty()) std::cout << "info string invalid position" << std::endl;
        } else if (command == "go") {
            std::string best;
            if (!fen.empty()) {
                chess_board board{};
                setup_fen_position(board, fen);
                const double seconds = think_time(in, board.whites_turn);
                best = engine.search(fen, seconds);
                if (engine.last_depth) std::cout << "info depth " << engine.last_depth() << "\n";
            }
            std::cout << "bestmove " << (best.empty() ? "0000" : best) << std::endl;
        } else if (command == "analyse") {
            // analyse movetime <ms> lines <n>: eine "info multipv"-Zeile je
            // Variante, dann "analysisdone"
            long movetime = 1000;
            int lines = 3;
            std::string word;
            while (in >> word) {
                if (word == "movetime") in >> movetime;
                else if (word == "lines") in >> lines;
            }
            if (!engine.analyse) {
                std::cout << "info string analysis not supported\n";
            } else if (!fen.empty()) {
                const std::vector<Line> found = engine.analyse(
                    fen, std::clamp(movetime, 50L, 60000L) / 1000.0, std::clamp(lines, 1, 5));
                for (std::size_t i = 0; i < found.size(); ++i) {
                    const Line& line = found[i];
                    std::cout << "info multipv " << i + 1 << " depth " << line.depth << " score "
                              << (line.mate ? "mate " : "cp ") << line.score << " pv";
                    for (const std::string& move : line.pv) std::cout << ' ' << move;
                    std::cout << "\n";
                }
            }
            std::cout << "analysisdone" << std::endl;
        } else if (command == "quit") {
            break;
        }
    }
    return 0;
}

} // namespace uci
