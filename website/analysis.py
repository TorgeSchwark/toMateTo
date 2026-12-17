"""Analyse: zu jeder Stellung einer Partie die 3 besten Zuege mit je 2
Folgezuegen - nur fuer Konten, denen der Betreiber das freigeschaltet hat.

Analysieren kann man nur eigene BEENDETE Partien (gegen Menschen oder die
Engine) und eigene Engine-Duelle. Damit sich damit nichts in einer laufenden
Partie gegen Menschen ausrechnen laesst, auch nicht nachgespielt gegen die
Engine, gibt es keine Analyse fuer eine Stellung, die gerade in einer eigenen
laufenden Partie auf dem Brett steht.
"""

from __future__ import annotations

import collections
import json
import os
import threading

import variants
from chess_analyst import ChessAnalyst
from db import Database
from duels import Duels, slim
from engine_pool import EngineError, EnginePool
from errors import ApiError
from matches import Matches
from movegen import Movegen
from variant_engine import VariantEngine, rules_key

SECONDS = 3.0
LINES = 3
CACHE = 300          # so viele Ergebnisse bleiben im Speicher
LISTED = 30
VARIANT_MATE = 100000 - 1000  # darueber: Matt (search.h, kMate)
EXPLORE_SECONDS = 1.5          # Ausprobieren in Raetseln: kurz, es soll sich fluessig anfuehlen
START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


def analysis_seconds() -> float:
    try:
        return float(os.environ.get("TOMATETO_ANALYSIS_SECONDS") or SECONDS)
    except ValueError:
        return SECONDS


def white_score(score: int, mate: bool, turn: str) -> dict:
    """Aus Sicht von Weiss: {"cp": ...} oder {"mate": n} (n < 0: Schwarz setzt matt)."""
    sign = 1 if turn == "w" else -1
    return {"mate" if mate else "cp": sign * score}


def variant_score(score: int, turn: str) -> dict:
    if abs(score) <= VARIANT_MATE:
        return white_score(score, False, turn)
    moves = (100000 - abs(score) + 1) // 2
    return white_score(moves if score > 0 else -moves, True, turn)


class Record:
    """Eine analysierbare Partie, egal woher."""

    def __init__(self, movegen: Movegen, title: str, definition: dict, moves: list, players: dict,
                 winner: str, reason: str, active: bool, fens: list | None = None, standard: bool = False):
        self.movegen, self.title, self.definition = movegen, title, definition
        self.moves = moves  # Eintraege mit "move" (Varianten) oder "uci" (Schach)
        self.players, self.winner, self.reason, self.active = players, winner, reason, active
        self.fens, self.standard = fens, standard  # standard: Schach

    @property
    def total(self) -> int:
        return len(self.moves)

    def check(self, ply: int) -> None:
        if not 0 <= ply <= self.total:
            raise ApiError(404, "So viele Züge hat diese Partie nicht.")

    def history(self, ply: int) -> list:
        return [entry["move"] for entry in self.moves[:ply]]

    def state(self, ply: int) -> dict:
        if self.standard:
            if self.fens:
                return self.movegen.position(self.fens[ply])
            return self.movegen.standard_state(self.history(ply))
        return self.movegen.variant_state(variants.to_protocol(self.definition), self.history(ply))

    def move4(self, ply: int) -> list | None:
        """Der Zug, der zur Stellung nach `ply` Halbzuegen fuehrte."""
        if not ply:
            return None
        entry = self.moves[ply - 1]
        if "move" in entry:
            return entry["move"]
        before = self.movegen.position(self.fens[ply - 1])
        return before["legal"][before["legal_uci"].index(entry["uci"])][:4]

    def texts(self) -> list:
        out = []
        for ply, entry in enumerate(self.moves, 1):
            if "text" in entry:
                out.append(entry["text"])
            else:  # Schachpartien gegen die Engine speichern nur UCI
                before = self.movegen.position(self.fens[ply - 1])
                out.append(Matches._describe(self.definition, before, self.move4(ply)))
        return out


