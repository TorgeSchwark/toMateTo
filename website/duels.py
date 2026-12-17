"""Engine gegen Engine zum Zuschauen - nur fuer Konten, denen der Betreiber das
auf der Admin-Seite freigeschaltet hat.

Das Tempo bestimmt der Server: Zwischen zwei Zuegen liegt mindestens die
gewaehlte Pause, egal wie oft der Browser fragt. Gerechnet wird nur, wenn der
Zuschauer den naechsten Zug holt (niemand schaut zu: keine Rechenzeit), und nur
auf einem gerade freien Rechenplatz - Partien von Menschen warten nie darauf.

Etwas Zufall sorgt dafuer, dass nicht jedes Duell gleich verlaeuft: Schach
beginnt mit einer zufaelligen bekannten Eroeffnung, und die NNUE-Engine und der
Computer eigener Spiele spielen ab und zu einen fast gleich guten Zug. Die
klassische Engine kann keine Alternativen nennen; bei ihr sorgt nur die
Eroeffnung fuer Abwechslung.
"""

from __future__ import annotations

import json
import math
import os
import random
import threading
import time

import variants
from chess_analyst import ChessAnalyst
from db import Database
from engine_pool import EngineBusy, EngineError, EnginePool, list_versions
from variant_engine import NO_COMPUTE, NoCompute
from errors import ApiError
from matches import Matches
from movegen import START_FEN, Movegen
from rules import position_key, standard_outcome
from storage import Storage
from variant_engine import LEVELS, VariantEngine
from variant_engine_games import advance

DELAYS = (3, 5, 8, 15)  # Pause zwischen zwei Zuegen in Sekunden
DEFAULT_DELAY = 5
THINK_SECONDS = 2.5
MAX_PLIES = 400
KEEP = 20          # so viele Duelle je Konto bleiben (fuer die Analyse)
CHESS_VARIETY = 20  # Centibauern: so viel schlechter darf ein gewaehlter Zug sein
VARIANT_VARIETY = 30

# Seiten in eigenen Spielen: die Spielstufen und "stark" ohne trainiertes Netz
VARIANT_SIDES = {**{key: (key, False, name) for key, name in LEVELS.items()},
                 "regeln": ("stark", True, "Stark ohne Training")}

OPENINGS = (
    ("Italienische Partie", "e2e4 e7e5 g1f3 b8c6 f1c4 f8c5"),
    ("Spanische Partie", "e2e4 e7e5 g1f3 b8c6 f1b5 a7a6"),
    ("Schottische Partie", "e2e4 e7e5 g1f3 b8c6 d2d4 e5d4"),
    ("Sizilianische Verteidigung", "e2e4 c7c5 g1f3 d7d6 d2d4 c5d4"),
    ("Französische Verteidigung", "e2e4 e7e6 d2d4 d7d5 b1c3 g8f6"),
    ("Caro-Kann-Verteidigung", "e2e4 c7c6 d2d4 d7d5 b1c3 d5e4"),
    ("Skandinavische Verteidigung", "e2e4 d7d5 e4d5 d8d5 b1c3 d5a5"),
    ("Angenommenes Damengambit", "d2d4 d7d5 c2c4 d5c4 g1f3 g8f6"),
    ("Abgelehntes Damengambit", "d2d4 d7d5 c2c4 e7e6 b1c3 g8f6"),
    ("Slawische Verteidigung", "d2d4 d7d5 c2c4 c7c6 g1f3 g8f6"),
    ("Königsindische Verteidigung", "d2d4 g8f6 c2c4 g7g6 b1c3 f8g7"),
    ("Nimzoindische Verteidigung", "d2d4 g8f6 c2c4 e7e6 b1c3 f8b4"),
    ("Londoner System", "d2d4 d7d5 g1f3 g8f6 c1f4 e7e6"),
    ("Englische Eröffnung", "c2c4 e7e5 b1c3 g8f6 g1f3 b8c6"),
)


def delays() -> tuple:
    """Die angebotenen Pausen (nur Tests stellen kuerzere ein)."""
    text = os.environ.get("TOMATETO_DUEL_DELAYS")
    return tuple(float(part) for part in text.split(",")) if text else DELAYS


def think_seconds() -> float:
    try:
        return float(os.environ.get("TOMATETO_DUEL_THINK_SECONDS") or THINK_SECONDS)
    except ValueError:
        return THINK_SECONDS


