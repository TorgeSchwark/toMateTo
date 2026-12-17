"""Partien gegen die Engine - mit begrenzter Zahl von Plaetzen.

Auf der ganzen Website laufen hoechstens `max_games` (Standard 3) Partien
gegen die Engine gleichzeitig, damit der Raspberry Pi nicht ueberlastet wird.
Jedes Konto belegt hoechstens einen Platz. Ein Platz wird frei, wenn die
Partie endet, abgebrochen wird oder zu lange kein Zug kommt.

Die Stellung liegt beim Server: sonst liesse sich die Begrenzung umgehen und
das Ergebnis im Protokoll waere frei erfunden.
"""

from __future__ import annotations

import os

import json
import random
import threading
import time

from db import Database
from engine_levels import CHESS_STYLE, LADDER, NAMES, START, normal, pick_line
from engine_pool import EnginePool, EngineError
from errors import ApiError
from movegen import START_FEN, Movegen, random_960_fen
from rules import opposite, position_key, standard_outcome
from storage import Storage
from waitlist import FULL

MAX_ENGINE_GAMES = 3
IDLE_SECONDS = 5 * 60   # laenger ohne Zug: die Partie verfaellt
THINK_SECONDS = 5.0   # so lange rechnet der Computer je Zug, fuer alle gleich


def think_seconds() -> float:
    """Die Bedenkzeit ist fest: Die Seite bietet keine Wahl, und was eine
    Anfrage mitschickt, zaehlt nicht (nur Tests stellen sie um)."""
    try:
        return float(os.environ.get("TOMATETO_THINK_SECONDS") or THINK_SECONDS)
    except ValueError:
        return THINK_SECONDS


def ponder_key(game_id: int) -> str:
    """Unter diesem Namen haelt der Engine-Pool den Prozess einer Partie."""
    return f"chess-{game_id}"


