"""Misst die Abstaende der Schach-Stufen: Partien der Stufen gegeneinander (nur Messung, kein Server)."""
import math, random, sys, time, json
from pathlib import Path
sys.path.insert(0, '/home/MyProjects/toMateTo/website')
from concurrent.futures import ThreadPoolExecutor
from engine_levels import CHESS_STYLE, pick_line
from engine_pool import EnginePool
from chess_analyst import ChessAnalyst
from movegen import Movegen, START_FEN
from rules import standard_outcome, position_key
import config

runtime = Path('/home/MyProjects/toMateTo/website/runtime')
movegen = Movegen(config.movegen_binary(runtime))
pool = EnginePool(runtime, movegen, max_searches=4, log=lambda *a: None)
pool.sync()
analyst = ChessAnalyst(runtime)
BASE = float(sys.argv[1]) if len(sys.argv) > 1 else 1.0
N = int(sys.argv[2]) if len(sys.argv) > 2 else 12
PAIRS = [p.split('-') for p in (sys.argv[3] if len(sys.argv) > 3 else 'l2-l1,l3-l2,l4-l3,l5-l4,l6-l5,l7-l6,l8-l7').split(',')]

def choose(level, fen, rng):
    share, lines, margin, warmth = CHESS_STYLE[level]
    ms = max(10, int(BASE * 1000 * share))
    if lines:
        try:
            found = analyst.analyse(fen, ms, lines)['lines']
            if found:
                return pick_line(found, margin, warmth, rng)['moves'][0]
        except Exception:
            pass
    return pool.best_move(fen, ms)['move']

def play(white, black, opening_seed):
    rng = random.Random(opening_seed)
    fen = START_FEN
    keys = [position_key(fen)]
    state = movegen.position(fen)
    for _ in range(4):
        move = rng.choice(state['legal_uci'])
        state = movegen.position(state['fen'], move)
        keys.append(position_key(state['fen']))
    levels = {'w': white, 'b': black}
    chooser = random.Random(opening_seed * 7 + 1)
    for ply in range(160):
        outcome = standard_outcome(state, keys)
        if outcome:
            return {'w': 1.0, 'b': 0.0, '': 0.5}[outcome[0]]
        move = choose(levels[state['turn']], state['fen'], chooser)
        state = movegen.position(state['fen'], move)
        keys.append(position_key(state['fen']))
    return 0.5

def elo(score, n):
    score = min(max(score, 0.5 / n), 1 - 0.5 / n)
    return -400 * math.log10(1 / score - 1)

for a, b in PAIRS:
    jobs = []
    for i in range(N // 2):
        jobs.append((a, b, i, 'a'))
        jobs.append((b, a, i, 'b'))   # gleiche Eroeffnung, Farben getauscht
    def run(job):
        w, bl, seed, mine = job
        r = play(w, bl, 1000 + seed)
        return r if mine == 'a' else 1 - r
    with ThreadPoolExecutor(3) as ex:
        results = list(ex.map(run, jobs))
    score = sum(results) / len(results)
    print(f"{a} vs {b}: {sum(results):.1f}/{len(results)}  Elo {elo(score, len(results)):+.0f}", flush=True)
