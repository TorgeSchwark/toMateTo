#!/usr/bin/env python3
"""How strong is the generalized engine at standard chess? It plays Stockfish
at set UCI_Elo levels, both with the same time per move.

    python3 chess_elo.py --net hand                      # rule-based evaluation
    python3 chess_elo.py --net runs/<Spiel>/best.gnn     # a trained net

The engine gets standard chess as an ordinary game description (variants.py of
the website); the move generator of the website referees (check, mate,
stalemate); repetition, the 50-move rule and bare material are counted here.
The result is an estimate on Stockfish's UCI_Elo scale at this move time.
Results: measurements/chess_elo_<label>.json
"""
import argparse
import json
import math
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEBSITE = HERE.parent.parent / "website"
sys.path.insert(0, str(WEBSITE))
sys.path.insert(0, str(HERE.parent / "investigation"))
import variants  # noqa: E402
from movegen import Movegen  # noqa: E402
from variant_engine import Session, history_text  # noqa: E402
import common  # noqa: E402  (investigation: path of Stockfish)

# order of the piece types in the standard description: K Q R B N P
PROMOTIONS = {"q": 1, "r": 2, "b": 3, "n": 4}
LETTERS = {v: k for k, v in PROMOTIONS.items()}
# short book openings (UCI), each played with both colours
OPENINGS = ["e2e4 e7e5", "e2e4 c7c5", "e2e4 e7e6", "e2e4 c7c6", "d2d4 d7d5", "d2d4 g8f6",
            "c2c4 e7e5", "g1f3 d7d5", "d2d4 g8f6 c2c4 e7e6", "e2e4 e7e5 g1f3 b8c6",
            "e2e4 d7d6", "d2d4 f7f5", "c2c4 g8f6", "e2e4 g7g6", "d2d4 d7d6", "b1c3 d7d5"]


def index(name: str) -> int:
    return (int(name[1]) - 1) * 8 + "abcdefgh".index(name[0])


