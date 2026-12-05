#!/usr/bin/env python3
"""Trains several net variants on the same data and lets them play each other.

  ../.venv/bin/python experiments.py            (from training_torch)

Stage 1: every variant gets the same amount of training. Each one then plays the
baseline (8 buckets by piece count) at a fixed number of nodes per move.
Stage 2: the best bucket scheme and the best target mix are trained much longer
and compared with the baseline, the net from the old data and the engine's five
old nets.

Everything is written to experiments/RESULTS.md as it comes in. A step that is
finished is not repeated: after a shutdown just start it again.
"""

import json
import math
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
INVESTIGATION = ROOT / "investigation"
OUT = HERE / "experiments"
DATA = HERE / "data" / "games"
PYTHON = str(ROOT / ".venv" / "bin" / "python")
ENGINE = INVESTIGATION / "build" / "dev" / "bk"

STAGE1_POSITIONS = 800e6     # about 9 passes over the data
# The nets are best after about one pass (~80 M) and overfit after that: the
# final run is short, so the learning rate falls while it still learns.
FINAL_POSITIONS = 150e6
GAMES, WORKERS, NODES = 1000, 7, 25000

# name: (bucket scheme, share of the search score in the target)
VARIANTS = [
    ("A_count8", "count8", 0.75),                      # the baseline
    ("C_material3", "signed:-2,1", 0.75),              # behind / equal / ahead
    ("D_imbalance3", "abs:1,3", 0.75),                 # balanced / small / large imbalance
    ("E_count4_material3", "count4+signed:-2,1", 0.75),
    ("B_single", "count1", 0.75),
    ("F_eval90", "count8", 0.9),
    ("G_eval55", "count8", 0.55),
    ("H_count4_imbalance3", "count4+abs:1,3", 0.75),
]
BASE = "A_count8"
SCHEME_CANDIDATES = ["A_count8", "B_single", "C_material3", "D_imbalance3", "E_count4_material3",
                     "H_count4_imbalance3"]
SHARE_CANDIDATES = ["A_count8", "F_eval90", "G_eval55"]

lock = threading.Lock()


def log(message):
    line = time.strftime("%d.%m. %H:%M:%S ") + message
    with lock:
        print(line, flush=True)


def read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def run_dir(name):
    return HERE / "runs" / f"exp_{name}"


def train(name, scheme, share, positions):
    run = run_dir(name)
    done = read_json(run / "done.json")
    if done:
        return done
    run.mkdir(parents=True, exist_ok=True)
    log(f"training {name}: buckets {scheme}, eval share {share}, {positions / 1e6:.0f} M positions")
    started = time.time()
    with open(run / "train.out", "w") as out:
        code = subprocess.run([PYTHON, "-u", "train_nnue.py", "--data", str(DATA), "--run", str(run),
                               "--buckets", scheme, "--eval-share", str(share), "--positions", str(positions)],
                              cwd=HERE, stdout=out, stderr=subprocess.STDOUT).returncode
    if code != 0:
        log(f"training {name} FAILED (exit {code}), see {run / 'train.out'}")
        return None
    parity = subprocess.run([PYTHON, "parity.py", "--run", str(run), "--data", str(DATA), "--engine", str(ENGINE)],
                            cwd=HERE, capture_output=True, text=True)
    if parity.returncode != 0 or "500/500" not in parity.stdout:
        log(f"parity check of {name} FAILED:\n{parity.stdout}\n{parity.stderr[-1500:]}")
        return None
    rows = [line.split(",") for line in (run / "log.csv").read_text().split()[1:]]
    best = min(rows, key=lambda r: float(r[3]))
    done = {"scheme": scheme, "share": share, "positions": positions, "val_loss": float(best[3]),
            "val_loss_score_only": float(best[4]), "agreement": float(best[5]),
            "minutes": round((time.time() - started) / 60, 1)}
    (run / "done.json").write_text(json.dumps(done))
    log(f"trained {name}: val {done['val_loss']:.5f} in {done['minutes']} min, engine = PyTorch")
    return done


def elo(score):
    score = min(max(score, 1e-3), 1 - 1e-3)
    return -400 * math.log10(1 / score - 1)