def pick_with_variety(lines: list, margin: int, rng=random) -> dict:
    """Einer der Zuege, die hoechstens `margin` Centibauern schlechter sind als
    der beste, der beste am haeufigsten. Bei Matt immer der beste."""
    best = lines[0]
    if best["mate"]:
        return best
    close = [line for line in lines if not line["mate"] and best["score"] - line["score"] <= margin]
    weights = [math.exp(-(best["score"] - line["score"]) / max(1.0, margin / 2)) for line in close]
    return rng.choices(close, weights)[0]


def slim(state: dict) -> dict:
    """Nur zum Ansehen: ohne Zuege."""
    state = {key: value for key, value in state.items() if key not in ("ok", "legal_uci")}
    state["legal"], state["reach"] = [], []
    return state


class Duels:
    def __init__(self, database: Database, movegen: Movegen, pool: EnginePool, analyst: ChessAnalyst,
                 variant_engine: VariantEngine, storage: Storage):
        self.db = database
        self.movegen = movegen
        self.pool = pool
        self.analyst = analyst
        self.variant_engine = variant_engine
        self.storage = storage
        self.chess_definition = variants.standard_chess()
        self._thinking: set = set()
        self._lock = threading.Lock()

    # ------------------------------------------------------------ Auswahl

    def options(self) -> dict:
        analysing = self.analyst.versions()
        engines = [{"id": v["id"], "name": v["name"], "variety": v["id"] in analysing, "active": v["active"]}
                   for v in self.pool.status()["versions"] if not v["error"]]
        games = []
        for game in self.storage.list_variants(definitions=True):
            if game["builtin"]:
                continue
            trained = self.variant_engine.training(variants.to_protocol(game["definition"]))["trained"]
            games.append({"id": game["id"], "name": game["name"], "trained": trained})
        return {"engines": engines, "games": games, "delays": list(delays()),
                "default_delay": DEFAULT_DELAY if DEFAULT_DELAY in delays() else delays()[0],
                "sides": [{"id": key, "name": name} for key, (_, _, name) in VARIANT_SIDES.items()]}

    def overview(self, user: dict) -> dict:
        with self.db.connect() as db:
            rows = db.execute("SELECT * FROM duels WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                              (user["id"], KEEP)).fetchall()
        current = next((row["id"] for row in rows if row["status"] == "active"), None)
        return {**self.options(), "current": current, "duels": [self.summary(row) for row in rows]}

    @staticmethod
    def summary(row) -> dict:
        return {"id": row["id"], "title": row["title"], "chess": not row["game"],
                "white": json.loads(row["white"])["name"], "black": json.loads(row["black"])["name"],
                "ply": row["ply"], "status": row["status"], "winner": row["winner"], "reason": row["reason"],
                "opening": row["opening"], "created": row["created"]}

    # ------------------------------------------------------------ Anlegen

    def _chess_side(self, engine_id: object) -> dict:
        versions = list_versions(self.pool.engines_dir)
        if not isinstance(engine_id, str) or engine_id not in versions:
            raise ApiError(400, "Bitte zwei Engines wählen.")
        self.pool.ensure_verified(engine_id)
        return {"engine": engine_id, "name": versions[engine_id].name}

    @staticmethod
    def _variant_side(key: object) -> dict:
        if not isinstance(key, str) or key not in VARIANT_SIDES:
            raise ApiError(400, "Ungültige Spielstufe.")
        level, rules_only, name = VARIANT_SIDES[key]
        return {"level": level, "rules_only": rules_only, "name": name}

    def create(self, user: dict, body: dict) -> dict:
        delay = body.get("delay", DEFAULT_DELAY)
        if isinstance(delay, bool) or delay not in delays():
            raise ApiError(400, "Ungültiges Tempo.")
        kind = body.get("kind")
        game, book, fens, opening = "", [], [], ""
        if kind == "chess":
            white, black = self._chess_side(body.get("white")), self._chess_side(body.get("black"))
            opening, line = random.SystemRandom().choice(OPENINGS)
            book, fens, title = line.split(), [START_FEN], "Schach"
        elif kind == "variant":
            variant_id = body.get("variant_id")
            variant = self.storage.get_variant(variant_id) if type(variant_id) is int else None
            if variant is None or variant["builtin"]:
                raise ApiError(404, "Dieses Spiel gibt es nicht (mehr).")
            white, black = self._variant_side(body.get("white")), self._variant_side(body.get("black"))
            definition = variant["definition"]
            self.variant_engine.net_for(variants.to_protocol(definition))  # installiert?
            title = definition["name"]
            # Kopie der Regeln: das Duell bleibt ansehbar, auch wenn das Spiel geloescht wird
            game = json.dumps({"variant_id": variant_id, "name": title, "definition": definition},
                              ensure_ascii=False)
        else:
            raise ApiError(400, "Bitte Schach oder ein Custom Game wählen.")
        now = time.time()
        with self.db.transaction() as db:
            db.execute("UPDATE duels SET status = 'aborted', reason = 'new_game' "
                       "WHERE user_id = ? AND status = 'active'", (user["id"],))
            duel_id = db.execute(
                "INSERT INTO duels (user_id, game, title, white, black, opening, book, fens, delay, moved_at, created) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user["id"], game, title, json.dumps(white, ensure_ascii=False),
                 json.dumps(black, ensure_ascii=False), opening, json.dumps(book), json.dumps(fens), delay,
                 now - delay + min(delay, 1.5), int(now))).lastrowid  # der erste Zug kommt gleich
            db.execute("DELETE FROM duels WHERE user_id = ? AND status != 'active' AND id NOT IN "
                       "(SELECT id FROM duels WHERE user_id = ? ORDER BY id DESC LIMIT ?)",
                       (user["id"], user["id"], KEEP))
        return self.view(user, duel_id)

    # ------------------------------------------------------------ Ansehen

    def load(self, user: dict, duel_id: int):
        with self.db.connect() as db:
            row = db.execute("SELECT * FROM duels WHERE id = ? AND user_id = ?", (duel_id, user["id"])).fetchone()
        if row is None:
            raise ApiError(404, "Dieses Duell gibt es nicht.")
        return row

    def definition(self, row) -> dict:
        return json.loads(row["game"])["definition"] if row["game"] else self.chess_definition

    def state_at(self, row, ply: int) -> dict:
        if not row["game"]:
            return slim(self.movegen.position(json.loads(row["fens"])[ply]))
        moves = [entry["move"] for entry in json.loads(row["moves"])[:ply]]
        return slim(self.movegen.variant_state(variants.to_protocol(self.definition(row)), moves))

    def view(self, user: dict, duel_id: int) -> dict:
        row = self.load(user, duel_id)
        moves = json.loads(row["moves"])
        wait = max(0.0, row["moved_at"] + row["delay"] - time.time()) if row["status"] == "active" else 0.0
        variant_id = json.loads(row["game"]).get("variant_id") if row["game"] else None
        return {**self.summary(row), "variant_id": variant_id, "definition": self.definition(row), "state": self.state_at(row, row["ply"]),
                "last": moves[-1]["move"] if moves else None, "history": [e["text"] for e in moves],
                "info": {k: moves[-1].get(k) for k in ("depth", "score", "book")} if moves else None,
                "delay": row["delay"], "wait": round(wait, 2)}

    def position_at(self, user: dict, duel_id: int, ply: int) -> dict:
        row = self.load(user, duel_id)
        moves = json.loads(row["moves"])
        if not 0 <= ply <= len(moves):
            raise ApiError(404, "So viele Züge hat diese Partie nicht.")
        return {"ply": ply, "total": len(moves), "state": self.state_at(row, ply),
                "last": moves[ply - 1]["move"] if ply else None}

    # ------------------------------------------------------------ Ziehen

    def step(self, user: dict, duel_id: int, ply: object, delay: object = None) -> dict:
        """Der naechste Zug - wenn die Pause um ist. Sonst nur der Stand."""
        row = self.load(user, duel_id)
        if delay is not None:
            if isinstance(delay, bool) or delay not in delays():
                raise ApiError(400, "Ungültiges Tempo.")
            if delay != row["delay"] and row["status"] == "active":
                with self.db.connect() as db:
                    db.execute("UPDATE duels SET delay = ? WHERE id = ?", (delay, duel_id))
                row = self.load(user, duel_id)
        if row["status"] != "active" or ply != row["ply"] or time.time() < row["moved_at"] + row["delay"] - 0.05:
            return self.view(user, duel_id)
        with self._lock:
            if duel_id in self._thinking:
                return {**self.view(user, duel_id), "wait": 1.0, "busy": True}
            self._thinking.add(duel_id)
        try:
            if row["game"]:
                self._variant_move(row)
            else:
                self._chess_move(row)
        except EngineBusy:  # alle Rechenplaetze belegt: Menschen gehen vor
            return {**self.view(user, duel_id), "wait": 2.0, "busy": True}
        except NoCompute:  # kein Worker da: das Duell pausiert, der Pi rechnet nicht
            return {**self.view(user, duel_id), "wait": 8.0, "busy": True, "no_compute": NO_COMPUTE}
        finally:
            with self._lock:
                self._thinking.discard(duel_id)
        return self.view(user, duel_id)

    def _chess_move(self, row) -> None:
        fens, moves, book = json.loads(row["fens"]), json.loads(row["moves"]), json.loads(row["book"])
        fen = fens[-1]
        white_to_move = fen.split()[1] == "w"
        details: dict = {}
        if book:
            uci, book = book[0], book[1:]
            details["book"] = True
        else:
            engine_id = json.loads(row["white" if white_to_move else "black"])["engine"]
            movetime = int(think_seconds() * 1000)
            if engine_id in self.analyst.versions():
                with self.pool.search_slot(patient=False):
                    lines = self.analyst.analyse(fen, movetime, 3, engine_id)["lines"]
                if not lines:
                    raise EngineError("Die Engine hat keinen Zug gefunden.")
                chosen = pick_with_variety(lines, CHESS_VARIETY)
                uci = chosen["moves"][0]
                sign = 1 if white_to_move else -1
                details["depth"] = chosen["depth"]
                details["score"] = {"mate" if chosen["mate"] else "cp": sign * chosen["score"]}
            else:
                self.pool.ensure_verified(engine_id)
                result = self.pool.best_move(fen, movetime, engine_id, patient=False)
                if result["engine_id"] != engine_id:
                    raise EngineError(f"Die Engine {engine_id} ist ausgefallen.")
                uci, details["depth"] = result["move"], result["depth"]
        before = self.movegen.position(fen)
        if uci not in before["legal_uci"]:
            raise EngineError(f"Die Engine wollte einen verbotenen Zug ({uci}).")
        move = before["legal"][before["legal_uci"].index(uci)][:4]
        after = self.movegen.position(fen, uci)
        entry = {"uci": uci, "move": move, "text": Matches._describe(self.chess_definition, before, move), **details}
        fens.append(after["fen"])
        outcome = standard_outcome(after, [position_key(f) for f in fens])
        self._save(row, moves + [entry], fens, book, outcome)

    def _variant_move(self, row) -> None:
        definition, entries = self.definition(row), json.loads(row["moves"])
        white_to_move = len(entries) % 2 == 0
        side = json.loads(row["white" if white_to_move else "black"])
        with self.pool.search_slot(patient=False):
            answer = self.variant_engine.duel_move(
                variants.to_protocol(definition), [e["move"] for e in entries], int(think_seconds() * 1000),
                side["level"], side["rules_only"], VARIANT_VARIETY)
        entry, _, outcome = advance(self.movegen, definition, entries, answer["move"])
        entry["depth"] = answer["depth"]
        entry["score"] = {"cp": answer["score"] if white_to_move else -answer["score"]}
        self._save(row, entries + [entry], [], [], outcome)

    def _save(self, row, moves: list, fens: list, book: list, outcome: tuple | None) -> None:
        if not outcome and len(moves) >= MAX_PLIES:
            outcome = ("", "move_limit")
        winner, reason = outcome or ("", "")
        with self.db.transaction() as db:
            db.execute("UPDATE duels SET moves = ?, fens = ?, book = ?, ply = ?, moved_at = ?, status = ?, "
                       "winner = ?, reason = ? WHERE id = ? AND ply = ? AND status = 'active'",
                       (json.dumps(moves, ensure_ascii=False), json.dumps(fens), json.dumps(book), len(moves),
                        time.time(), "finished" if outcome else "active", winner, reason, row["id"], row["ply"]))

    def stop(self, user: dict, duel_id: int) -> dict:
        self.load(user, duel_id)
        with self.db.connect() as db:
            db.execute("UPDATE duels SET status = 'aborted', reason = 'abort' WHERE id = ? AND status = 'active'",
                       (duel_id,))
        return self.view(user, duel_id)
