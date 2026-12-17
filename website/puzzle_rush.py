"""Rätsel-Rush: so viele Rätsel wie möglich hintereinander.

Drei Arten: 3 Minuten, 5 Minuten und "Überleben" (keine Zeitgrenze). In allen gilt: nach
dem dritten Fehler ist Schluss, und die Rätsel werden mit jedem gelösten schwerer. Gewertet
wird die Zahl der gelösten Rätsel. Die Rätsel kommen aus demselben Vorrat wie die normalen
(nur Original-Spiele), es ändert sich aber keine Rätsel-Elo - ein Rush ist ein eigener Lauf.

Fuer jeden Lauf merkt sich der Server das aktuelle Raetsel, den Schritt und die gewaehlte
Loesung; die Zeit zaehlt der Server (der Browser zeigt sie nur an).
"""

from __future__ import annotations

import json
import random
import time

from db import Database
from errors import ApiError
from puzzles import LEVEL_NAMES, ORIGINAL, Puzzles, level_of, wanted_kind

MODES = {"rush3": 180, "rush5": 300, "survival": 0}
MODE_NAMES = {"rush3": "3 Minuten", "rush5": "5 Minuten", "survival": "Überleben"}
MAX_STRIKES = 3
GRACE = 2                      # Sekunden Netzlaufzeit, die niemandem schaden sollen
IDLE = 1800                    # ein Lauf ohne Zug gilt nach 30 Minuten als beendet
TARGET_START, TARGET_STEP, TARGET_MAX = 500, 70, 2300


def today() -> str:
    return time.strftime("%Y-%m-%d")


