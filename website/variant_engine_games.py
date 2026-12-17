"""Partien in eigenen Spielen gegen den Computer.

Sie stehen in derselben Tabelle wie die Schachpartien gegen die Engine und
teilen sich deshalb deren Regeln: hoechstens `max_games` Partien gegen den
Computer auf der ganzen Website, je Konto hoechstens eine, Untaetigkeit gibt
den Platz frei. Die Stellung liegt beim Server; jeder Zug wird mit dem
Zuggenerator geprueft - auch die des Computers.
"""

from __future__ import annotations

import hashlib
import json
import random
import time

import variants
from engine_games import EngineGames, think_seconds
from errors import ApiError
from matches import Matches
from movegen import Movegen
from rules import variant_outcome
from storage import Storage
from engine_levels import LADDER, normal
from variant_engine import DEFAULT_LEVEL, GAME_LEVELS, LEVELS, VariantEngine, rules_key

KIND_EN_PASSANT = 2
KIND_EVOLVE = 4  # Verwandeln statt ziehen (Start = Ziel)


def position_key(state: dict) -> str:
    return hashlib.sha1(json.dumps([state["cells"], state["turn"]]).encode()).hexdigest()[:16]


def advance(movegen: Movegen, definition: dict, entries: list, move: list) -> tuple:
    """Prueft `move` in einer eigenen Variante und fuehrt ihn aus: (neuer
    Eintrag, Zustand danach, Ergebnis oder None). Auch fuer Engine-Duelle."""
    protocol = variants.to_protocol(definition)

    def state_after(played: list) -> dict:
        state = movegen.variant_state(protocol, [e["move"] for e in played])
        state.pop("ok", None)
        return state

    before = state_after(entries)
    if not any(legal[:4] == move for legal in before["legal"]):
        raise ApiError(400, "Dieser Zug ist nicht erlaubt.")
    source, target, _, kind = move
    piece = definition["pieces"][before["cells"][source][0]]
    # auch eine Verwandlung (move[2] >= 0) laesst sich nie zuruecknehmen
    irreversible = (before["cells"][target] is not None or kind == KIND_EVOLVE or kind == KIND_EN_PASSANT or piece["pawn"]
                    or move[2] >= 0)
    entry = {"move": move, "text": Matches._describe(definition, before, move),
             "quiet": 0 if irreversible else (entries[-1]["quiet"] + 1 if entries else 1)}
    after = state_after(entries + [entry])
    entry["key"] = position_key(after)
    played = entries + [entry]
    outcome = variant_outcome(after, len(played))
    if not outcome and sum(e["key"] == entry["key"] for e in played) >= 3:
        outcome = ("", "repetition")
    if not outcome and entry["quiet"] >= 100:
        outcome = ("", "50move")
    return entry, after, outcome