def square(i: int) -> str:
    return "abcdefgh"[i % 8] + str(i // 8 + 1)


def to_vmg(uci: str, legal: list) -> list:
    source, target = index(uci[:2]), index(uci[2:4])
    promo = PROMOTIONS[uci[4]] if len(uci) > 4 else -1
    for move in legal:
        if move[0] == source and move[1] == target and move[2] == promo:
            return move[:4]
    raise ValueError(f"not legal: {uci}")


def to_uci(move: list) -> str:
    return square(move[0]) + square(move[1]) + (LETTERS.get(move[2], "") if move[2] >= 0 else "")


class Stockfish:
    def __init__(self, elo: int):
        self.p = subprocess.Popen([str(common.STOCKFISH)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        for line in ("uci", "setoption name Threads value 1", "setoption name Hash value 16",
                     "setoption name UCI_LimitStrength value true", f"setoption name UCI_Elo value {elo}", "isready"):
            self.send(line)
        self.until("readyok")

    def send(self, line):
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()

    def until(self, word):
        for line in self.p.stdout:
            if line.startswith(word):
                return line
        raise RuntimeError("stockfish ended")

    def move(self, moves, ms):
        self.send("position startpos" + (" moves " + " ".join(moves) if moves else ""))
        self.send(f"go movetime {ms}")
        return self.until("bestmove").split()[1]

    def close(self):
        self.p.kill()
        self.p.wait()


def bare(cells) -> bool:
    """Nobody can mate any more: only kings, or one minor piece left."""
    pieces = [c[0] for c in cells if c]
    others = [t for t in pieces if t != 0]
    return not others or (len(others) == 1 and others[0] in (3, 4))


def play(number, opening, gnn_white, elo, args, protocol, movegen):
    command = [str(args.binary), "--net", str(args.net), "--serve", "--seed", str(1000 + number)]
    if args.policy != "none":
        command += ["--policy", args.policy]
    gnn = Session(command, " ".join(protocol.split()), ())
    sf = Stockfish(elo)
    sf.send("ucinewgame")
    history, uci, seen, quiet = [], [], {}, 0
    try:
        for text in opening.split():
            state = movegen.variant_state(protocol, history)
            history.append(to_vmg(text, state["legal"]))
            uci.append(text)
        while True:
            state = movegen.variant_state(protocol, history)
            if state["status"] != "ongoing":
                if state["status"] == "checkmate":
                    winner_white = state["turn"] == "b"
                    return (1.0 if winner_white == gnn_white else 0.0), "checkmate", len(uci)
                return 0.5, state["status"], len(uci)
            key = json.dumps([state["cells"], state["turn"]])
            seen[key] = seen.get(key, 0) + 1
            if seen[key] >= 3:
                return 0.5, "repetition", len(uci)
            if quiet >= 100:
                return 0.5, "50 moves", len(uci)
            if bare(state["cells"]) or len(uci) >= 400:
                return 0.5, "bare or too long", len(uci)
            gnn_to_move = (state["turn"] == "w") == gnn_white
            if gnn_to_move:
                answer = gnn.ask(f"go {args.movetime} stark {history_text(history)}", args.movetime / 1000 + 30)
                move = answer["move"]
                text = to_uci(move)
            else:
                text = sf.move(uci, args.movetime)
                move = to_vmg(text, state["legal"])
            mover = state["cells"][move[0]]
            quiet = 0 if (state["cells"][move[1]] is not None or mover[0] == 5) else quiet + 1
            history.append(list(move[:4]))
            uci.append(text)
    finally:
        gnn.close()
        sf.close()


def expected(difference: float) -> float:
    return 1 / (1 + 10 ** (-difference / 400))


def estimate(results):
    """The rating that explains all results against the Stockfish levels."""
    low, high = 0.0, 4000.0
    for _ in range(60):
        middle = (low + high) / 2
        surplus = sum(r["score"] - expected(middle - r["elo"]) for r in results)
        low, high = (middle, high) if surplus > 0 else (low, middle)
    rating = (low + high) / 2
    information = sum(expected(rating - r["elo"]) * (1 - expected(rating - r["elo"])) for r in results)
    margin = 1.96 * 400 / math.log(10) / math.sqrt(max(information, 1e-9))
    return round(rating), round(margin)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--net", default="hand", help="'hand' or a .gnn file")
    p.add_argument("--policy", default="auto",
                   help="focus net: a .pol file, 'none', or 'auto' (like the website: the run's best.pol, "
                        "else the general one)")
    p.add_argument("--binary", default=str(WEBSITE / "runtime" / "bin" / "vplay"))
    p.add_argument("--levels", default="1600,1900,2200")
    p.add_argument("--games", type=int, default=16, help="games per level (opening pairs, both colours)")
    p.add_argument("--movetime", type=int, default=500, help="milliseconds per move, both sides")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--label", default="")
    args = p.parse_args()
    if args.net != "hand":
        args.net = str(Path(args.net).resolve())
    if args.policy == "auto":
        own = None if args.net == "hand" else Path(args.net).parent / "best.pol"
        args.policy = str(own if own and own.is_file() else HERE / "nets" / "start.pol")
    elif args.policy != "none":
        args.policy = str(Path(args.policy).resolve())
    args.binary = str(Path(args.binary).resolve())
    movegen = Movegen(WEBSITE / "runtime" / "bin" / "vmg_cli")
    protocol = variants.to_protocol(variants.standard_chess())

    jobs = queue.Queue()
    for elo in (int(x) for x in args.levels.split(",")):
        for i in range(args.games):
            jobs.put((len(OPENINGS) * elo + i, OPENINGS[(i // 2) % len(OPENINGS)], i % 2 == 0, elo))
    total, results, lock, started = jobs.qsize(), [], threading.Lock(), time.time()
    label = args.label or Path(args.net).stem
    out = HERE / "measurements" / f"chess_elo_{label}.json"
    out.parent.mkdir(exist_ok=True)

    def worker():
        while True:
            try:
                number, opening, white, elo = jobs.get_nowait()
            except queue.Empty:
                return
            try:
                score, reason, plies = play(number, opening, white, elo, args, protocol, movegen)
            except Exception as error:  # reported, not silently counted
                print(f"game against {elo} failed: {error!r}", flush=True)
                continue
            with lock:
                results.append({"elo": elo, "score": score, "reason": reason, "plies": plies, "white": white,
                                "opening": opening})
                rating, margin = estimate(results)
                by = {}
                for r in results:
                    by.setdefault(r["elo"], []).append(r["score"])
                print(f"{len(results):>3}/{total}  vs {elo}: {score} ({reason}, {plies} plies)   "
                      f"estimate {rating} +-{margin}", flush=True)
                out.write_text(json.dumps({"net": args.net, "policy": args.policy, "binary": args.binary,
                                           "movetime_ms": args.movetime, "estimate": rating,
                                           "margin": margin, "games": len(results),
                                           "scores": {str(k): [sum(v), len(v)] for k, v in sorted(by.items())},
                                           "minutes": round((time.time() - started) / 60, 1),
                                           "results": results}, indent=1))

    threads = [threading.Thread(target=worker) for _ in range(args.workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    rating, margin = estimate(results)
    print(f"\n{label}: about {rating} +-{margin} Elo (Stockfish UCI_Elo, {args.movetime} ms per move, "
          f"{len(results)} games)")


if __name__ == "__main__":
    main()