class EngineGames:
    # Schachpartien und Partien in eigenen Spielen (variant_engine_games.py)
    # teilen sich die Tabelle - und damit die Plaetze. Die Spalte "variant" ist
    # bei Schach leer; jede Klasse zeigt und aendert nur ihre eigene Art.
    variant_games = False

    def __init__(self, database: Database, movegen: Movegen, pool: EnginePool,
                 max_games: int = MAX_ENGINE_GAMES, idle_seconds: int = IDLE_SECONDS):
        self.db = database
        self.movegen = movegen
        self.pool = pool
        self.max_games = max_games
        self.idle_seconds = idle_seconds
        self._thinking: set = set()  # Konten, fuer die gerade gerechnet wird
        self._thinking_lock = threading.Lock()
        self.waitlist = None  # waitlist.Waitlist, vom Server gesetzt
        self.ratings = None   # engine_levels.EngineRatings, vom Server gesetzt
        self.analyst = None   # chess_analyst.ChessAnalyst: fuer die Zufallsauswahl der unteren Stufen
        self._chance = random.Random()

    # ------------------------------------------------------------ Plaetze

    def _end(self, db, row, status: str, winner: str, reason: str) -> None:
        """Gibt den Platz frei und schreibt das Protokoll (in einer Transaktion)."""
        changed = db.execute("UPDATE engine_games SET status = ?, winner = ?, reason = ?, updated = ? "
                             "WHERE id = ? AND status = 'active'",
                             (status, winner, reason, int(time.time()), row["id"])).rowcount
        if changed and status == "finished" and row["rated"] and self.ratings is not None:
            level = json.loads(row["variant"]).get("level", "stark") if row["variant"] else row["level"]
            score = 0.5 if not winner else 1.0 if winner == row["human_color"] else 0.0
            human_moves = (len(json.loads(row["moves"])) + (1 if row["human_color"] == "w" else 0)) // 2
            delta = self.ratings.settle(db, row["user_id"], "variant" if row["variant"] else "chess", level, score,
                                        human_moves)
            if delta is not None:
                db.execute("UPDATE engine_games SET delta = ? WHERE id = ?", (delta, row["id"]))
        if not changed or (status != "finished" and row["ply"] < 2):
            return  # ohne eigenen Zug abgebrochen: nichts zu protokollieren
        name = db.execute("SELECT name FROM users WHERE id = ?", (row["user_id"],)).fetchone()["name"]
        if status != "finished":
            result = "abort"
        elif not winner:
            result = "draw"
        else:
            result = "win" if winner == row["human_color"] else "loss"
        if row["variant"]:  # eigenes Spiel: Zuege als Text, keine FEN
            moves, final_fen = ";".join(entry["text"] for entry in json.loads(row["moves"])), ""
        else:
            moves, final_fen = ";".join(json.loads(row["moves"])), json.loads(row["fens"])[-1]
        Storage.log_engine_game(db, name, row["user_id"], row["human_color"], result, reason,
                                moves, final_fen, row["engine_id"])

    def _expire(self, db) -> None:
        limit = int(time.time()) - self.idle_seconds
        with self._thinking_lock:
            busy = set(self._thinking)
        for row in db.execute("SELECT * FROM engine_games WHERE status = 'active' AND updated < ?",
                              (limit,)).fetchall():
            if row["user_id"] not in busy:
                self._end(db, row, "expired", "", "idle")

    def _expire_if_due(self) -> None:
        """Wird oft aufgerufen: gesperrt wird nur, wenn wirklich etwas ablaeuft."""
        with self.db.connect() as db:
            due = db.execute("SELECT 1 FROM engine_games WHERE status = 'active' AND updated < ? LIMIT 1",
                             (int(time.time()) - self.idle_seconds,)).fetchone()
        if due:
            with self.db.transaction() as db:
                self._expire(db)

    def slots(self) -> dict:
        self._expire_if_due()
        with self.db.connect() as db:
            running, oldest = db.execute(
                "SELECT COUNT(*), MIN(updated) FROM engine_games WHERE status = 'active'").fetchone()
        result = {"running": running, "max": self.max_games, "idle_minutes": round(self.idle_seconds / 60, 1)}
        if running >= self.max_games and oldest is not None:  # wann spaetestens ein Platz frei wird
            result["next_free_in"] = self._seconds_left(oldest)
        return result

    def check_free(self, db, user: dict, running: int) -> None:
        """Wirft den Fehler "voll", wenn dieses Konto jetzt keinen Platz bekommt
        (alle belegt, oder die freien sind fuer Wartende reserviert)."""
        if running >= self.max_games or (self.waitlist and not self.waitlist.allows(db, user["id"], running,
                                                                                   self.max_games)):
            raise ApiError(409, f"Gerade laufen schon {running} von {self.max_games} Partien gegen die Engine. "
                                "Du kannst dich auf die Warteliste setzen.", FULL)

    def running_for(self, user_id: int) -> dict | None:
        """Laeuft fuer dieses Konto gerade eine Partie gegen den Computer? Die Seiten zeigen dann
        "Dein Spiel laeuft noch" mit dem Weg zurueck."""
        with self.db.connect() as db:
            row = db.execute("SELECT variant FROM engine_games WHERE user_id = ? AND status = 'active' "
                             "ORDER BY id DESC LIMIT 1", (user_id,)).fetchone()
        if row is None:
            return None
        if not row["variant"]:
            return {"url": "/chess", "name": "Standardschach"}
        game = json.loads(row["variant"])
        return {"url": f"/play?id={game['variant_id']}", "name": game["name"]}

    def _seconds_left(self, updated: int) -> int:
        """So lange noch ohne Zug, dann verfaellt die Partie."""
        return max(0, updated + self.idle_seconds - int(time.time()))

    # ------------------------------------------------------------ Partie

    def _load(self, db, user: dict, game_id: int):
        row = db.execute("SELECT * FROM engine_games WHERE id = ? AND user_id = ?",
                         (game_id, user["id"])).fetchone()
        if row is None or bool(row["variant"]) != self.variant_games:
            raise ApiError(404, "Diese Partie gibt es nicht.")
        return row

    def _active(self, user: dict, game_id: int):
        self._expire_if_due()
        with self.db.connect() as db:
            row = self._load(db, user, game_id)
        if row["status"] == "expired":
            raise ApiError(409, "Die Partie ist wegen Inaktivität abgelaufen. Starte eine neue.")
        if row["status"] != "active":
            raise ApiError(409, "Diese Partie ist schon zu Ende.")
        return row

    def _view(self, user: dict, game_id: int) -> dict:
        with self.db.connect() as db:
            row = self._load(db, user, game_id)
        fens, moves = json.loads(row["fens"]), json.loads(row["moves"])
        state = self.movegen.position(fens[-1])
        active = row["status"] == "active"
        human_moves = (len(moves) + (1 if row["human_color"] == "w" else 0)) // 2
        return {"id": row["id"], "color": row["human_color"], "status": row["status"], "winner": row["winner"],
                "reason": row["reason"], "fen": state["fen"], "turn": state["turn"], "check": state["check"],
                "legal": state["legal_uci"] if active else [], "moves": moves, "ply": row["ply"],
                "can_undo": active and human_moves > 0, "mate": state["status"] == "checkmate",
                "expires_in": self._seconds_left(row["updated"]) if active else None,
                "engine_id": row["engine_id"], "engine_name": row["engine_name"],
                **self._level_info(row)}

    def _level_info(self, row) -> dict:
        level = normal(row["level"]) if row["level"] else ""
        if not level:
            return {"level": "", "level_name": "", "engine_elo": None, "rated": False, "delta": row["delta"]}
        elo = None
        if self.ratings is not None:
            with self.db.connect() as db:
                elo = round(self.ratings.rating(db, "chess", level))
        return {"level": level, "level_name": NAMES[level], "engine_elo": elo, "rated": bool(row["rated"]),
                "delta": row["delta"]}

    def position_at(self, user: dict, game_id: int, ply: int) -> dict:
        """Nur zum Ansehen: die Stellung nach `ply` Halbzuegen."""
        with self.db.connect() as db:
            row = self._load(db, user, game_id)
        fens, moves = json.loads(row["fens"]), json.loads(row["moves"])
        if not 0 <= ply <= len(moves):
            raise ApiError(404, "So viele Züge hat diese Partie nicht.")
        state = self.movegen.position(fens[ply])
        return {"ply": ply, "total": len(moves), "fen": state["fen"], "turn": state["turn"], "check": state["check"],
                "last": moves[ply - 1] if ply else None}

    def current(self, user: dict) -> dict | None:
        self._expire_if_due()
        with self.db.connect() as db:
            row = db.execute("SELECT id FROM engine_games WHERE user_id = ? AND status = 'active' "
                             "AND variant = '' ORDER BY id DESC LIMIT 1", (user["id"],)).fetchone()
        return self._view(user, row["id"]) if row else None

    def create(self, user: dict, color: object, level: object = "l8", chess960: bool = False) -> dict:
        if color not in ("w", "b", "r"):
            raise ApiError(400, "Ungültige Farbe.")
        level = normal(level) if isinstance(level, str) else ""
        if level not in START:
            raise ApiError(400, "Ungültige Spielstufe.")
        if color == "r":
            color = random.SystemRandom().choice("wb")
        engine = self.pool.ready_info()
        if engine is None:
            raise ApiError(503, "Zurzeit ist keine Engine verfügbar.")
        now = int(time.time())
        with self.db.transaction() as db:  # Pruefen und Belegen ohne Luecke
            self._expire(db)
            # Die eigene laufende Partie wird ersetzt - ein Konto, ein Platz.
            for row in db.execute("SELECT * FROM engine_games WHERE user_id = ? AND status = 'active'",
                                  (user["id"],)).fetchall():
                self._end(db, row, "aborted", "", "new_game")
            running = db.execute("SELECT COUNT(*) FROM engine_games WHERE status = 'active'").fetchone()[0]
            self.check_free(db, user, running)
            game_id = db.execute(
                "INSERT INTO engine_games (user_id, human_color, fens, engine_id, engine_name, created, updated, level) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (user["id"], color, json.dumps([random_960_fen() if chess960 is True else START_FEN]), engine["id"], engine["name"], now, now,
                 level)).lastrowid
            if self.waitlist:
                self.waitlist.consume(db, user["id"])
        return self._view(user, game_id)

    def _apply(self, user: dict, row, move: str, state: dict, engine: tuple | None = None) -> None:
        moves = json.loads(row["moves"]) + [move]
        fens = json.loads(row["fens"]) + [state["fen"]]
        outcome = standard_outcome(state, [position_key(fen) for fen in fens])
        with self.db.transaction() as db:
            current = self._load(db, user, row["id"])
            if current["status"] != "active" or current["ply"] != row["ply"] or current["moves"] != row["moves"]:
                raise ApiError(409, "Das Brett hat sich inzwischen geändert.")
            db.execute("UPDATE engine_games SET moves = ?, fens = ?, ply = ?, updated = ? WHERE id = ?",
                       (json.dumps(moves), json.dumps(fens), len(moves), int(time.time()), row["id"]))
            if engine:
                db.execute("UPDATE engine_games SET engine_id = ?, engine_name = ? WHERE id = ?",
                           (*engine, row["id"]))
            if outcome:
                self._end(db, self._load(db, user, row["id"]), "finished", *outcome)

    def move(self, user: dict, game_id: int, move: object, ply: object) -> dict:
        row = self._active(user, game_id)
        if ply != row["ply"]:
            raise ApiError(409, "Das Brett hat sich inzwischen geändert.")
        fen = json.loads(row["fens"])[-1]
        if fen.split()[1] != row["human_color"]:
            raise ApiError(409, "Die Engine ist am Zug.")
        if not isinstance(move, str):
            raise ApiError(400, "Ungültiger Zug.")
        self._apply(user, row, move, self.movegen.position(fen, move))  # wirft bei illegalem Zug
        return self._view(user, game_id)

    def think(self, user: dict, game_id: int, ply: object) -> dict:
        """Laesst die Engine ziehen."""
        seconds = think_seconds()
        row = self._active(user, game_id)
        if ply != row["ply"]:
            raise ApiError(409, "Das Brett hat sich inzwischen geändert.")
        fen = json.loads(row["fens"])[-1]
        if fen.split()[1] == row["human_color"]:
            raise ApiError(409, "Du bist am Zug.")
        with self._thinking_lock:
            # Sonst koennte ein Konto mit parallelen Anfragen alle Kerne belegen.
            if user["id"] in self._thinking:
                raise ApiError(429, "Die Engine rechnet schon für dich.")
            self._thinking.add(user["id"])
        try:
            with self.db.connect() as db:
                db.execute("UPDATE engine_games SET updated = ? WHERE id = ? AND status = 'active'",
                           (int(time.time()), game_id))
            # Die Partie bleibt bei ihrer Engine-Version, auch nach einem Umschalten.
            result = self._choose(row, fen, seconds, game_id)
            self._apply(user, row, result["move"], result["state"],
                        (result["engine_id"], result["engine_name"]))
        finally:
            with self._thinking_lock:
                self._thinking.discard(user["id"])
        view = self._view(user, game_id)
        view["depth"] = result["depth"]
        return view

    def _choose(self, row, fen: str, seconds: float, game_id: int) -> dict:
        """Der Zug der Engine in der Stufe dieser Partie. Die obere Stufen rechnen nur kuerzer;
        die unteren waehlen mit Zufall unter den besten Zuegen."""
        level = normal(row["level"]) if row["level"] in START or row["level"] in ("anfaenger", "mittel", "stark") else "l8"
        share, lines, margin, warmth = CHESS_STYLE[level]
        milliseconds = max(10, int(seconds * 1000 * share))
        if lines and self.analyst is not None:
            try:
                found = self.analyst.analyse(fen, milliseconds, lines)["lines"]
                if found:
                    move = pick_line(found, margin, warmth, self._chance)["moves"][0]
                    return {"move": move, "state": self.movegen.position(fen, move), "depth": found[0]["depth"],
                            "engine_id": row["engine_id"], "engine_name": row["engine_name"]}
            except (EngineError, ApiError):
                pass   # ohne Analyse: kurz rechnen, wie die oberen Stufen
        return self.pool.best_move(fen, milliseconds, row["engine_id"] or None,
                                   key=ponder_key(game_id) if share >= 1.0 else None)

    def undo(self, user: dict, game_id: int) -> dict:
        row = self._active(user, game_id)
        moves, fens = json.loads(row["moves"]), json.loads(row["fens"])
        human = row["human_color"]
        if (len(moves) + (1 if human == "w" else 0)) // 2 == 0:
            raise ApiError(409, "Es gibt noch keinen eigenen Zug.")
        # Zurueck bis zur letzten Stellung, in der man selbst am Zug war.
        moves.pop()
        fens.pop()
        if fens[-1].split()[1] != human and moves:
            moves.pop()
            fens.pop()
        with self.db.transaction() as db:
            current = self._load(db, user, game_id)
            if current["status"] != "active" or current["moves"] != row["moves"]:
                raise ApiError(409, "Das Brett hat sich inzwischen geändert.")
            db.execute("UPDATE engine_games SET moves = ?, fens = ?, ply = ?, updated = ?, rated = 0 WHERE id = ?",
                       (json.dumps(moves), json.dumps(fens), len(moves), int(time.time()), game_id))
        return self._view(user, game_id)

    def resign(self, user: dict, game_id: int) -> dict:
        """Aufgeben; in den ersten beiden Halbzuegen ist es nur ein Abbruch."""
        self._active(user, game_id)
        with self.db.transaction() as db:
            row = self._load(db, user, game_id)
            if row["ply"] < 2:
                self._end(db, row, "aborted", "", "abort")
            else:
                self._end(db, row, "finished", opposite(row["human_color"]), "resign")
        return self._view(user, game_id)