class VariantEngineGames(EngineGames):
    variant_games = True

    def __init__(self, chess_games: EngineGames, storage: Storage, engine: VariantEngine):
        super().__init__(chess_games.db, chess_games.movegen, chess_games.pool, chess_games.max_games,
                         chess_games.idle_seconds)
        # gemeinsam: je Konto rechnet nur eine Suche, egal welches Spiel
        self._thinking, self._thinking_lock = chess_games._thinking, chess_games._thinking_lock
        self.storage = storage
        self.engine = engine

    # ------------------------------------------------------------ Zustand

    def _state(self, game: dict, entries: list) -> dict:
        state = self.movegen.variant_state(variants.to_protocol(game["definition"]), [e["move"] for e in entries])
        state.pop("ok", None)
        return state

    def _view(self, user: dict, game_id: int) -> dict:
        with self.db.connect() as db:
            row = self._load(db, user, game_id)
        game, entries = json.loads(row["variant"]), json.loads(row["moves"])
        state = self._state(game, entries)
        active = row["status"] == "active"
        if not active:
            state["legal"], state["reach"] = [], []
        human_moves = (len(entries) + (1 if row["human_color"] == "w" else 0)) // 2
        return {"id": row["id"], "variant_id": game["variant_id"], "game": game["name"],
                "definition": game["definition"], "state": state, "color": row["human_color"],
                "status": row["status"], "winner": row["winner"], "reason": row["reason"], "ply": row["ply"],
                "history": [e["text"] for e in entries], "last": entries[-1]["move"] if entries else None,
                "can_undo": active and human_moves > 0, "engine": game["engine"],
                "level": game.get("level", "stark"), "level_name": GAME_LEVELS[game.get("level", "stark")],
                "engine_elo": self._engine_elo(game.get("level", "stark")), "rated": bool(row["rated"]),
                "delta": row["delta"], "chess960": bool(game.get("chess960")),
                "expires_in": self._seconds_left(row["updated"]) if active else None}

    def _engine_elo(self, level: str) -> int | None:
        if self.ratings is None:
            return None
        with self.db.connect() as db:
            return round(self.ratings.rating(db, "variant", level))

    def current(self, user: dict) -> dict | None:
        self._expire_if_due()
        with self.db.connect() as db:
            row = db.execute("SELECT id FROM engine_games WHERE user_id = ? AND status = 'active' "
                             "AND variant != '' ORDER BY id DESC LIMIT 1", (user["id"],)).fetchone()
        return self._view(user, row["id"]) if row else None

    def position_at(self, user: dict, game_id: int, ply: int) -> dict:
        """Nur zum Ansehen: die Stellung nach `ply` Halbzuegen."""
        with self.db.connect() as db:
            row = self._load(db, user, game_id)
        game, entries = json.loads(row["variant"]), json.loads(row["moves"])
        if not 0 <= ply <= len(entries):
            raise ApiError(404, "So viele Züge hat diese Partie nicht.")
        state = self._state(game, entries[:ply])
        state["legal"], state["reach"] = [], []
        return {"ply": ply, "total": len(entries), "state": state,
                "last": entries[ply - 1]["move"] if ply else None}

    def info(self, user_id: int | None, variant_id: int) -> dict:
        """Welcher Gegner wartet in diesem Spiel?"""
        variant = self.storage.get_variant(variant_id, user_id)
        if variant is None:
            raise ApiError(404, "Dieses Spiel gibt es nicht (mehr).")
        protocol = variants.to_protocol(variant["definition"])
        _, engine = self.engine.net_for(protocol)
        return {"name": variant["definition"]["name"], "builtin": variant["builtin"], "engine": engine,
                "insights": self.engine.training(protocol)["insights"],
                "levels": self.ratings.table("variant") if self.ratings else
                [{"id": key, "name": name} for key, name in LEVELS.items()], "default_level": DEFAULT_LEVEL}

    # ------------------------------------------------------------ Partie

    def create(self, user: dict, variant_id: object, color: object, level: object = DEFAULT_LEVEL,
               chess960: bool = False) -> dict:
        """chess960: gemischte Grundaufstellung (variants.chess960)."""
        if type(variant_id) is not int:
            raise ApiError(400, "Bitte ein Spiel wählen.")
        if color not in ("w", "b", "r"):
            raise ApiError(400, "Ungültige Farbe.")
        if not isinstance(level, str) or level not in GAME_LEVELS:
            raise ApiError(400, "Ungültige Spielstufe.")
        variant = self.storage.get_variant(variant_id, user["id"])
        if variant is None:
            raise ApiError(404, "Dieses Spiel gibt es nicht (mehr).")
        if variant["builtin"]:
            raise ApiError(400, "Für Standardschach gibt es die stärkere Engine unter „Schach“.")
        definition = variant["definition"]
        _, engine = self.engine.net_for(variants.to_protocol(definition))
        if chess960 is True:
            definition = variants.chess960(definition, self.movegen)
        if color == "r":
            color = random.SystemRandom().choice("wb")
        # Kopie der Regeln: die Partie bleibt spielbar, auch wenn das Spiel geloescht wird
        game = {"variant_id": variant_id, "name": definition["name"], "definition": definition, "engine": engine,
                "level": level, "chess960": "chess960" in definition}
        now = int(time.time())
        with self.db.transaction() as db:  # Pruefen und Belegen ohne Luecke
            self._expire(db)
            for row in db.execute("SELECT * FROM engine_games WHERE user_id = ? AND status = 'active'",
                                  (user["id"],)).fetchall():
                self._end(db, row, "aborted", "", "new_game")
            running = db.execute("SELECT COUNT(*) FROM engine_games WHERE status = 'active'").fetchone()[0]
            self.check_free(db, user, running)
            game_id = db.execute(
                "INSERT INTO engine_games (user_id, human_color, fens, engine_id, engine_name, variant, created, "
                "updated) VALUES (?, ?, '[]', ?, ?, ?, ?, ?)",
                (user["id"], color, f"Custom Game: {definition['name']}", f"{GAME_LEVELS[level]}: {engine['label']}",
                 json.dumps(game, ensure_ascii=False), now, now)).lastrowid
            if self.waitlist:
                self.waitlist.consume(db, user["id"])
        return self._view(user, game_id)

    def _play(self, user: dict, row, move: list) -> None:
        """Prueft den Zug, fuehrt ihn aus und beendet ggf. die Partie."""
        game, entries = json.loads(row["variant"]), json.loads(row["moves"])
        entry, _, outcome = advance(self.movegen, game["definition"], entries, move)
        entries.append(entry)
        with self.db.transaction() as db:
            current = self._load(db, user, row["id"])
            if current["status"] != "active" or current["ply"] != row["ply"] or current["moves"] != row["moves"]:
                raise ApiError(409, "Das Brett hat sich inzwischen geändert.")
            db.execute("UPDATE engine_games SET moves = ?, ply = ?, updated = ? WHERE id = ?",
                       (json.dumps(entries, ensure_ascii=False), len(entries), int(time.time()), row["id"]))
            if outcome:
                self._end(db, self._load(db, user, row["id"]), "finished", *outcome)

    @staticmethod
    def _turn(row) -> str:
        return "w" if row["ply"] % 2 == 0 else "b"

    def move(self, user: dict, game_id: int, move: object, ply: object) -> dict:
        row = self._active(user, game_id)
        if ply != row["ply"]:
            raise ApiError(409, "Das Brett hat sich inzwischen geändert.")
        if self._turn(row) != row["human_color"]:
            raise ApiError(409, "Der Computer ist am Zug.")
        if not isinstance(move, list) or len(move) != 4 or not all(type(n) is int for n in move):
            raise ApiError(400, "Ungültiger Zug.")
        self._play(user, row, move)
        return self._view(user, game_id)

    def think(self, user: dict, game_id: int, ply: object) -> dict:
        """Laesst den Computer ziehen."""
        seconds = think_seconds()
        row = self._active(user, game_id)
        if ply != row["ply"]:
            raise ApiError(409, "Das Brett hat sich inzwischen geändert.")
        if self._turn(row) == row["human_color"]:
            raise ApiError(409, "Du bist am Zug.")
        with self._thinking_lock:
            if user["id"] in self._thinking:
                raise ApiError(429, "Der Computer rechnet schon für dich.")
            self._thinking.add(user["id"])
        try:
            with self.db.connect() as db:
                db.execute("UPDATE engine_games SET updated = ? WHERE id = ? AND status = 'active'",
                           (int(time.time()), game_id))
            game, entries = json.loads(row["variant"]), json.loads(row["moves"])
            with self.pool.search_slot():  # dieselben Rechenplaetze wie die Schach-Engine
                # 960: das Netz der urspruenglichen Aufstellung rechnet mit
                base = variants.base_definition(game["definition"])
                answer = self.engine.game_think(game_id, variants.to_protocol(game["definition"]),
                                           [e["move"] for e in entries], int(seconds * 1000),
                                           game.get("level", "stark"),
                                           rules_key(variants.to_protocol(base)) if base is not game["definition"] else None)
            self._play(user, row, answer["move"])
        finally:
            with self._thinking_lock:
                self._thinking.discard(user["id"])
        view = self._view(user, game_id)
        view.update(depth=answer["depth"], score=answer["score"], nodes=answer["nodes"])
        return view

    def undo(self, user: dict, game_id: int) -> dict:
        row = self._active(user, game_id)
        entries = json.loads(row["moves"])
        human = row["human_color"]
        if (len(entries) + (1 if human == "w" else 0)) // 2 == 0:
            raise ApiError(409, "Es gibt noch keinen eigenen Zug.")
        # Zurueck bis zur letzten Stellung, in der man selbst am Zug war.
        entries.pop()
        if ("w" if len(entries) % 2 == 0 else "b") != human and entries:
            entries.pop()
        with self.db.transaction() as db:
            current = self._load(db, user, game_id)
            if current["status"] != "active" or current["moves"] != row["moves"]:
                raise ApiError(409, "Das Brett hat sich inzwischen geändert.")
            db.execute("UPDATE engine_games SET moves = ?, ply = ?, updated = ?, rated = 0 WHERE id = ?",
                       (json.dumps(entries, ensure_ascii=False), len(entries), int(time.time()), game_id))
        return self._view(user, game_id)