class Rush:
    def __init__(self, database: Database, puzzles: Puzzles):
        self.db = database
        self.puzzles = puzzles
        self._rng = random.SystemRandom()

    # ------------------------------------------------------------ Hilfen

    def _sweep(self, db) -> None:
        """Abgelaufene oder liegengebliebene Laeufe beenden."""
        now = int(time.time())
        db.execute("UPDATE puzzle_rush SET status = 'done', reason = 'time', finished = ? "
                   "WHERE status = 'open' AND ends > 0 AND ends + ? < ?", (now, GRACE, now))
        db.execute("UPDATE puzzle_rush SET status = 'done', reason = 'idle', finished = ? "
                   "WHERE status = 'open' AND touched < ?", (now, now - IDLE))

    def _run(self, db, user_id: int, run_id: int):
        self._sweep(db)
        run = db.execute("SELECT * FROM puzzle_rush WHERE id = ? AND user_id = ?", (run_id, user_id)).fetchone()
        if run is None:
            raise ApiError(404, "Diesen Lauf gibt es nicht.")
        return run

    def _pick(self, db, run) -> int | None:
        seen = json.loads(run["seen"])
        target = min(TARGET_MAX, TARGET_START + TARGET_STEP * run["score"])
        rows = db.execute("SELECT id, rating, kind FROM puzzles WHERE game = ? AND retired = 0 AND " + ORIGINAL.format(col="puzzles.game"),
                          (run["game"],)).fetchall()
        free = [r for r in rows if r["id"] not in seen]
        if not free:
            return None
        # wie beim Einzelraetsel: halb Matt, halb Materialgewinn
        kinds = {r["id"]: r["kind"] for r in rows}
        wanted = wanted_kind([kinds.get(i) for i in reversed(seen[-2:])])
        if wanted:
            free = [r for r in free if r["kind"] == wanted] or free
        free.sort(key=lambda r: abs(r["rating"] - target))
        return self._rng.choice(free[:5])["id"]

    def _view(self, db, run, extra: dict | None = None) -> dict:
        now = time.time()
        view = {"id": run["id"], "game": run["game"], "mode": run["mode"], "mode_name": MODE_NAMES[run["mode"]],
                "status": run["status"], "reason": run["reason"], "score": run["score"], "strikes": run["strikes"],
                "max_strikes": MAX_STRIKES, "limit": MODES[run["mode"]],
                "left": max(0, round(run["ends"] - now, 1)) if run["ends"] else None}
        best = db.execute("SELECT MAX(score) AS b FROM puzzle_rush WHERE user_id = ? AND game = ? AND mode = ? AND status = 'done'",
                          (run["user_id"], run["game"], run["mode"])).fetchone()["b"] or 0
        view["best"] = max(best, run["score"]) if run["status"] == "done" else best
        if run["status"] == "open" and run["puzzle_id"]:
            puzzle = db.execute("SELECT * FROM puzzles WHERE id = ?", (run["puzzle_id"],)).fetchone()
            line = self._line(puzzle, run)
            history = json.loads(puzzle["start"]) + line[:run["step"]]
            state = self.puzzles._state(puzzle, history)
            view["puzzle"] = {"id": puzzle["id"], "definition": json.loads(puzzle["definition"]), "state": state,
                              "color": self.puzzles._state(puzzle, json.loads(puzzle["start"]))["turn"],
                              "last": history[-1] if history else None, "mate_in": puzzle["mate_in"],
                              "kind": puzzle["kind"], "level": level_of(puzzle["rating"]),
                              "level_name": LEVEL_NAMES[level_of(puzzle["rating"])], "step": run["step"]}
        view.update(extra or {})
        return view

    def _line(self, puzzle, run) -> list:
        lines = self.puzzles._lines(puzzle)
        return lines[run["line"]] if 0 <= run["line"] < len(lines) else lines[0]

    def _finish(self, db, run_id: int, reason: str) -> None:
        db.execute("UPDATE puzzle_rush SET status = 'done', reason = ?, finished = ? WHERE id = ? AND status = 'open'",
                   (reason, int(time.time()), run_id))

    def _advance(self, db, run_id: int, solved: bool) -> None:
        """Naechstes Raetsel (oder Ende, wenn keines mehr da ist)."""
        run = db.execute("SELECT * FROM puzzle_rush WHERE id = ?", (run_id,)).fetchone()
        seen = json.loads(run["seen"])
        if run["puzzle_id"]:
            seen.append(run["puzzle_id"])
        run = dict(run, seen=json.dumps(seen))
        nxt = self._pick(db, run)
        db.execute("UPDATE puzzle_rush SET seen = ?, puzzle_id = ?, step = 0, line = 0, touched = ? WHERE id = ?",
                   (json.dumps(seen), nxt, int(time.time()), run_id))
        if nxt is None:
            self._finish(db, run_id, "empty")

    # ------------------------------------------------------------ Lauf

    def start(self, user: dict, game: object, mode: object) -> dict:
        if mode not in MODES:
            raise ApiError(400, "Unbekannte Art des Rush.")
        if game not in [g["name"] for g in self.puzzles.games()]:
            raise ApiError(404, "Für dieses Spiel gibt es keine Rätsel.")
        now = int(time.time())
        with self.db.transaction() as db:
            self._sweep(db)
            db.execute("UPDATE puzzle_rush SET status = 'done', reason = 'left', finished = ? "
                       "WHERE user_id = ? AND status = 'open'", (now, user["id"]))
            ends = now + MODES[mode] if MODES[mode] else 0
            cursor = db.execute("INSERT INTO puzzle_rush (user_id, game, mode, started, ends, touched, day) "
                                "VALUES (?, ?, ?, ?, ?, ?, ?)", (user["id"], game, mode, now, ends, now, today()))
            run_id = cursor.lastrowid
            self._advance(db, run_id, False)
            run = db.execute("SELECT * FROM puzzle_rush WHERE id = ?", (run_id,)).fetchone()
            return self._view(db, run)

    def current(self, user: dict) -> dict | None:
        """Der offene Lauf des Spielers (nach Neuladen der Seite), sonst None."""
        with self.db.transaction() as db:
            self._sweep(db)
            run = db.execute("SELECT * FROM puzzle_rush WHERE user_id = ? AND status = 'open' ORDER BY id DESC LIMIT 1",
                             (user["id"],)).fetchone()
            return self._view(db, run) if run else None

    def view(self, user: dict, run_id: int) -> dict:
        with self.db.transaction() as db:
            run = self._run(db, user["id"], run_id)
            return self._view(db, run)

    def move(self, user: dict, run_id: int, move: object) -> dict:
        if not isinstance(move, list) or len(move) != 4 or not all(type(n) is int for n in move):
            raise ApiError(400, "Ungültiger Zug.")
        with self.db.transaction() as db:
            run = self._run(db, user["id"], run_id)
            if run["status"] != "open":
                return self._view(db, run, {"correct": False, "late": True})
            puzzle = db.execute("SELECT * FROM puzzles WHERE id = ?", (run["puzzle_id"],)).fetchone()
            line = self._line(puzzle, run)
            step = run["step"]
            start = json.loads(puzzle["start"])
            before = self.puzzles._state(puzzle, start + line[:step])
            if not any(legal[:4] == move for legal in before["legal"]):
                raise ApiError(400, "Dieser Zug ist nicht erlaubt.")
            lines = self.puzzles._lines(puzzle)
            chosen = next((i for i, other in enumerate(lines)
                           if other[:step] == line[:step] and len(other) > step and other[step] == move), None)
            correct = chosen is not None
            if correct:
                line = lines[chosen]
            elif step == len(line) - 1 and puzzle["kind"] == "mate":     # letzter Zug: jedes Matt zaehlt
                correct = self.puzzles._state(puzzle, start + line[:step] + [move])["status"] == "checkmate"
                chosen = run["line"]
            now = int(time.time())
            extra: dict = {"correct": correct}
            if correct and step == len(line) - 1:        # Raetsel geloest
                db.execute("UPDATE puzzle_rush SET score = score + 1, line = ? WHERE id = ?", (chosen, run_id))
                self._advance(db, run_id, True)
                extra["solved"] = True
            elif correct:                                 # der Gegner antwortet
                db.execute("UPDATE puzzle_rush SET step = ?, line = ?, touched = ? WHERE id = ?", (step + 2, chosen, now, run_id))
                extra["reply"] = line[step + 1]
            else:
                extra["expected"] = line[step]
                db.execute("UPDATE puzzle_rush SET strikes = strikes + 1 WHERE id = ?", (run_id,))
                if run["strikes"] + 1 >= MAX_STRIKES:
                    self._finish(db, run_id, "strikes")
                else:
                    self._advance(db, run_id, False)
            run = db.execute("SELECT * FROM puzzle_rush WHERE id = ?", (run_id,)).fetchone()
            return self._view(db, run, extra)

    def skip(self, user: dict, run_id: int) -> dict:
        """Aufgeben des aktuellen Raetsels zaehlt wie ein Fehler."""
        with self.db.transaction() as db:
            run = self._run(db, user["id"], run_id)
            if run["status"] != "open":
                return self._view(db, run)
            db.execute("UPDATE puzzle_rush SET strikes = strikes + 1 WHERE id = ?", (run_id,))
            if run["strikes"] + 1 >= MAX_STRIKES:
                self._finish(db, run_id, "strikes")
            else:
                self._advance(db, run_id, False)
            run = db.execute("SELECT * FROM puzzle_rush WHERE id = ?", (run_id,)).fetchone()
            return self._view(db, run, {"correct": False, "skipped": True})

    def finish(self, user: dict, run_id: int) -> dict:
        with self.db.transaction() as db:
            run = self._run(db, user["id"], run_id)
            self._finish(db, run_id, "left")
            run = db.execute("SELECT * FROM puzzle_rush WHERE id = ?", (run_id,)).fetchone()
            return self._view(db, run)

    # ------------------------------------------------------------ Bestwerte

    def stats(self, user_id: int) -> list:
        """Je Spiel und Art: bester Wert, bester Wert heute, Zahl der Laeufe - nach Spiel sortiert."""
        with self.db.transaction() as db:
            self._sweep(db)
            rows = db.execute("SELECT game, mode, MAX(score) AS best, COUNT(*) AS runs, "
                              "MAX(CASE WHEN day = ? THEN score END) AS today FROM puzzle_rush "
                              "WHERE user_id = ? AND status = 'done' GROUP BY game, mode", (today(), user_id)).fetchall()
        games: dict = {}
        for row in rows:
            games.setdefault(row["game"], {})[row["mode"]] = {"best": row["best"], "today": row["today"], "runs": row["runs"]}
        order = sorted(games, key=lambda name: (name != "10x10 Chess", name))
        return [{"game": name, "modes": games[name]} for name in order]

    def top(self, game: object, mode: object, period: object, limit: int = 20) -> list:
        if mode not in MODES:
            raise ApiError(400, "Unbekannte Art des Rush.")
        where, args = "r.status = 'done' AND r.mode = ? AND u.deleted = 0 AND u.blocked = 0 AND u.guest = 0", [mode]
        if game:
            where += " AND r.game = ?"
            args.append(game)
        if period == "day":
            where += " AND r.day = ?"
            args.append(today())
        with self.db.transaction() as db:
            self._sweep(db)
            rows = db.execute("SELECT u.id, u.name, MAX(r.score) AS best FROM puzzle_rush r JOIN users u ON u.id = r.user_id "
                              f"WHERE {where} GROUP BY u.id HAVING best > 0 ORDER BY best DESC, u.name LIMIT ?",
                              (*args, limit)).fetchall()
        return [{"id": r["id"], "name": r["name"], "best": r["best"]} for r in rows]

    def overview(self, user: dict | None) -> dict:
        with self.db.connect() as db:
            games = [dict(g, variant_id=(db.execute("SELECT id FROM variants WHERE name = ? ORDER BY builtin DESC, id LIMIT 1",
                                                    (g["name"],)).fetchone() or {"id": None})["id"])
                     for g in self.puzzles.games()]
        return {"modes": [{"id": key, "name": MODE_NAMES[key], "seconds": MODES[key]} for key in MODES],
                "games": games, "strikes": MAX_STRIKES,
                "stats": self.stats(user["id"]) if user else [],
                "current": self.current(user) if user else None}
