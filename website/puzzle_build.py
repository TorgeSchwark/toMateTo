#!/usr/bin/env python3
"""Baut Raetsel (Matt in 1 bis 3, Materialgewinn) fuer ein Spiel - auf einem starken Rechner, nie auf dem Pi.

    python3 puzzle_build.py --game "10x10 Chess" [--count 40] [--out puzzles]
    python3 puzzle_build.py --standard [--count 60] [--kind mate|material|both]

Material-Raetsel (--kind material): das C++-Programm nnue-chess/generalized/build/puzzles
(Quelle src/puzzles.cpp, dort genau erklaert) sucht Stellungen, in denen genau EIN Zug echtes
Material gewinnt - wirklich geschlagen, tiefer nachgeprueft, Motive wie Gabel und Spiess erkannt.
Jeder Fund wird hier noch mit dem Zuggenerator der Website nachgespielt.

Matt-Raetsel: Aus Partien der Engine (mit Zufall) werden Stellungen genommen. Hat die
Seite am Zug ein erzwungenes Matt in hoechstens 3 Zuegen, und ist der erste Zug der
einzige, der es schafft (der zweitbeste Zug fuehrt zu keinem Matt), ist es ein Raetsel.
Die Loesung wird Zug fuer Zug aus der Analyse gebaut: Matt-Zug, beste Verteidigung,
Matt-Zug ... Fuer jeden Zug des Loesers, der noch kein Matt ist, gilt wieder: genau
ein Zug. Raetsel mit mehr Zugwahl (viele erlaubte Zuege) und mehr Zuegen bis zum Matt
sind schwerer; die Start-Elo ergibt sich daraus und passt sich spaeter an.

Das Ergebnis ist eine Datei puzzles/<Spiel>.json, die die Website beim Start einliest.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sqlite3
import shlex
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import variants  # noqa: E402
from movegen import Movegen, MovegenError  # noqa: E402
from variant_engine import VariantEngine  # noqa: E402
from variant_engine_games import advance  # noqa: E402

KMATE = 100000
MAX_MATE_IN = 3
MIN_LEGAL = 4
MAX_ALTERNATIVES = 3      # so viele erste Zuege duerfen gleich schnell mattsetzen - alle zaehlen als richtig


def log(message: str) -> None:
    print(time.strftime("%H:%M:%S ") + message, flush=True)


class Builder:
    save = None  # Rueckruf zum Zwischenspeichern
    progress = None  # Rueckruf nach jedem neuen Raetsel: progress(anzahl, liste)
    stop = None      # threading.Event: Abbruch von aussen
    def __init__(self, definition: dict, args):
        self.definition = definition
        self.args = args
        self.runtime = config.runtime_dir()
        self.movegen = Movegen(config.movegen_binary(self.runtime))
        self.engine = VariantEngine(self.runtime)
        self.protocol = variants.to_protocol(definition)
        self.rng = random.Random(args.seed)
        self.found: dict = {}

    def state(self, history: list) -> dict:
        state = self.movegen.variant_state(self.protocol, history)
        state.pop("ok", None)
        return state

    def stopped(self) -> bool:
        return bool(self.stop and self.stop.is_set())

    def mate_plies(self, score: int) -> int:
        """Halbzuege bis zum Matt fuer die Seite am Zug, sonst 0."""
        return KMATE - score if score > KMATE - 1000 else 0

    def solve(self, history: list) -> list | None:
        """Loesung (Zuege abwechselnd Loeser/Verteidiger) oder None."""
        answer = self.engine.analyse(self.protocol, history, self.args.seconds * 1000, MAX_ALTERNATIVES + 1)
        lines = answer["lines"]
        if not lines:
            return None
        plies = self.mate_plies(lines[0]["score"])
        if not plies or plies % 2 == 0 or plies > 2 * MAX_MATE_IN - 1:
            return None
        # alle ersten Zuege, die ebenso schnell mattsetzen: bis zu MAX_ALTERNATIVES sind erlaubt, mehr nicht
        winning = [line for line in lines if self.mate_plies(line["score"]) == plies]
        if len(winning) > MAX_ALTERNATIVES or any(self.mate_plies(l["score"]) for l in lines[len(winning):]):
            return None
        found = []
        for line in winning:
            solution = self.chain(history, line["moves"][0])
            if solution is None:
                return None               # eine Moeglichkeit lässt sich nicht sauber zu Ende fuehren: kein Raetsel
            found.append(solution)
        return found

    def chain(self, history: list, first: list) -> list | None:
        solution = [first]
        current = history + [first]
        while True:
            state = self.state(current)
            if state["status"] == "checkmate":
                return solution
            if state["status"] != "ongoing" or len(solution) >= 2 * MAX_MATE_IN:
                return None
            # beste Verteidigung
            defence = self.engine.analyse(self.protocol, current, self.args.seconds * 1000, 1)["lines"]
            if not defence:
                return None
            reply = defence[0]["moves"][0]
            current = current + [reply]
            solution.append(reply)
            state = self.state(current)
            if state["status"] != "ongoing":
                return None
            answer = self.engine.analyse(self.protocol, current, self.args.seconds * 1000, 2)["lines"]
            if not answer or not self.mate_plies(answer[0]["score"]) or self.mate_plies(answer[0]["score"]) % 2 == 0:
                return None
            remaining = self.mate_plies(answer[0]["score"])
            if remaining > 1 and len(answer) > 1 and answer[1]["score"] > KMATE - 1000:
                return None
            move = answer[0]["moves"][0]
            solution.append(move)
            current = current + [move]

    # ------------------------------------------------------------ Material-Raetsel

    def tactics_binary(self) -> Path:
        """Das Programm, das Material-Raetsel findet (nnue-chess/generalized/src/puzzles.cpp)."""
        if self.args.tool:
            return Path(self.args.tool)
        for path in (self.runtime / "bin" / ("vpuzzles" + config.EXE),
                     Path(__file__).resolve().parent.parent / "nnue-chess" / "generalized" / "build" / ("puzzles" + config.EXE)):
            if path.exists():
                return path
        raise SystemExit("Das Programm fuer Material-Raetsel fehlt: nnue-chess/generalized bauen "
                         "(cmake --build build --target puzzles).")

    def playable(self, start: list, line: list, mate: bool = False) -> bool:
        """Gegenprobe mit dem Zuggenerator der Website: jeder Zug erlaubt; danach laeuft die Partie noch
        (Material-Raetsel enden nie mit Matt) - bei einem Matt-Raetsel steht der Gegner matt."""
        try:
            state = self.state(start + line)
        except MovegenError:
            return False
        return state["status"] == ("checkmate" if mate else "ongoing")

    def known_starts(self) -> list:
        """Stellungen aller schon gebauten Raetsel dieses Spiels, Material und Matt (alle Dateien im Ordner):
        das Suchprogramm sucht sie nicht noch einmal - auch nicht ueber eine andere Zugfolge."""
        slug = "".join(c if c.isalnum() else "_" for c in self.definition["name"])
        starts = []
        for path in Path(self.args.out).glob(f"{slug}*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if data.get("game", {}).get("name") != self.definition["name"]:
                continue
            starts += [p["start"] for p in data.get("puzzles", [])]
        return starts

    def run_tactics(self, puzzles: list, count: int, deadline: float) -> None:
        """Material-Raetsel: das C++-Programm spielt Partien schwacher Stufen und prueft jede Stellung
        mit einer Suche, die nur Material zaehlt (Erklaerung in puzzles.cpp). Jede Zeile ist ein Fund."""
        minutes = max(0.2, (deadline - time.time()) / 60)
        command = [str(self.tactics_binary()), "--seed", str(self.args.seed), "--minutes", f"{minutes:.2f}",
                   "--count", str(max(1, count))]
        if self.args.gain:
            command += ["--gain", str(self.args.gain)]
        if self.args.depth:
            command += ["--depth", str(self.args.depth)]
        if self.args.verify is not None:
            command += ["--verify", str(self.args.verify)]
        if self.args.early:
            command += ["--early", str(self.args.early)]
        if self.args.tool_share:
            command += ["--share", str(self.args.tool_share)]
        if self.args.mates:
            command += ["--mates"]
        command += shlex.split(self.args.tool_args)
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        process.stdin.write(self.protocol + "\n")
        for start in self.known_starts():
            process.stdin.write("history %d %s\n" % (len(start), " ".join(" ".join(str(n) for n in m[:4]) for m in start)))
        process.stdin.close()
        found = 0
        try:
            for text in process.stdout:
                if self.stopped():
                    break
                try:
                    item = json.loads(text)
                except ValueError:
                    continue
                if "start" not in item or found >= count:
                    continue
                start, solution = item["start"], item["solution"]
                mate = item.get("kind") == "mate"
                alternatives = [line for line in item.get("alternatives", []) if self.playable(start, line, mate)][:2]
                if not self.playable(start, solution, mate) or json.dumps(start) in self.found:
                    continue
                self.found[json.dumps(start)] = True
                state = self.state(start)
                if mate:   # Beifang: erzwungenes Matt, von der erschoepfenden Suche bestaetigt
                    puzzles.append({"start": start, "solution": solution, "mate_in": item["solver_moves"],
                                    "legal": item["legal"], "pieces": item["pieces"], "turn": state["turn"],
                                    "kind": "mate", "gain": 0, "themes": item.get("themes", []),
                                    "alternatives": alternatives})
                    found += 1
                    log(f"{self.definition['name']}: Rätsel {len(puzzles)} (Matt in {item['solver_moves']}, "
                        f"{item['legal']} Züge möglich)")
                else:
                    puzzles.append({"start": start, "solution": solution, "mate_in": item["solver_moves"],
                                    "legal": item["legal"], "pieces": item["pieces"], "turn": state["turn"],
                                    "kind": "material", "gain": item["gain"], "themes": item["themes"],
                                    "rating": item["rating"], "alternatives": alternatives})
                    found += 1
                    log(f"{self.definition['name']}: Rätsel {len(puzzles)} (Material, Züge: {item['solver_moves']}, "
                        f"Gewinn {item['gain']}, Motive: {', '.join(item['themes']) or '-'})")
                if self.progress:
                    self.progress(len(puzzles), puzzles)
                if self.save:
                    self.save(puzzles)   # nach jedem Fund: bei einer Unterbrechung geht nichts verloren
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait()

    def candidates(self, game: int):
        """Stellungen aus einer Partie mit Zufall."""
        history: list = []
        entries: list = []
        for _ in range(self.args.opening):
            state = self.state(history)
            moves = [m[:4] for m in state["legal"]]
            if not moves:
                break
            move = self.rng.choice(moves)
            entry, _, _ = advance(self.movegen, self.definition, entries, move)
            entries.append(entry)
            history.append(move)
        for _ in range(self.args.max_plies):
            if self.stopped():
                return
            state = self.state(history)
            if state["status"] != "ongoing":
                return
            if len(history) >= 6 and len(state["legal"]) >= MIN_LEGAL:
                yield list(history), state
            answer = self.engine.duel_move(self.protocol, history, 40, "mittel" if self.rng.random() < .5 else "anfaenger",
                                           True, 60)
            entry, _, outcome = advance(self.movegen, self.definition, entries, answer["move"])
            entries.append(entry)
            history.append(answer["move"])
            if outcome:
                return

    def run(self) -> list:
        puzzles: list = []
        deadline = time.time() + self.args.minutes * 60
        if self.args.kind == "material":
            self.run_tactics(puzzles, self.args.count, deadline)
            return puzzles
        if self.args.kind == "both":
            # erst Matt-Raetsel (halbe Zeit, halbe Anzahl), dann Material-Raetsel mit dem Rest
            self.run_mates(puzzles, (self.args.count + 1) // 2, time.time() + (deadline - time.time()) / 2)
            if not self.stopped():
                self.run_tactics(puzzles, self.args.count - len(puzzles), deadline)
            return puzzles
        self.run_mates(puzzles, self.args.count, deadline)
        return puzzles

    def run_mates(self, puzzles: list, count: int, deadline: float) -> None:
        """Matt-Raetsel aus Partien der Engine (mit Zufall)."""
        seen = set()
        game = 0
        goal = len(puzzles) + count
        while len(puzzles) < goal and time.time() < deadline and not self.stopped():
            game += 1
            for history, state in self.candidates(game):
                if len(puzzles) >= goal or time.time() > deadline or self.stopped():
                    break
                if self.rng.random() > self.args.share:
                    continue
                key = json.dumps(history)
                if key in seen:
                    continue
                seen.add(key)
                solved = self.solve(history)
                if not solved:
                    continue
                solution, extra = solved[0], solved[1:]
                self.found[key] = True
                pieces = sum(cell is not None for cell in state["cells"])
                puzzles.append({"start": history, "solution": solution, "mate_in": (len(solution) + 1) // 2,
                                "legal": len(state["legal"]), "pieces": pieces, "turn": state["turn"],
                                "kind": "mate", "gain": 0, "alternatives": extra})
                log(f"{self.definition['name']}: Rätsel {len(puzzles)} (Matt in {puzzles[-1]['mate_in']}, "
                    f"{puzzles[-1]['legal']} Züge möglich)")
                if self.progress:
                    self.progress(len(puzzles), puzzles)
                if self.save and len(puzzles) % 20 == 0:
                    self.save(puzzles)   # ueber Nacht: nichts geht verloren, wenn der Lauf unterbrochen wird


def load_definition(name: str) -> dict:
    runtime = config.runtime_dir()
    db = sqlite3.connect(f"file:{runtime / 'data' / 'tomateto.db'}?mode=ro", uri=True)
    rows = db.execute("SELECT definition FROM variants WHERE name = ? AND builtin = 0", (name,)).fetchall()
    db.close()
    if len(rows) != 1:
        sys.exit(f"Das Spiel „{name}“ gibt es {len(rows)}-mal - gebraucht wird genau eines.")
    return variants.normalize(json.loads(rows[0][0]), one_king=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--game", help="Name eines Spiels der Datenbank")
    parser.add_argument("--standard", action="store_true", help="Standardschach")
    parser.add_argument("--count", type=int, default=40)
    parser.add_argument("--seconds", type=float, default=0.2, help="Rechenzeit je Analyse")
    parser.add_argument("--minutes", type=float, default=30, help="hoechstens so lange")
    parser.add_argument("--share", type=float, default=0.35, help="Anteil der Stellungen, die untersucht werden")
    parser.add_argument("--kind", choices=("mate", "material", "both"), default="mate",
                        help="Matt-Raetsel, Material-Raetsel (Taktik ohne Matt) oder beides")
    parser.add_argument("--gain", type=int, default=0,
                        help="Material-Raetsel: so viel Material (Centibauern) wird mindestens gewonnen; "
                             "0 = etwa eine leichte Figur des Spiels")
    parser.add_argument("--depth", type=int, default=0, help="Material-Raetsel: Suchtiefe in Halbzuegen (0 = 5)")
    parser.add_argument("--verify", type=int, default=None, help="Material-Raetsel: so viel tiefer nachpruefen (Standard 2)")
    parser.add_argument("--early", type=float, default=0,
                        help="Material-Raetsel: Vorfilter - nach einer billigen Suche (Tiefe 3) muss schon dieser Anteil "
                             "des Gewinns sichtbar sein (0 = aus; spart bei grossen Brettern die Haelfte der Zeit)")
    parser.add_argument("--mates", action="store_true",
                        help="Material-Raetsel-Lauf: erzwungene Matts (in 2-3 Zuegen) als Beifang mitnehmen, von der "
                             "erschoepfenden Suche bestaetigt")
    parser.add_argument("--tool-share", type=float, default=0,
                        help="Material-Raetsel: Anteil der Stellungen jeder Partie, die untersucht werden (0 = Standard des Programms, 0.5)")
    parser.add_argument("--tool-args", default="",
                        help="Material-Raetsel: weitere Optionen fuer das Suchprogramm, z.B. \"--plain-unique 4 --seconds 15\" "
                             "(als --tool-args=... schreiben)")
    parser.add_argument("--opening", type=int, default=4)
    parser.add_argument("--max-plies", type=int, default=140)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--tool", default="", help="Material-Raetsel: Pfad des Suchprogramms (Standard: vpuzzles / build/puzzles)")
    parser.add_argument("--shard", default="", help="Name fuer eine eigene Datei - so koennen mehrere Laeufe parallel arbeiten")
    parser.add_argument("--out", default=str(Path(__file__).resolve().parent / "puzzles"))
    args = parser.parse_args()
    if bool(args.game) == bool(args.standard):
        sys.exit("Entweder --game NAME oder --standard.")
    definition = variants.standard_chess() if args.standard else load_definition(args.game)
    definition = variants.normalize(definition, one_king=True) if args.standard else definition
    builder = Builder(definition, args)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    slug = "".join(c if c.isalnum() else "_" for c in definition["name"])
    path = out / (f"{slug}-{args.shard}.json" if args.shard else f"{slug}.json")
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"puzzles": []}
    have = {json.dumps(p["start"]) for p in old["puzzles"]}
    if old["puzzles"]:
        # Wiederaufnahme: andere Partien spielen als beim letzten Lauf, sonst kommen dieselben Stellungen noch einmal
        args.seed += int(time.time()) % 1000003

    def save(puzzles: list) -> list:
        merged = old["puzzles"] + [p for p in puzzles if json.dumps(p["start"]) not in have]
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"game": definition, "puzzles": merged}, ensure_ascii=False, separators=(",", ":")),
                             encoding="utf-8")
        temporary.replace(path)
        return merged

    builder.save = save
    puzzles = builder.run()
    merged = save(puzzles)
    log(f"{len(puzzles)} neue Rätsel, {len(merged)} insgesamt in {path}")


if __name__ == "__main__":
    main()
