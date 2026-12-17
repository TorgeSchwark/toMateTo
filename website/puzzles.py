"""Raetsel: Matt in 1 bis 3 mit genau einer Loesung - fuer jedes Spiel, das jemand gebaut hat.

Erzeugt werden sie auf einem starken Rechner (puzzle_build.py); die Website liest
die Dateien aus puzzles/ beim Start ein. Gerechnet wird hier nichts ausser den
Regeln: Die Loesung steht fest (Zug des Loesers, Verteidigung, Zug ...), jeder Zug
des Loesers wird mit ihr verglichen - nur beim letzten Zug zaehlt jedes Matt.

Wertung: Spieler und Raetsel haben eine Elo wie beim Spielen. Wer loest, gewinnt;
loesen viele ein Raetsel, sinkt seine Zahl, scheitern viele, steigt sie. Mit Tipp
geloest heisst: kein Gewinn fuer den Spieler und keine Aenderung am Raetsel.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import time
from pathlib import Path

import variants
from db import Database
from errors import ApiError
from movegen import Movegen
from rules import expected_score

PLAYER_START = 1000
K_PLAYER = 32
K_PLAYER_NEW = 48        # die ersten 20 Raetsel
K_PUZZLE = 12
K_PUZZLE_NEW = 24        # die ersten 30 Versuche eines Raetsels
HINT_NAMES = ("piece", "square")
MAX_HINTS = 2


# Schwierigkeit nach der Raetsel-Elo (Start: Matt in 1 ~ 500-900, in 2 ~ 850-1250, in 3 ~ 1200-1600)
LEVELS = {"easy": (0, 850), "medium": (850, 1150), "hard": (1150, 1400), "expert": (1400, 10_000)}
LEVEL_NAMES = {"easy": "Leicht", "medium": "Mittel", "hard": "Schwer", "expert": "Experte"}
# Rätsel, Turniere und Co. gibt es nur für Original-Spiele (Standardschach und was der Betreiber freigibt)
ORIGINAL = "EXISTS (SELECT 1 FROM variants v WHERE v.name = {col} AND (v.builtin = 1 OR v.original = 1))"


def level_of(rating: float) -> str:
    return next(key for key, (low, high) in LEVELS.items() if low <= rating < high)


MAX_TRIED = 40   # so viele eigene Zuege darf man beim Ausprobieren aneinanderhaengen


def wanted_kind(latest: list, draw=random.random) -> str:
    """Halb Matt, halb Materialgewinn: ausgelost, aber nie dreimal dieselbe Art hintereinander.
    `latest`: die Arten der zuletzt gestellten Raetsel, das neueste zuerst."""
    if latest[:2] == ["mate", "mate"]:
        return "material"
    if latest[:2] == ["material", "material"]:
        return "mate"
    return "material" if draw() < 0.5 else "mate"


def start_rating(mate_in: int, legal: int) -> int:
    # mehr Zugmoeglichkeiten = schwerer zu finden (logarithmisch, damit grosse Bretter nicht alle gleich enden)
    options = max(0.0, min(400.0, 100 * math.log2(max(legal, 1) / 8)))
    return round(500 + 350 * (mate_in - 1) + options)


class Puzzles:
    def __init__(self, database: Database, movegen: Movegen, folder: Path | None = None):
        self.db = database
        self.movegen = movegen
        self._rng = random.SystemRandom()
        if folder is not None:
            self.import_folder(folder)

    # ------------------------------------------------------------ Einlesen

    def import_folder(self, folder: Path) -> int:
        added = 0
        present: dict = {}   # Spiel -> Kennungen aller Raetsel in seinen Dateien
        for path in sorted(Path(folder).glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                definition = data["game"]
                protocol = variants.to_protocol(definition)
                items = data["puzzles"]
            except (OSError, ValueError, KeyError):
                continue
            definition_text = json.dumps(definition, ensure_ascii=False)
            uids = present.setdefault(definition["name"], set())
            with self.db.transaction() as db:
                for item in items:
                    uid = hashlib.sha1((definition["name"] + json.dumps(item["start"])).encode()).hexdigest()
                    uids.add(uid)
                    kind = "material" if item.get("kind") == "material" else "mate"
                    alts = [line for line in item.get("alternatives", []) if isinstance(line, list)][:60]
                    themes = [theme for theme in item.get("themes", []) if isinstance(theme, str)][:6]
                    old = db.execute("SELECT id, solution, themes, alts FROM puzzles WHERE uid = ?", (uid,)).fetchone()
                    if old:
                        # neu berechnetes Material-Raetsel derselben Stellung: die gepruefte Loesung gilt
                        if kind == "material" and json.loads(old["solution"]) != item["solution"]:
                            db.execute("UPDATE puzzles SET solution = ?, alts = ?, themes = ?, mate_in = ?, kind = ? "
                                       "WHERE id = ?", (json.dumps(item["solution"]), json.dumps(alts),
                                                        json.dumps(themes), item["mate_in"], kind, old["id"]))
                        elif json.loads(old["themes"] or "[]") != themes or json.loads(old["alts"] or "[]") != alts:
                            # Motive nachgetragen oder neu erkannt (z. B. Mattbilder bei aelteren Matt-Raetseln),
                            # oder eine weitere Loesung gefunden
                            db.execute("UPDATE puzzles SET themes = ?, alts = ? WHERE id = ?",
                                       (json.dumps(themes), json.dumps(alts), old["id"]))
                        continue
                    # Material-Raetsel bringen ihre Start-Elo mit (Zuege, Motive, Zugwahl)
                    rating = item.get("rating")
                    if not isinstance(rating, (int, float)) or isinstance(rating, bool):
                        rating = start_rating(item["mate_in"], item.get("legal", 20)) + (250 if kind == "material" else 0)
                    db.execute("INSERT INTO puzzles (uid, game, definition, start, solution, mate_in, rating, kind, alts, themes) "
                               "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                               (uid, definition["name"], definition_text, json.dumps(item["start"]),
                                json.dumps(item["solution"]), item["mate_in"], rating, kind,
                                json.dumps(alts), json.dumps(themes)))
                    added += 1
            del protocol
        # Raetsel, die in keiner Datei ihres Spiels mehr stehen (ersetzt oder aussortiert), werden
        # nicht mehr gestellt - Laeufe und Wertungen bleiben. Eingeschickte Raetsel stehen nie in Dateien.
        with self.db.transaction() as db:
            for game, uids in present.items():
                for row in db.execute("SELECT id, uid, retired FROM puzzles WHERE game = ? AND contributor IS NULL",
                                      (game,)).fetchall():
                    gone = row["uid"] not in uids
                    if gone != bool(row["retired"]):
                        db.execute("UPDATE puzzles SET retired = ? WHERE id = ?", (int(gone), row["id"]))
        return added

    # ------------------------------------------------------------ Auskunft

    def games(self) -> list:
        with self.db.connect() as db:
            return [{"name": r["game"], "count": r["n"]} for r in db.execute(
                "SELECT game, COUNT(*) AS n FROM puzzles WHERE retired = 0 AND " + ORIGINAL.format(col="puzzles.game") +
                " GROUP BY game ORDER BY game = '10x10 Chess' DESC, game")]

    def player(self, user_id: int, game: str | None = None) -> dict:
        """Raetsel-Elo ueber alle Spiele - oder nur in einem Spiel."""
        with self.db.connect() as db:
            row = (db.execute("SELECT * FROM puzzle_ratings WHERE user_id = ? AND game = ?", (user_id, game)).fetchone()
                   if game else db.execute("SELECT * FROM puzzle_players WHERE user_id = ?", (user_id,)).fetchone())
        if row is None:
            return {"rating": PLAYER_START, "solved": 0, "failed": 0}
        return {"rating": round(row["rating"]), "solved": row["solved"], "failed": row["failed"]}

    def player_games(self, user_id: int) -> list:
        """Die Raetsel-Elo je Spiel, das meistgeloeste zuerst."""
        with self.db.connect() as db:
            rows = db.execute("SELECT * FROM puzzle_ratings WHERE user_id = ? AND solved + failed > 0 "
                              "ORDER BY solved + failed DESC, game", (user_id,)).fetchall()
        return [{"game": r["game"], "rating": round(r["rating"]), "solved": r["solved"], "failed": r["failed"]}
                for r in rows]

    def top(self, limit: int = 50) -> list:
        with self.db.connect() as db:
            rows = db.execute(
                "SELECT u.id, u.name, p.rating, p.solved, p.failed FROM puzzle_players p JOIN users u ON u.id = p.user_id "
                "WHERE u.deleted = 0 AND u.blocked = 0 AND u.guest = 0 AND p.solved + p.failed >= 5 "
                "ORDER BY p.rating DESC LIMIT ?", (limit,)).fetchall()
        return [{"id": r["id"], "name": r["name"], "rating": round(r["rating"]), "solved": r["solved"],
                 "failed": r["failed"]} for r in rows]

    # ------------------------------------------------------------ Spielen

    def _state(self, puzzle, history: list) -> dict:
        state = self.movegen.variant_state(variants.to_protocol(json.loads(puzzle["definition"])), history)
        state.pop("ok", None)
        return state

    @staticmethod
    def _lines(puzzle) -> list:
        """Hauptloesung und gleichwertige weitere Loesungen (alle gelten als richtig)."""
        return [json.loads(puzzle["solution"])] + json.loads(puzzle["alts"] or "[]")

    def _solution(self, puzzle, run) -> list:
        """Die Zugfolge, auf der der Spieler gerade ist - mit seinem eigenen letzten Zug, falls er ein
        anderes Matt gespielt hat als das gespeicherte."""
        try:
            data = json.loads(run["alt"]) if run["alt"] else {}
        except ValueError:
            data = {}
        if isinstance(data, list):
            data = {"last": data}
        lines = self._lines(puzzle)
        line = list(lines[data.get("line", 0)] if 0 <= data.get("line", 0) < len(lines) else lines[0])
        if data.get("last") and run["step"] >= len(line):
            line[-1] = data["last"]
        return line

    def _view(self, puzzle, run) -> dict:
        start, solution = json.loads(puzzle["start"]), self._solution(puzzle, run)
        history = start + solution[:run["step"]]
        state = self._state(puzzle, history)
        finished = run["status"] != "open"
        if finished:
            state["legal"], state["reach"] = [], []
        with self.db.connect() as db:
            own = db.execute("SELECT id FROM variants WHERE name = ? ORDER BY builtin DESC, id LIMIT 1",
                             (puzzle["game"],)).fetchone()
        view = {"variant_id": own["id"] if own else None, "id": puzzle["id"], "game": puzzle["game"], "definition": json.loads(puzzle["definition"]),
                "state": state, "color": self._state(puzzle, start)["turn"], "mate_in": puzzle["mate_in"], "kind": puzzle["kind"],
                "level": level_of(puzzle["rating"]), "level_name": LEVEL_NAMES[level_of(puzzle["rating"])],
                "step": run["step"], "status": run["status"], "hints": run["hints"],
                "last": history[-1] if history else None, "total": len(solution)}
        if finished:
            # Anzeige nach dem Loesen: die Elo in diesem Spiel
            game_delta = run["game_delta"] if run["game_delta"] is not None else run["delta"]
            view.update(solution=solution, rating=round(puzzle["rating"]), delta=game_delta,
                        start=start, player=self.player(run["user_id"], puzzle["game"]),
                        themes=json.loads(puzzle["themes"] or "[]"))   # Motive erst nach dem Loesen (sonst ein Tipp)
        return view

    def _run(self, db, user_id: int, puzzle_id: int):
        puzzle = db.execute("SELECT * FROM puzzles WHERE id = ?", (puzzle_id,)).fetchone()
        run = db.execute("SELECT * FROM puzzle_runs WHERE user_id = ? AND puzzle_id = ?",
                         (user_id, puzzle_id)).fetchone()
        if puzzle is None or run is None:
            raise ApiError(404, "Dieses Rätsel gibt es nicht.")
        return puzzle, run

    def at(self, user: dict, puzzle_id: int, step: int) -> dict:
        """Die Stellung nach `step` Zuegen der Loesung - zum Durchklicken, erst wenn das Raetsel beendet ist."""
        with self.db.connect() as db:
            puzzle, run = self._run(db, user["id"], puzzle_id)
        if run["status"] == "open":
            raise ApiError(409, "Die Lösung gibt es erst, wenn das Rätsel beendet ist.")
        start, solution = json.loads(puzzle["start"]), self._solution(puzzle, run)
        if not 0 <= step <= len(solution):
            raise ApiError(404, "So viele Züge hat die Lösung nicht.")
        state = self._state(puzzle, start + solution[:step])
        state["legal"], state["reach"] = [], []
        result = {"step": step, "total": len(solution), "state": state, "last": (start + solution[:step])[-1]}
        if step:
            move = solution[step - 1]
            before = self._state(puzzle, start + solution[:step - 1])
            cell = before["cells"][move[0]]
            definition = json.loads(puzzle["definition"])
            result.update(move=move, piece=definition["pieces"][cell[0]]["name"] if cell else "",
                          solver=(step % 2 == 1))
        return result

    def explore(self, user: dict, puzzle_id: int, step: object, line: object) -> dict:
        """Ausprobieren nach dem Loesen: ab der Stellung nach `step` Zuegen der Loesung beliebige Zuege fuer beide
        Seiten. Liefert die Stellung dazu (und die Ausgangsstellung, fuer den Vergleich mit dem richtigen Zug)."""
        with self.db.connect() as db:
            puzzle, run = self._run(db, user["id"], puzzle_id)
        if run["status"] == "open":
            raise ApiError(409, "Ausprobieren geht erst, wenn das Rätsel beendet ist.")
        start, solution = json.loads(puzzle["start"]), self._solution(puzzle, run)
        if type(step) is not int or not 0 <= step <= len(solution):
            raise ApiError(404, "So viele Züge hat die Lösung nicht.")
        if not isinstance(line, list) or len(line) > MAX_TRIED:
            raise ApiError(400, "Ungültige Zugfolge.")
        base = start + solution[:step]
        history, state = list(base), self._state(puzzle, base)
        base_state = state
        for move in line:
            if not any(legal[:4] == move for legal in state["legal"]):
                raise ApiError(400, "Dieser Zug ist nicht erlaubt.")
            history.append(move)
            state = self._state(puzzle, history)
        return {"definition": json.loads(puzzle["definition"]), "base": base, "base_state": base_state,
                "history": history, "state": state}

    def view(self, user: dict, puzzle_id: int) -> dict:
        with self.db.connect() as db:
            puzzle, run = self._run(db, user["id"], puzzle_id)
        return self._view(puzzle, run)

    def levels(self, game: str | None = None) -> dict:
        """Wie viele Raetsel es je Stufe gibt."""
        with self.db.connect() as db:
            rows = db.execute("SELECT rating FROM puzzles WHERE retired = 0 AND " + ORIGINAL.format(col="puzzles.game")
                              + (" AND game = ?" if game else ""), ((game,) if game else ())).fetchall()
        counts = {key: 0 for key in LEVELS}
        for row in rows:
            counts[level_of(row["rating"])] += 1
        return counts

    def next(self, user: dict, game: object = None, level: object = None) -> dict:
        me = user["id"]
        if game is not None and not isinstance(game, str):
            raise ApiError(400, "Bitte ein Spiel wählen.")
        if level not in (None, "", "all") and level not in LEVELS:
            raise ApiError(400, "Ungültige Schwierigkeit.")
        mixed = level == "all"  # quer durch alle Stufen, ohne Blick auf die eigene Elo
        level = None if mixed else level or None
        with self.db.transaction() as db:
            # ein angefangenes Raetsel zuerst
            open_run = db.execute("SELECT r.*, p.game FROM puzzle_runs r JOIN puzzles p ON p.id = r.puzzle_id "
                                  "WHERE r.user_id = ? AND r.status = 'open' AND p.retired = 0 AND " + ORIGINAL.format(col="p.game")
                                  + " ORDER BY r.started DESC LIMIT 1", (me,)).fetchone()
            open_level = None
            if open_run and level:
                open_level = level_of(db.execute("SELECT rating FROM puzzles WHERE id = ?",
                                                 (open_run["puzzle_id"],)).fetchone()["rating"])
            if open_run and (not game or open_run["game"] == game) and (not level or open_level == level):
                puzzle = db.execute("SELECT * FROM puzzles WHERE id = ?", (open_run["puzzle_id"],)).fetchone()
                return self._view(puzzle, open_run)
            # passend zur eigenen Elo - im gewaehlten Spiel die Elo dieses Spiels
            rating = (db.execute("SELECT rating FROM puzzle_ratings WHERE user_id = ? AND game = ?", (me, game)).fetchone()
                      if game else db.execute("SELECT rating FROM puzzle_players WHERE user_id = ?", (me,)).fetchone())
            rating = rating["rating"] if rating else PLAYER_START
            low, high = LEVELS[level] if level else (0, 10_000)
            # ohne Stufe: passend zur eigenen Elo; mit Stufe: mitten aus dieser Stufe
            target = rating if not level else min(max(rating, low), high - 1 if high < 10_000 else rating)
            query = ("SELECT * FROM puzzles WHERE id NOT IN (SELECT puzzle_id FROM puzzle_runs WHERE user_id = ?) "
                     "AND rating >= ? AND rating < ? AND retired = 0 AND " + ORIGINAL.format(col="puzzles.game") + " "
                     + ("AND game = ? " if game else "")
                     + ("AND (? IS NULL OR kind = ?) ")
                     + ("ORDER BY RANDOM() LIMIT 6" if mixed else "ORDER BY ABS(rating - ?) LIMIT 6"))
            latest = [r["kind"] for r in db.execute(
                "SELECT p.kind FROM puzzle_runs r JOIN puzzles p ON p.id = r.puzzle_id WHERE r.user_id = ? "
                "ORDER BY r.started DESC, r.rowid DESC LIMIT 2", (me,))]
            kind = wanted_kind(latest)
            args = [me, low, high, *([game] if game else [])]
            rows = db.execute(query, (*args, kind, kind, *(() if mixed else (target,)))).fetchall()
            if not rows and kind:   # von der Art keines mehr frei: dann die andere
                rows = db.execute(query, (*args, None, None, *(() if mixed else (target,)))).fetchall()
            if not rows:
                raise ApiError(404, "Keine neuen Rätsel mehr – schau später noch einmal vorbei.")
            puzzle = self._rng.choice(rows)
            db.execute("INSERT INTO puzzle_runs (user_id, puzzle_id, started) VALUES (?, ?, ?)",
                       (me, puzzle["id"], int(time.time())))
            run = db.execute("SELECT * FROM puzzle_runs WHERE user_id = ? AND puzzle_id = ?",
                             (me, puzzle["id"])).fetchone()
        return self._view(puzzle, run)

    def move(self, user: dict, puzzle_id: int, move: object) -> dict:
        if not isinstance(move, list) or len(move) != 4 or not all(type(n) is int for n in move):
            raise ApiError(400, "Ungültiger Zug.")
        with self.db.connect() as db:
            puzzle, run = self._run(db, user["id"], puzzle_id)
        if run["status"] != "open":
            raise ApiError(409, "Dieses Rätsel ist schon beendet.")
        start, solution = json.loads(puzzle["start"]), self._solution(puzzle, run)
        step = run["step"]
        history = start + solution[:step]
        before = self._state(puzzle, history)
        if not any(legal[:4] == move for legal in before["legal"]):
            raise ApiError(400, "Dieser Zug ist nicht erlaubt.")
        # jede Loesung, die bis hierher dieselben Zuege hat und mit diesem Zug weitergeht, gilt
        lines = self._lines(puzzle)
        chosen = next((i for i, line in enumerate(lines) if line[:step] == solution[:step]
                       and len(line) > step and line[step] == move), None)
        correct = chosen is not None
        alt_last = None
        if correct:
            solution = lines[chosen]
        else:
            last = step == len(solution) - 1
            if last and puzzle["kind"] == "mate":   # beim letzten Zug zaehlt jedes Matt
                correct = self._state(puzzle, history + [move])["status"] == "checkmate"
                alt_last = move
        last = step == len(solution) - 1
        line_index = chosen if chosen is not None else 0
        if chosen is None and correct:   # anderes Matt: Linie bleibt die bisherige
            line_index = next((i for i, line in enumerate(lines) if line[:step] == solution[:step]), 0)
        saved = json.dumps({"line": line_index, "last": alt_last}) if (line_index or alt_last) else None
        with self.db.transaction() as db:
            current = db.execute("SELECT status, step FROM puzzle_runs WHERE user_id = ? AND puzzle_id = ?",
                                 (user["id"], puzzle_id)).fetchone()
            if current["status"] != "open" or current["step"] != step:
                raise ApiError(409, "Das Brett hat sich inzwischen geändert.")
            if not correct:
                self._finish(db, user, puzzle, run, solved=False)
            elif last:
                db.execute("UPDATE puzzle_runs SET step = ?, alt = ? WHERE user_id = ? AND puzzle_id = ?",
                           (step + 1, saved, user["id"], puzzle_id))
                self._finish(db, user, puzzle, run, solved=True)
            else:
                # der Gegner antwortet: der Loeser steht dann wieder vor einem Zug
                db.execute("UPDATE puzzle_runs SET step = ?, alt = ? WHERE user_id = ? AND puzzle_id = ?",
                           (step + 2, saved, user["id"], puzzle_id))
        with self.db.connect() as db:
            puzzle, run = self._run(db, user["id"], puzzle_id)
        view = self._view(puzzle, run)
        view["correct"] = correct
        if correct and run["status"] == "open":
            view["reply"] = solution[step + 1]
        return view

    def hint(self, user: dict, puzzle_id: int) -> dict:
        with self.db.transaction() as db:
            puzzle, run = self._run(db, user["id"], puzzle_id)
            if run["status"] != "open":
                raise ApiError(409, "Dieses Rätsel ist schon beendet.")
            solution = self._solution(puzzle, run)
            hints = min(MAX_HINTS, run["hints"] + 1)
            db.execute("UPDATE puzzle_runs SET hints = ? WHERE user_id = ? AND puzzle_id = ?",
                       (hints, user["id"], puzzle_id))
        wanted = solution[run["step"]]
        definition = json.loads(puzzle["definition"])
        history = json.loads(puzzle["start"]) + solution[:run["step"]]
        cell = self._state(puzzle, history)["cells"][wanted[0]]
        piece = definition["pieces"][cell[0]]["name"] if cell else ""
        result = {"hints": hints, "piece": piece, "from": wanted[0]}
        if hints >= 2:
            result["to"] = wanted[1]
        return result

    def give_up(self, user: dict, puzzle_id: int) -> dict:
        with self.db.transaction() as db:
            puzzle, run = self._run(db, user["id"], puzzle_id)
            if run["status"] != "open":
                raise ApiError(409, "Dieses Rätsel ist schon beendet.")
            self._finish(db, user, puzzle, run, solved=False)
        return self.view(user, puzzle_id)

    # ------------------------------------------------------------ Wertung

    def _finish(self, db, user: dict, puzzle, run, solved: bool) -> None:
        me = user["id"]
        status = "solved" if solved else "failed"
        delta = None
        game_delta = None
        db.execute("INSERT OR IGNORE INTO puzzle_players (user_id) VALUES (?)", (me,))
        player = db.execute("SELECT * FROM puzzle_players WHERE user_id = ?", (me,)).fetchone()
        db.execute("INSERT OR IGNORE INTO puzzle_ratings (user_id, game, rating) VALUES (?, ?, ?)",
                   (me, puzzle["game"], PLAYER_START))
        in_game = db.execute("SELECT * FROM puzzle_ratings WHERE user_id = ? AND game = ?", (me, puzzle["game"])).fetchone()
        rated = not user["guest"]
        if rated:
            hinted = run["hints"] > 0
            score = 1.0 if solved else 0.0

            def change_for(row) -> float:
                if hinted and solved:
                    return 0.0                     # mit Tipp: kein Gewinn
                k = K_PLAYER_NEW if row["solved"] + row["failed"] < 20 else K_PLAYER
                return k * (score - expected_score(row["rating"], puzzle["rating"]))

            change, game_change = change_for(player), change_for(in_game)
            delta, game_delta = round(change), round(game_change)
            db.execute("UPDATE puzzle_players SET rating = rating + ?, solved = solved + ?, failed = failed + ? "
                       "WHERE user_id = ?", (change, int(solved), int(not solved), me))
            db.execute("UPDATE puzzle_ratings SET rating = rating + ?, solved = solved + ?, failed = failed + ? "
                       "WHERE user_id = ? AND game = ?", (game_change, int(solved), int(not solved), me, puzzle["game"]))
            if not (hinted and solved):            # das Raetsel wird nicht durch Tipps leichter
                # das Raetsel misst sich an der Elo des Loesers in genau diesem Spiel
                expected = expected_score(in_game["rating"], puzzle["rating"])
                kp = K_PUZZLE_NEW if puzzle["attempts"] < 30 else K_PUZZLE
                shift = kp * ((1.0 - score) - (1.0 - expected))
                db.execute("UPDATE puzzles SET rating = MAX(300, MIN(3000, rating + ?)) WHERE id = ?",
                           (shift, puzzle["id"]))
            db.execute("UPDATE puzzles SET attempts = attempts + 1, solved = solved + ? WHERE id = ?",
                       (int(solved), puzzle["id"]))
        db.execute("UPDATE puzzle_runs SET status = ?, delta = ?, game_delta = ? WHERE user_id = ? AND puzzle_id = ?",
                   (status, delta, game_delta, me, puzzle["id"]))
