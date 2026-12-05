// UCI-Programm um die klassische toMateTo-Engine (PeSTO-Bewertung). Die
// Engine-Quellen unter ../../toMateTo_engine werden nur gelesen und
// mitkompiliert - hier steht keine Kopie ihrer Logik.

#include "toMateTo_engine/toMateTo/eval.h"
#include "toMateTo_engine/toMateTo/toMateTo.h"
#include "uci_common.hpp"

int main() {
    uci::init_move_tables();
    pesto_init_tables();
    init_zobrist();

    uci::Engine engine;
    engine.name = "toMateTo classic";
    engine.search = [](const std::string& fen, double seconds) { return alpha_beta_tt_toMateTo(fen, seconds); };
    return uci::loop(engine);
}