class Analysis:
    def __init__(self, database: Database, movegen: Movegen, pool: EnginePool, analyst: ChessAnalyst,
                 variant_engine: VariantEngine, duels: Duels):
        self.db = database
        self.movegen = movegen
        self.pool = pool
        self.analyst = analyst
        self.variant_engine = variant_engine
        self.duels = duels
        self.chess_definition = variants.standard_chess()
        self._cache: collections.OrderedDict = collections.OrderedDict()
        self._running: set = set()
        self._lock = threading.Lock()

    # ------------------------------------------------------------ Partien

    def games(self, user: dict) -> dict:
        me = user["id"]
        with self.db.connect() as db:
            duels = db.execute("SELECT * FROM duels WHERE user_id = ? AND ply > 0 ORDER BY id DESC LIMIT ?",
                               (me, LISTED)).fetchall()
            matches = db.execute(
                "SELECT matches.*, w.name AS white_name, b.name AS black_name FROM matches "
                "JOIN users w ON w.id = white_id JOIN users b ON b.id = black_id "
                "WHERE (white_id = ? OR black_id = ?) AND status != 'active' AND ply > 0 "
                "ORDER BY last_move DESC LIMIT ?", (me, me, LISTED)).fetchall()
            engine = db.execute("SELECT * FROM engine_games WHERE user_id = ? AND status != 'active' AND ply > 0 "
                                "ORDER BY updated DESC LIMIT ?", (me, LISTED)).fetchall()

        def entry(source, row_id, title, white, black, plies, winner, reason, when):
            return {"source": source, "id": row_id, "title": title, "white": white, "black": black, "ply": plies,
                    "winner": winner, "reason": reason, "when": when}

        out = [entry("match", r["id"], r["game_name"], r["white_name"], r["black_name"], r["ply"], r["winner"],
                     r["reason"], r["last_move"]) for r in matches]
        for r in engine:
            game = json.loads(r["variant"]) if r["variant"] else None
            computer = {"name": r["engine_name"] or r["engine_id"]}
            names = {r["human_color"]: user["name"], ("b" if r["human_color"] == "w" else "w"): computer["name"]}
            out.append(entry("engine", r["id"], game["name"] if game else "Schach", names["w"], names["b"],
                             r["ply"], r["winner"], r["reason"], r["updated"]))
        for r in duels:
            summary = Duels.summary(r)
            out.append(entry("duel", r["id"], summary["title"], summary["white"], summary["black"], r["ply"],
                             r["winner"], r["reason"], r["created"]))
        out.sort(key=lambda item: item["when"], reverse=True)
        return {"games": out}

    def record(self, user: dict, source: str, game_id: int) -> Record:
        me = user["id"]
        if source == "duel":
            row = self.duels.load(user, game_id)
            moves = json.loads(row["moves"])
            return Record(self.movegen, row["title"], self.duels.definition(row), moves,
                          {"w": json.loads(row["white"])["name"], "b": json.loads(row["black"])["name"]},
                          row["winner"], row["reason"], False,
                          json.loads(row["fens"]) if not row["game"] else None, not row["game"])
        with self.db.connect() as db:
            if source == "match":
                row = db.execute("SELECT matches.*, w.name AS white_name, b.name AS black_name FROM matches "
                                 "JOIN users w ON w.id = white_id JOIN users b ON b.id = black_id "
                                 "WHERE matches.id = ? AND (white_id = ? OR black_id = ?)",
                                 (game_id, me, me)).fetchone()
            else:
                row = db.execute("SELECT * FROM engine_games WHERE id = ? AND user_id = ?", (game_id, me)).fetchone()
        if row is None:
            raise ApiError(404, "Diese Partie gibt es nicht.")
        if row["status"] == "active":
            raise ApiError(409, "Laufende Partien kann man nicht analysieren – erst, wenn sie zu Ende sind.")
        if source == "match":
            standard = bool(row["standard"])
            return Record(self.movegen, row["game_name"], json.loads(row["definition"]), json.loads(row["history"]),
                          {"w": row["white_name"], "b": row["black_name"]}, row["winner"], row["reason"], False,
                          None, standard)
        computer = row["engine_name"] or row["engine_id"]
        names = {row["human_color"]: user["name"], ("b" if row["human_color"] == "w" else "w"): computer}
        if row["variant"]:
            game = json.loads(row["variant"])
            return Record(self.movegen, game["name"], game["definition"], json.loads(row["moves"]), names,
                          row["winner"], row["reason"], False)
        return Record(self.movegen, "Schach", self.chess_definition,
                      [{"uci": move} for move in json.loads(row["moves"])], names, row["winner"], row["reason"],
                      False, json.loads(row["fens"]), True)

    def info(self, user: dict, source: str, game_id: int) -> dict:
        record = self.record(user, source, game_id)
        return {"source": source, "id": game_id, "title": record.title, "definition": record.definition,
                "chess": record.standard, "players": record.players, "winner": record.winner,
                "reason": record.reason, "history": record.texts(), "total": record.total}

    def position(self, user: dict, source: str, game_id: int, ply: int) -> dict:
        record = self.record(user, source, game_id)
        record.check(ply)
        return {"ply": ply, "total": record.total, "state": slim(record.state(ply)), "last": record.move4(ply)}

    # ------------------------------------------------------------ Analyse

    def _protect_live(self, user: dict, state: dict) -> None:
        """Keine Analyse fuer eine Stellung aus einer laufenden Partie gegen
        Menschen (ab dem zweiten Zug)."""
        def board(s):
            return [c[:2] if c else None for c in s["cells"]], s["turn"]

        with self.db.connect() as db:
            rows = db.execute("SELECT * FROM matches WHERE status = 'active' AND ply >= 2 AND "
                              "(white_id = ? OR black_id = ?)", (user["id"], user["id"])).fetchall()
        wanted = board(state)
        for row in rows:
            if row["standard"]:
                current = self.movegen.position(row["fen"])
            else:
                current = self.movegen.variant_state(variants.to_protocol(json.loads(row["definition"])),
                                                     [e["move"] for e in json.loads(row["history"])])
            if board(current) == wanted:
                raise ApiError(409, "Diese Stellung steht gerade in einer deiner laufenden Partien gegen Menschen – "
                                    "dafür gibt es keine Analyse.")

    def _cached(self, key: tuple) -> dict | None:
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        return None

    def _remember(self, key: tuple, value: dict) -> None:
        with self._lock:
            self._cache[key] = value
            while len(self._cache) > CACHE:
                self._cache.popitem(last=False)

    def analyse(self, user: dict, source: str, game_id: int, ply: int) -> dict:
        record = self.record(user, source, game_id)
        record.check(ply)
        state = record.state(ply)
        self._protect_live(user, state)
        if state["status"] != "ongoing":
            return {"ply": ply, "lines": [], "over": state["status"], "engine": ""}
        movetime = int(analysis_seconds() * 1000)
        if record.standard:
            version = self.analyst.default_version()
            key = ("chess", version, state["fen"], movetime)
        else:
            protocol = variants.to_protocol(record.definition)
            net, _ = self.variant_engine.net_for(protocol)
            key = ("variant", rules_key(protocol), str(net), self.variant_engine._stamp(net),
                   json.dumps(record.history(ply)), movetime)
        result = self._cached(key)
        if result is None:
            with self._lock:
                if user["id"] in self._running:
                    raise ApiError(429, "Deine letzte Analyse rechnet noch.")
                self._running.add(user["id"])
            try:
                with self.pool.search_slot():
                    result = self._chess(state, movetime) if record.standard else \
                        self._variant(record, ply, state, movetime)
                self._remember(key, result)
            finally:
                with self._lock:
                    self._running.discard(user["id"])
        return {"ply": ply, "over": "", **result, "played": self._played(record, ply, result["lines"])}

    # ------------------------------------------------------------ Ausprobieren in Raetseln

    def explore(self, user: dict, spot: dict) -> dict:
        """`spot` von Puzzles.explore: Bewertung und beste Fortsetzung der Stellung, dazu die Bewertung der
        Ausgangsstellung (was mit dem richtigen Zug drin war). Ohne Engine bleibt beides leer."""
        definition, state = spot["definition"], spot["state"]
        result = {"state": state, "last": spot["history"][-1] if spot["history"] else None, "score": None,
                  "reply": None, "best": None}
        with self._lock:
            if user["id"] in self._running:
                raise ApiError(429, "Deine letzte Analyse rechnet noch.")
            self._running.add(user["id"])
        try:
            best = self._judge(definition, spot["base"], spot["base_state"])
            if best:
                result["best"] = best["score"]
            if state["status"] == "ongoing":
                found = self._judge(definition, spot["history"], state)
                if found:
                    result["score"] = found["score"]
                    result["reply"] = {"move": found["move"]}
        finally:
            with self._lock:
                self._running.discard(user["id"])
        return result

    def _judge(self, definition: dict, history: list, state: dict) -> dict | None:
        """{"score": aus Sicht von Weiss, "move": bester Zug} oder None (Partie zu Ende, keine Engine)."""
        if state["status"] != "ongoing":
            return None
        protocol = variants.to_protocol(definition)
        movetime = int(min(analysis_seconds(), EXPLORE_SECONDS) * 1000)
        key = ("explore", rules_key(protocol), json.dumps(history), movetime)
        found = self._cached(key)
        if found is not None:
            return found
        standard = protocol == variants.to_protocol(self.chess_definition)
        try:
            with self.pool.search_slot():
                found = (self._judge_chess(history, state, movetime) if standard else None) or \
                    self._judge_variant(protocol, history, state, movetime)
        except EngineError:
            return None
        if found:
            self._remember(key, found)
        return found

    def _judge_chess(self, history: list, state: dict, movetime: int) -> dict | None:
        """Schach rechnet die starke Schach-Engine (braucht die Stellung als FEN, also nachgespielt)."""
        if self.analyst.default_version() is None:
            return None
        position = self.movegen.position(START_FEN)
        for move in history:
            index = next((i for i, legal in enumerate(position["legal"]) if legal[:4] == move), None)
            if index is None:
                return None
            position = self.movegen.position(position["fen"], position["legal_uci"][index])
        lines = self.analyst.analyse(position["fen"], movetime, 1)["lines"]
        if not lines or not lines[0]["moves"] or lines[0]["moves"][0] not in position["legal_uci"]:
            return None
        move = position["legal"][position["legal_uci"].index(lines[0]["moves"][0])][:4]
        return {"score": white_score(lines[0]["score"], lines[0]["mate"], state["turn"]), "move": move}

    def _judge_variant(self, protocol: str, history: list, state: dict, movetime: int) -> dict | None:
        lines = self.variant_engine.analyse(protocol, history, movetime, 1)["lines"]
        if not lines or not any(legal[:4] == lines[0]["moves"][0] for legal in state["legal"]):
            return None
        return {"score": variant_score(lines[0]["score"], state["turn"]), "move": lines[0]["moves"][0]}

    def _chess(self, state: dict, movetime: int) -> dict:
        answer = self.analyst.analyse(state["fen"], movetime, LINES)
        lines = []
        for line in answer["lines"]:
            steps, fen = [], state["fen"]
            for uci in line["moves"]:
                before = self.movegen.position(fen)
                if uci not in before["legal_uci"]:
                    break
                move = before["legal"][before["legal_uci"].index(uci)][:4]
                after = self.movegen.position(fen, uci)
                steps.append({"move": move, "text": Matches._describe(self.chess_definition, before, move),
                              "state": slim(after)})
                fen = after["fen"]
            if steps:
                lines.append({"score": white_score(line["score"], line["mate"], state["turn"]),
                              "depth": line["depth"], "steps": steps})
        return {"lines": lines, "engine": answer["engine_name"]}

    def _variant(self, record: Record, ply: int, state: dict, movetime: int) -> dict:
        protocol = variants.to_protocol(record.definition)
        history = record.history(ply)
        answer = self.variant_engine.analyse(protocol, history, movetime, LINES)
        lines = []
        for line in answer["lines"]:
            steps, played, before = [], list(history), state
            for move in line["moves"]:
                if not any(legal[:4] == move for legal in before["legal"]):
                    break
                text = Matches._describe(record.definition, before, move)
                played.append(move)
                before = self.movegen.variant_state(protocol, played)
                steps.append({"move": move, "text": text, "state": slim(before)})
            if steps:
                lines.append({"score": variant_score(line["score"], state["turn"]), "depth": line["depth"],
                              "steps": steps})
        return {"lines": lines, "engine": answer["engine"]["label"]}

    @staticmethod
    def _played(record: Record, ply: int, lines: list) -> dict | None:
        """Der in der Partie gespielte Zug und sein Platz unter den besten."""
        if ply >= record.total:
            return None
        move = record.move4(ply + 1)
        rank = next((i + 1 for i, line in enumerate(lines) if line["steps"][0]["move"] == move), None)
        return {"ply": ply + 1, "rank": rank}
