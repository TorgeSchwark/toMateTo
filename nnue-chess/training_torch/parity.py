#!/usr/bin/env python3
"""Does the C++ engine compute what PyTorch trained?

  ../.venv/bin/python parity.py --run runs/NAME --data data/NAME [--engine ../build/nnue_uci]

Compares, on held-out positions, three evaluations of the same net:
  engine    the C++ engine's static evaluation of the exported file
  integers  the exported numbers evaluated again in Python (must be identical)
  training  the PyTorch model as trained (may differ by a few centipawns)
It also checks the exported file against the saved model.
"""

import argparse
import os
import shlex
import subprocess
import sys

import nnue_model as nm
import torch


def fen_of(record):
    """Piece placement and side to move are all a static evaluation needs."""
    occupancy = int.from_bytes(bytes(record[0:8].tolist()), "little")
    codes = []
    for byte in record[8:24].tolist():
        codes += [byte & 15, byte >> 4]
    board, n = {}, 0
    for square in range(64):
        if occupancy >> square & 1:
            board[square] = "PpNnBbRrQqKk"[codes[n]]
            n += 1
    ranks = []
    for rank in range(7, -1, -1):
        text, empty = "", 0
        for file in range(8):
            piece = board.get(rank * 8 + file)
            if piece is None:
                empty += 1
                continue
            text += (str(empty) if empty else "") + piece
            empty = 0
        ranks.append(text + (str(empty) if empty else ""))
    return "/".join(ranks) + (" b" if int(record[26]) else " w") + " - - 0 1"


def engine_evals(engine, net_arguments, fens):
    commands = "".join(f"position fen {fen}\neval\n" for fen in fens) + "quit\n"
    done = subprocess.run([engine, *net_arguments, "--tablebase-dir", ""], input=commands,
                          capture_output=True, text=True, timeout=600)
    # The engine's start-up messages do not end with a newline, so the first
    # answer can be glued to them: look for the text anywhere in a line.
    values = [int(line.split("eval cp ")[1].split()[0]) for line in done.stdout.splitlines() if "eval cp " in line]
    if len(values) != len(fens):
        sys.exit(f"the engine answered {len(values)} of {len(fens)} positions:\n{done.stderr[-2000:]}")
    return values


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--run", required=True)
    p.add_argument("--data", required=True)
    p.add_argument("--engine", default=os.path.join(here, "..", "build", "nnue_uci"))
    p.add_argument("--positions", type=int, default=500)
    args = p.parse_args()

    saved = torch.load(os.path.join(args.run, "model.pt"), map_location="cpu", weights_only=True)
    acc, h1, h2, h3 = (int(x) for x in saved["arch"].split(","))
    scheme = nm.Buckets(saved["buckets"])
    model = nm.Nnue(acc, h1, h2, h3, scheme.total)
    model.load_state_dict(saved["model"])
    model.eval()

    val = nm.read_records(os.path.join(args.data, "val.bin"))
    picks = torch.linspace(0, val.shape[0] - 1, min(args.positions, val.shape[0])).long()
    records = val[picks]
    d = nm.decode(records)
    bucket = scheme.of(d)

    with open(os.path.join(args.run, "net.txt")) as f:
        net_arguments = shlex.split(f.read())
    engine = engine_evals(args.engine, net_arguments, [fen_of(r) for r in records])
    integers = nm.integer_eval(model.integer_tables(), d["own"], d["other"], bucket)
    with torch.no_grad():
        trained = (model(d["own"], d["other"], bucket) * nm.CP_SCALE).tolist()

    exact = sum(a == b for a, b in zip(engine, integers))
    gaps = sorted(abs(a - b) for a, b in zip(engine, trained))
    n = len(engine)
    print(f"{n} positions, {int(d['pieces'].min())}-{int(d['pieces'].max())} pieces, {scheme.text}: "
          f"{model.buckets} bucket(s), {len(set(bucket.tolist()))} of them used here")
    print(f"  engine == exported integers: {exact}/{n}")
    print(f"  |engine - trained model| in cp: median {gaps[n // 2]:.1f}, 95% {gaps[int(n * 0.95)]:.1f}, max {gaps[-1]:.1f}")
    score = d["cp"].tolist()
    agree = [(a > 0) == (s > 0) for a, s in zip(engine, score) if abs(s) > 50]
    print(f"  engine and search score agree who is better (|score| > 50): {100 * sum(agree) / max(1, len(agree)):.1f}%")
    if exact != n:
        worst = max(range(n), key=lambda i: abs(engine[i] - integers[i]))
        print(f"  MISMATCH e.g. {fen_of(records[worst])}: engine {engine[worst]}, integers {integers[worst]}")
        sys.exit(1)


if __name__ == "__main__":
    main()