def match(label, a, b):
    """a against b (each 'dev:bk' for the five old nets or 'dev:bk@net.txt')."""
    result_file = OUT / f"match_{label}.json"
    done = read_json(result_file)
    if done:
        return done
    log(f"match {label}: {GAMES} games, {NODES} nodes per move")
    games_file = INVESTIGATION / "data" / f"exp_{label}.jsonl"
    with open(OUT / f"match_{label}.out", "w") as out:
        code = subprocess.run([sys.executable, "-B", "match.py", "--a", a, "--b", b, "--nodes", str(NODES),
                               "--openings", str(GAMES // 2), "--games", str(GAMES), "--workers", str(WORKERS),
                               "--threefold", "--out", f"data/exp_{label}.jsonl"],
                              cwd=INVESTIGATION, stdout=out, stderr=subprocess.STDOUT).returncode
    try:
        results = [json.loads(line)["result"] for line in games_file.read_text().splitlines() if line.strip()]
    except (OSError, ValueError, KeyError):
        results = []
    if code != 0 or len(results) < GAMES * 0.9:
        log(f"match {label} FAILED ({len(results)} games), see {OUT / f'match_{label}.out'}")
        return None
    points = [{"win": 1.0, "draw": 0.5, "loss": 0.0}[r] for r in results]
    mean = sum(points) / len(points)
    margin = 1.96 * math.sqrt(sum((p - mean) ** 2 for p in points) / len(points) / len(points))
    done = {"games": len(points), "wins": points.count(1.0), "draws": points.count(0.5), "losses": points.count(0.0),
            "elo": round(elo(mean), 1), "low": round(elo(mean - margin), 1), "high": round(elo(mean + margin), 1)}
    result_file.write_text(json.dumps(done))
    log(f"match {label}: {done['elo']:+.0f} Elo ({done['low']:+.0f} .. {done['high']:+.0f}), "
        f"W{done['wins']} D{done['draws']} L{done['losses']}")
    return done


def net(name):
    return f"dev:bk@training_torch/runs/exp_{name}/net.txt"


def write_results(note=""):
    lines = ["# Trainingsversuche", "", f"Stand: {time.strftime('%d.%m.%Y %H:%M')}. Daten: ToMateTo6_games "
             "(90,3 Mio. Trainingsstellungen). Matches: 1000 Partien, 25.000 Knoten je Zug.", ""]
    lines += ["| Netz | Buckets | Anteil Suchwert | Prüffehler | nur Suchwert | gleiche Seite besser | Min. |",
              "|---|---|---|---|---|---|---|"]
    names = [v[0] for v in VARIANTS] + ["Z_final"]
    for name in names:
        d = read_json(run_dir(name) / "done.json")
        if d:
            lines.append(f"| {name} | {d['scheme']} | {d['share']} | {d['val_loss']:.5f} | "
                         f"{d['val_loss_score_only']:.5f} | {100 * d['agreement']:.1f} % | {d['minutes']} |")
    lines += ["", "Der Prüffehler ist nur bei gleichem Anteil Suchwert vergleichbar.", "",
              "| Match | Elo (95 %) | S / R / N |", "|---|---|---|"]
    for path in sorted(OUT.glob("match_*.json"), key=lambda p: p.stat().st_mtime):
        d = read_json(path)
        if d:
            lines.append(f"| {path.stem[6:]} | {d['elo']:+.0f} ({d['low']:+.0f} .. {d['high']:+.0f}) | "
                         f"{d['wins']} / {d['draws']} / {d['losses']} |")
    if note:
        lines += ["", note]
    with lock:
        (OUT / "RESULTS.md").write_text("\n".join(lines) + "\n")


def main():
    OUT.mkdir(exist_ok=True)
    if not (DATA / "val.bin").exists() or not ENGINE.exists():
        sys.exit("data/games or the engine build/dev/bk is missing")
    jobs: queue.Queue = queue.Queue()

    def match_worker():
        while True:
            job = jobs.get()
            if job is None:
                return
            try:
                match(*job)
                write_results()
            except Exception as error:  # a broken match must not stop the rest
                log(f"match {job[0]} raised {error!r}")

    matches = threading.Thread(target=match_worker)
    matches.start()
    trained = set()
    try:
        for name, scheme, share in VARIANTS:
            if not train(name, scheme, share, STAGE1_POSITIONS):
                continue
            trained.add(name)
            write_results()
            if name == BASE:
                jobs.put((f"{BASE}_vs_old5", net(BASE), "dev:bk"))
                jobs.put((f"{BASE}_vs_olddata", net(BASE), "dev:bk@training_torch/runs/walk100_b8/net.txt"))
            else:
                jobs.put((f"{name}_vs_{BASE}", net(name), net(BASE)))
    finally:
        jobs.put(None)
        matches.join()

    if BASE not in trained:
        sys.exit("the baseline did not train - stopping")

    def strength(name):
        if name == BASE:
            return 0.0
        d = read_json(OUT / f"match_{name}_vs_{BASE}.json")
        return d["elo"] if d else -1e9

    best_scheme_run = max((n for n in SCHEME_CANDIDATES if n in trained), key=strength)
    best_share_run = max((n for n in SHARE_CANDIDATES if n in trained), key=strength)
    by_name = {v[0]: v for v in VARIANTS}
    scheme, share = by_name[best_scheme_run][1], by_name[best_share_run][2]
    note = (f"Stufe 2: bestes Schema **{scheme}** ({best_scheme_run}), bester Anteil Suchwert **{share}** "
            f"({best_share_run}), Training mit {FINAL_POSITIONS / 1e9:.1f} Mrd. Stellungen.")
    log(note)
    write_results(note)
    if train("Z_final", scheme, share, FINAL_POSITIONS):
        write_results(note)
        for label, opponent in ((f"Z_final_vs_{BASE}", net(BASE)), ("Z_final_vs_old5", "dev:bk"),
                                ("Z_final_vs_olddata", "dev:bk@training_torch/runs/walk100_b8/net.txt")):
            match(label, net("Z_final"), opponent)
            write_results(note)
    write_results(note + "\n\n**Fertig.**")
    log("all experiments finished")


if __name__ == "__main__":
    main()
