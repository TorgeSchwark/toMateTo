#!/usr/bin/env python3
"""Baut das Engine-Turnier der Startseite - auf einem starken Rechner, nie auf dem Pi.

    python3 tournament_build.py [--game "10x10 Chess"] [--play-seconds 8] [--analysis-seconds 60]
                                [--workers 15] [--out runtime/tournament]

1. Vier benannte Engines spielen zehn Partien gegeneinander (alle Partien
   gleichzeitig, jede Engine mit einem Kern). Jede Partie beginnt mit vier
   zufaelligen Zuegen, damit sie sich unterscheiden.
2. Jede Stellung jeder Partie wird analysiert: die drei besten Zuege mit je zwei
   Folgezuegen (dieselbe Analyse wie auf der Analyse-Seite).
3. Alles wird als Dateien geschrieben (siehe tournament.py), die die Website
   nur noch ausliefert: index.json und game-N.json.

Der Stand liegt in <out>-work/ . Wird das Programm unterbrochen (Neustart,
Strg-C), macht der naechste Aufruf dort weiter. Mit --compose-only werden nur
die Ausgabedateien aus dem Stand neu geschrieben.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import variants  # noqa: E402
from analysis import variant_score  # noqa: E402
from matches import Matches  # noqa: E402
from movegen import Movegen  # noqa: E402
from variant_engine import VariantEngine  # noqa: E402
from variant_engine_games import advance  # noqa: E402

VARIETY = 30            # Centibauern: so viel schlechter darf ein gewaehlter Zug sein (wie bei den Duellen)
OPENING_PLIES = 4
MAX_PLIES = 260

ENGINES = [
    {"id": "roma", "name": "ToMateTo1.0", "level": "stark", "rules_only": False,
     "blurb": "Trainiertes Netz, volle Stärke"},
    {"id": "cherry", "name": "ToMateToJuice", "level": "stark", "rules_only": True,
     "blurb": "Nur die Spielregeln, volle Stärke"},
    {"id": "beefsteak", "name": "GrapeKnightChess", "level": "mittel", "rules_only": False,
     "blurb": "Rechnet nur drei Halbzüge weit"},
    {"id": "sprout", "name": "BigKoiChess", "level": "anfaenger", "rules_only": False,
     "blurb": "Noch grün hinter den Ohren"},
]
# (Weiß, Schwarz) als Nummern in ENGINES: jeder gegen jeden, die Starken mit beiden Farben
PAIRINGS = [(0, 1), (1, 0), (0, 2), (2, 0), (1, 2), (2, 1), (0, 3), (3, 0), (1, 3), (2, 3)]
DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


def log(message: str) -> None:
    print(time.strftime("%H:%M:%S ") + message, flush=True)


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".new")
    temporary.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(temporary, path)


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- Stellungen kompakt

def pack_cells(cells: list) -> str:
    """Zwei Zeichen je Feld: Figurentyp (Basis 36) und Farbe; "--" = leer."""
    return "".join("--" if cell is None else DIGITS[cell[0]] + str(cell[1]) for cell in cells)


def pack_state(state: dict) -> dict:
    out = {"c": pack_cells(state["cells"]), "t": state["turn"], "s": state["status"]}
    if state["status"] == "ongoing":
        out["l"] = [m[:4] for m in state["legal"]]   # damit man Figuren antippen und ihre Zuege sehen kann
    if state.get("royals_in_check"):
        out["k"] = state["royals_in_check"]
    if state.get("zones"):
        out["z"] = state["zones"]
    if state.get("wards"):
        out["w"] = state["wards"]
    return out


def cell_changes(before: str, after: str) -> list:
    """Die Felder, die sich unterscheiden: [[Feld, "t0" oder null], ...]."""
    changes = []
    for square in range(len(after) // 2):
        a, b = before[2 * square:2 * square + 2], after[2 * square:2 * square + 2]
        if a != b:
            changes.append([square, None if b == "--" else b])
    return changes


# ---------------------------------------------------------------- Partien

class Builder:
    def __init__(self, args):
        self.args = args
        self.runtime = config.runtime_dir()
        self.out = Path(args.out).resolve()
        self.work = self.out.with_name(self.out.name + "-work")
        self.movegen = Movegen(config.movegen_binary(self.runtime))
        self.engine = VariantEngine(self.runtime)
        self.lock = threading.Lock()
        self.definition = self._load_definition(args.game)
        self.protocol = variants.to_protocol(self.definition)
        _, self.net_info = self.engine.net_for(self.protocol)
        log(f"Spiel {self.definition['name']} ({self.definition['width']}x{self.definition['height']}), "
            f"Computer: {self.net_info['label']}")

    def _load_definition(self, name: str) -> dict:
        db = sqlite3.connect(f"file:{self.runtime / 'data' / 'tomateto.db'}?mode=ro", uri=True)
        rows = db.execute("SELECT definition FROM variants WHERE name = ? AND builtin = 0", (name,)).fetchall()
        db.close()
        if len(rows) != 1:
            sys.exit(f"Das Spiel „{name}“ gibt es {len(rows)}-mal - gebraucht wird genau eines.")
        return variants.normalize(json.loads(rows[0][0]), one_king=True)

    # ---- spielen

    def game_file(self, number: int) -> Path:
        return self.work / f"game-{number}.json"

    def opening(self, number: int) -> list:
        """Vier zufaellige erlaubte Zuege - fuer jede Partie andere."""
        rng = random.Random(self.args.seed + number)
        for _ in range(50):
            history, state = [], self.movegen.variant_state(self.protocol, [])
            for _ in range(self.args.opening_plies):
                moves = [m[:4] for m in state["legal"]]
                if not moves:
                    break
                history.append(rng.choice(moves))
                state = self.movegen.variant_state(self.protocol, history)
            if state["status"] == "ongoing" and len(history) == self.args.opening_plies:
                return history
        raise RuntimeError("keine brauchbare Eroeffnung gefunden")

    def play(self, number: int) -> None:
        white, black = (ENGINES[i] for i in PAIRINGS[number - 1])
        saved = read_json(self.game_file(number)) or {}
        if saved.get("done"):
            return
        entries = saved.get("entries")
        if entries is None:
            entries = []
            for move in self.opening(number):
                entry, _, outcome = advance(self.movegen, self.definition, entries, move)
                entries.append({**entry, "book": True})
        outcome = saved.get("outcome")
        started = time.time()
        while not outcome and len(entries) < min(MAX_PLIES, self.args.max_plies):
            side = white if len(entries) % 2 == 0 else black
            answer = self.engine.duel_move(self.protocol, [e["move"] for e in entries],
                                           int(self.args.play_seconds * 1000), side["level"], side["rules_only"],
                                           VARIETY)
            entry, _, outcome = advance(self.movegen, self.definition, entries, answer["move"])
            entry["depth"] = answer["depth"]
            entries.append(entry)
            write_json(self.game_file(number), {"entries": entries, "outcome": outcome, "done": False})
            if len(entries) % 20 == 0:
                log(f"Partie {number} ({white['name']} - {black['name']}): {len(entries)} Halbzüge")
        if not outcome:
            outcome = ("", "move_limit")
        write_json(self.game_file(number), {"entries": entries, "outcome": outcome, "done": True})
        winner = {"w": white["name"], "b": black["name"]}.get(outcome[0], "Remis")
        log(f"Partie {number} fertig: {white['name']} - {black['name']}, {len(entries)} Halbzüge, "
            f"{winner} ({outcome[1]}), {time.time() - started:.0f} s")

    # ---- analysieren

    def analysis_file(self, number: int, ply: int) -> Path:
        return self.work / "analysis" / f"{number}-{ply}.json"

    def analyse(self, number: int, ply: int, entries: list) -> None:
        path = self.analysis_file(number, ply)
        if path.exists():
            return
        history = [e["move"] for e in entries[:ply]]
        state = self.movegen.variant_state(self.protocol, history)
        if state["status"] != "ongoing" or not state["legal"]:
            write_json(path, {"over": state["status"]})
            return
        answer = self.engine.analyse(self.protocol, history, int(self.args.analysis_seconds * 1000), 3)
        base = pack_cells(state["cells"])
        lines = []
        for line in answer["lines"]:
            steps, played, before, previous = [], list(history), state, base
            for move in line["moves"]:
                if not any(legal[:4] == move for legal in before["legal"]):
                    break
                text = Matches._describe(self.definition, before, move)
                played.append(move)
                before = self.movegen.variant_state(self.protocol, played)
                packed = pack_cells(before["cells"])
                steps.append({"text": text, "move": move, "d": cell_changes(previous, packed)})
                previous = packed
            if steps:
                lines.append({"score": variant_score(line["score"], state["turn"]), "depth": line["depth"],
                              "steps": steps})
        write_json(path, {"lines": lines, "engine": answer["engine"]["label"]})

    # ---- zusammenbauen

    def compose(self) -> None:
        games, index_games = [], []
        for number in range(1, len(PAIRINGS) + 1):
            saved = read_json(self.game_file(number))
            if not saved or not saved.get("done"):
                sys.exit(f"Partie {number} ist noch nicht fertig.")
            entries, (winner, reason) = saved["entries"], saved["outcome"]
            white, black = (ENGINES[i] for i in PAIRINGS[number - 1])
            states, analysis = [], []
            for ply in range(len(entries) + 1):
                state = self.movegen.variant_state(self.protocol, [e["move"] for e in entries[:ply]])
                states.append(pack_state(state))
                found = read_json(self.analysis_file(number, ply))
                if found is None:
                    sys.exit(f"Analyse {number}/{ply} fehlt.")
                if "lines" in found:
                    played = entries[ply]["move"] if ply < len(entries) else None
                    rank = next((i + 1 for i, line in enumerate(found["lines"])
                                 if played and line["steps"][0]["move"] == played), None)
                    found["played"] = {"rank": rank}
                analysis.append(found)
            moves = [{"text": e["text"], "move": e["move"], **({"book": True} if e.get("book") else {})}
                     for e in entries]
            data = {"number": number, "white": white["id"], "black": black["id"], "winner": winner,
                    "reason": reason, "moves": moves, "states": states, "analysis": analysis}
            write_json(self.out / f"game-{number}.json", data)
            index_games.append({"number": number, "white": white["id"], "black": black["id"], "plies": len(entries),
                                "winner": winner, "reason": reason})
            games.append(number)
        index = {"title": self.definition["name"], "definition": self.definition,
                 "engines": [{k: v for k, v in e.items() if k in ("id", "name", "blurb")} for e in ENGINES],
                 "games": index_games, "plies": sum(g["plies"] for g in index_games),
                 "analysis_seconds": self.args.analysis_seconds, "built": time.strftime("%Y-%m-%d")}
        write_json(self.out / "index.json", index)
        size = sum(f.stat().st_size for f in self.out.glob("*.json"))
        log(f"Turnier geschrieben: {len(games)} Partien, {index['plies']} Halbzüge, {size / 1e6:.1f} MB nach {self.out}")

    # ---- alles

    def run(self) -> None:
        if not self.args.compose_only:
            log(f"Spielen: {len(PAIRINGS)} Partien, je Zug {self.args.play_seconds:g} s")
            with ThreadPoolExecutor(max_workers=min(len(PAIRINGS), self.args.workers)) as pool:
                for future in [pool.submit(self.play, n) for n in range(1, len(PAIRINGS) + 1)]:
                    future.result()
            tasks = []
            for number in range(1, len(PAIRINGS) + 1):
                entries = read_json(self.game_file(number))["entries"]
                tasks.extend((number, ply, entries) for ply in range(len(entries) + 1))
            # querbeet, damit alle Partien gleichmaessig fertig werden
            tasks.sort(key=lambda t: (t[1], t[0]))
            log(f"Analysieren: {len(tasks)} Stellungen, je {self.args.analysis_seconds:g} s, {self.args.workers} Rechenplätze")
            done = 0
            started = time.time()
            with ThreadPoolExecutor(max_workers=self.args.workers) as pool:
                for future in [pool.submit(self.analyse, *task) for task in tasks]:
                    future.result()
                    done += 1
                    if done % 50 == 0:
                        rest = (time.time() - started) / done * (len(tasks) - done)
                        log(f"  {done}/{len(tasks)} analysiert, noch etwa {rest / 60:.0f} Minuten")
        self.compose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Baut das Engine-Turnier der Startseite")
    parser.add_argument("--game", default="10x10 Chess")
    parser.add_argument("--play-seconds", type=float, default=8.0)
    parser.add_argument("--analysis-seconds", type=float, default=60.0)
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    parser.add_argument("--out", default=str(config.runtime_dir() / "tournament"))
    parser.add_argument("--opening-plies", type=int, default=OPENING_PLIES)
    parser.add_argument("--max-plies", type=int, default=MAX_PLIES, help="nur zum Ausprobieren: kuerzere Partien")
    parser.add_argument("--seed", type=int, default=1000, help="andere Zahl = andere Eroeffnungen")
    parser.add_argument("--compose-only", action="store_true")
    Builder(parser.parse_args()).run()


if __name__ == "__main__":
    main()
