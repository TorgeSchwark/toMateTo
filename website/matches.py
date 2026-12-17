"""Mensch gegen Mensch: Einladungen, Zuege, Ergebnis und Elo.

Der Server ist Schiedsrichter: jeder Zug wird mit dem Zuggenerator geprueft,
und die Wertung passiert genau einmal, in derselben Transaktion, die die
Partie beendet.
"""

from __future__ import annotations

import json
import random
import time

import variants
from db import Database
from errors import ApiError
from movegen import START_FEN, Movegen
from rules import opposite, position_key, rating_change, standard_outcome, variant_outcome
from storage import Storage

INVITE_SECONDS = 7 * 24 * 3600
SLOW_INVITE_SECONDS = 30 * 24 * 3600   # Fernschach: die Einladung bleibt einen Monat offen
SLOW_CLAIM_SECONDS = 60 * 24 * 3600    # ... und eine liegengebliebene Partie laesst sich nach zwei Monaten beanspruchen
MAX_SLOW_OPEN = 5                      # offene Fernschach-Einladungen je Konto
MAX_SLOW_ACTIVE = 25                   # laufende Fernschach-Partien je Konto
CLAIM_AFTER_SECONDS = 3 * 24 * 3600
# Grenzen fuer Partien zwischen Menschen. Gemessen auf dem Pi 5 (29.11.) mit
# dem Server auf nur einem Kern: 100 Partien belegen ihn zu 43 % (95 % der
# Antworten in 16 ms), 200 zu 84 %. Als laufend zaehlt eine Partie nur mit
# einem Zug in den letzten LIVE_SECONDS: Liegengebliebene kosten fast nichts und
# sollen keinen Platz blockieren (sie laufen trotzdem weiter).
MAX_LIVE_MATCHES = 100
LIVE_PER_PLAYER = 5         # sonst koennten zwei Konten alle Plaetze belegen
LIVE_SECONDS = 30 * 60


class Matches:
    def __init__(self, database: Database, storage: Storage, movegen: Movegen,
                 claim_after: int = CLAIM_AFTER_SECONDS, max_live: int = MAX_LIVE_MATCHES,
                 per_player: int = LIVE_PER_PLAYER):
        self.db = database
        self.storage = storage
        self.movegen = movegen
        self.claim_after = claim_after
        self.max_live = max_live
        self.per_player = per_player

    @staticmethod
    def _live(db, now: int, user_id: int | None = None) -> int:
        query = "SELECT COUNT(*) FROM matches WHERE status = 'active' AND last_move > ?"
        values = [now - LIVE_SECONDS]
        if user_id is not None:
            query += " AND (white_id = ? OR black_id = ?)"
            values += [user_id, user_id]
        return db.execute(query, values).fetchone()[0]

    def slots(self) -> dict:
        with self.db.connect() as db:
            return {"running": self._live(db, int(time.time())), "max": self.max_live}

    # ------------------------------------------------------------ Einladungen

    def invite(self, user: dict, to_id: object, variant_id: object, color: object, slow: object = False,
               friendly: object = False, chess960: object = False, blind: object = False) -> dict:
        """friendly: Freundschaftsspiel - zaehlt nicht fuer die Elo. chess960: gemischte
        Grundaufstellung (wird beim Annehmen ausgelost). blind: beide spielen im Blind-Modus."""
        slow = 1 if slow is True else 0
        friendly = 1 if friendly is True else 0
        chess960 = 1 if chess960 is True else 0
        blind = 1 if blind is True else 0
        if type(to_id) is not int or type(variant_id) is not int:
            raise ApiError(400, "Bitte Mitspieler und Spiel wählen.")
        if to_id == user["id"]:
            raise ApiError(400, "Dich selbst kannst du nicht einladen.")
        if color not in ("w", "b", "r"):
            raise ApiError(400, "Ungültige Farbe.")
        variant = self.storage.get_variant(variant_id)
        if variant is None:
            raise ApiError(404, "Dieses Spiel gibt es nicht (mehr).")
        definition = json.dumps(variant["definition"], ensure_ascii=False)
        now = int(time.time())
        with self.db.transaction() as db:
            self._expire_invites(db, now)
            if not db.execute("SELECT 1 FROM users WHERE id = ? AND deleted = 0 AND blocked = 0",
                              (to_id,)).fetchone():
                raise ApiError(404, "Diesen Mitspieler gibt es nicht.")
            # Immer nur eine eigene Anfrage gleichzeitig (Pruefen und Anlegen
            # in derselben Transaktion, also auch bei gleichzeitigen Klicks).
            waiting = db.execute("SELECT users.name FROM invites JOIN users ON users.id = to_id "
                                 "WHERE from_id = ? AND status = 'pending' AND slow = ?",
                                 (user["id"], slow)).fetchone() if not slow else None
            if waiting:
                raise ApiError(409, f"Du hast schon eine offene Anfrage an {waiting['name']}. Warte auf die "
                                    "Antwort oder zieh sie zurück.")
            if slow:
                open_slow = db.execute("SELECT COUNT(*) FROM invites WHERE from_id = ? AND status = 'pending' "
                                       "AND slow = 1", (user["id"],)).fetchone()[0]
                if open_slow >= MAX_SLOW_OPEN:
                    raise ApiError(409, "Du hast schon 5 offene Fernschach-Anfragen. Warte auf Antworten oder zieh "
                                        "welche zurück.")
                if db.execute("SELECT 1 FROM invites WHERE from_id = ? AND to_id = ? AND variant_id = ? AND "
                              "status = 'pending' AND slow = 1", (user["id"], to_id, variant_id)).fetchone():
                    raise ApiError(409, "Diese Anfrage hast du schon geschickt.")
            cursor = db.execute(
                "INSERT INTO invites (from_id, to_id, variant_id, game_name, definition, standard, from_color, "
                "created, slow, friendly, chess960, blind) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user["id"], to_id, variant_id, variant["definition"]["name"], definition,
                 int(variant["builtin"]), color, now, slow, friendly, chess960, blind))
            return {"id": cursor.lastrowid}

    @staticmethod
    def _expire_invites(db, now: int) -> None:
        db.execute("UPDATE invites SET status = 'expired' WHERE status = 'pending' AND "
                   "created < ? - CASE slow WHEN 1 THEN ? ELSE ? END", (now, SLOW_INVITE_SECONDS, INVITE_SECONDS))

    def answer(self, user: dict, invite_id: int, action: str) -> dict:
        """action: accept, decline (Eingeladener) oder cancel (Einladender)."""
        now = int(time.time())
        with self.db.transaction() as db:
            self._expire_invites(db, now)
            invite = db.execute("SELECT * FROM invites WHERE id = ?", (invite_id,)).fetchone()
            owner = "from_id" if action == "cancel" else "to_id"
            if invite is None or invite[owner] != user["id"]:
                raise ApiError(404, "Diese Einladung gibt es nicht.")
            if invite["status"] != "pending":
                raise ApiError(409, "Diese Einladung ist nicht mehr offen.")
            if action != "accept":
                db.execute("UPDATE invites SET status = ? WHERE id = ?",
                           ("cancelled" if action == "cancel" else "declined", invite_id))
                return {"ok": True}
            match_id = self.create_match(db, invite["from_id"], invite["to_id"], invite["from_color"],
                                         invite["game_name"], invite["definition"], bool(invite["standard"]),
                                         bool(invite["slow"]), now, invite["variant_id"],
                                         friendly=bool(invite["friendly"]), chess960=bool(invite["chess960"]),
                                         blind=bool(invite["blind"]))
            db.execute("UPDATE invites SET status = 'accepted', match_id = ? WHERE id = ?", (match_id, invite_id))
            return {"match_id": match_id}

    def create_match(self, db, from_id: int, to_id: int, from_color: str, game_name: str, definition: str,
                     standard: bool, slow: bool, now: int, variant_id: int | None = None,
                     friendly: bool = False, chess960: bool = False, blind: bool = False) -> int:
        """Legt die Partie an (in der Transaktion des Aufrufers). Gezaehlt wird dort:
        auch gleichzeitige Zusagen kommen nicht ueber die Grenze."""
        if slow:
            for who, text in ((to_id, "Du hast schon 25 laufende Fernschach-Partien."),
                              (from_id, "Dein Gegenüber hat schon 25 laufende Fernschach-Partien.")):
                active = db.execute("SELECT COUNT(*) FROM matches WHERE status = 'active' AND slow = 1 AND "
                                    "(white_id = ? OR black_id = ?)", (who, who)).fetchone()[0]
                if active >= MAX_SLOW_ACTIVE:
                    raise ApiError(409, text)
        else:
            running = self._live(db, now)
            if running >= self.max_live:
                raise ApiError(409, f"Gerade laufen schon {running} von {self.max_live} Partien zwischen "
                                    "Spielern. Bitte versuch es in ein paar Minuten noch einmal.")
            if self._live(db, now, to_id) >= self.per_player:
                raise ApiError(409, f"Du hast schon {self.per_player} laufende Partien gegen Menschen. "
                                    "Beende erst eine davon.")
            if self._live(db, now, from_id) >= self.per_player:
                raise ApiError(409, f"Dein Gegenüber hat schon {self.per_player} laufende Partien. "
                                    "Versuch es später noch einmal.")
        if from_color == "r":
            from_color = random.SystemRandom().choice("wb")
        white, black = from_id, to_id
        if from_color == "b":
            white, black = black, white
        if chess960:
            # die Partie bekommt ihre eigene, gemischte Regel-Kopie und laeuft wie jedes eigene Spiel
            definition = json.dumps(variants.chess960(json.loads(definition), self.movegen), ensure_ascii=False)
            standard = False
        fen = START_FEN if standard else ""
        positions = [position_key(START_FEN)] if standard else []
        return db.execute(
            "INSERT INTO matches (white_id, black_id, game_name, definition, standard, fen, positions, "
            "created, last_move, slow, variant_id, friendly, chess960, blind) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (white, black, game_name, definition, int(standard), fen, json.dumps(positions), now, now,
             int(slow), variant_id, int(friendly), int(chess960), int(blind))).lastrowid

    # ------------------------------------------------------------ Uebersicht

    def counts(self, user_id: int) -> dict:
        with self.db.connect() as db:
            invites = db.execute(
                "SELECT COUNT(*) FROM invites WHERE to_id = ? AND status = 'pending' AND "
                "created >= ? - CASE slow WHEN 1 THEN ? ELSE ? END",
                (user_id, int(time.time()), SLOW_INVITE_SECONDS, INVITE_SECONDS)).fetchone()[0]
            my_turn = db.execute(
                "SELECT COUNT(*) FROM matches WHERE status = 'active' AND "
                "((white_id = ? AND turn = 'w') OR (black_id = ? AND turn = 'b'))", (user_id, user_id)).fetchone()[0]
        return {"invites": invites, "my_turn": my_turn}

    def newest_invite(self, user_id: int) -> dict | None:
        """Die neueste offene Einladung an dieses Konto - fuer die Meldung oben auf jeder Seite."""
        now = int(time.time())
        with self.db.connect() as db:
            row = db.execute(
                "SELECT invites.id, invites.game_name, invites.slow, invites.friendly, invites.chess960, "
                "invites.blind, users.name FROM invites "
                "JOIN users ON users.id = from_id WHERE to_id = ? AND status = 'pending' AND "
                "invites.created >= ? - CASE invites.slow WHEN 1 THEN ? ELSE ? END ORDER BY invites.id DESC LIMIT 1",
                (user_id, now, SLOW_INVITE_SECONDS, INVITE_SECONDS)).fetchone()
        return {"id": row["id"], "game": row["game_name"], "from": row["name"], "slow": bool(row["slow"]),
                "friendly": bool(row["friendly"]), "chess960": bool(row["chess960"]),
                "blind": bool(row["blind"])} if row else None

    def overview(self, user: dict) -> dict:
        me = user["id"]
        with self.db.connect() as db:
            invites = db.execute(
                "SELECT invites.*, a.name AS from_name, a.rating AS from_rating, b.name AS to_name, "
                "b.rating AS to_rating FROM invites JOIN users a ON a.id = from_id JOIN users b ON b.id = to_id "
                "WHERE status = 'pending' AND invites.created >= ? - CASE invites.slow WHEN 1 THEN ? ELSE ? END "
                "AND (from_id = ? OR to_id = ?) ORDER BY invites.created DESC",
                (int(time.time()), SLOW_INVITE_SECONDS, INVITE_SECONDS, me, me)).fetchall()
            base = ("SELECT matches.*, w.name AS white_name, w.rating AS white_now, b.name AS black_name, "
                    "b.rating AS black_now FROM matches JOIN users w ON w.id = white_id "
                    "JOIN users b ON b.id = black_id WHERE (white_id = ? OR black_id = ?) ")
            active = db.execute(base + "AND status = 'active' ORDER BY last_move DESC", (me, me)).fetchall()
            ended = db.execute(base + "AND status != 'active' ORDER BY last_move DESC LIMIT 20",
                               (me, me)).fetchall()

        def invite_row(row, mine_outgoing):
            return {"id": row["id"], "game": row["game_name"], "variant_id": row["variant_id"],
                    "created": row["created"], "from_color": row["from_color"], "slow": bool(row["slow"]),
                    "friendly": bool(row["friendly"]), "chess960": bool(row["chess960"]), "blind": bool(row["blind"]),
                    "name": row["to_name"] if mine_outgoing else row["from_name"],
                    "rating": row["to_rating"] if mine_outgoing else row["from_rating"]}

        def match_row(row):
            color = "w" if row["white_id"] == me else "b"
            return {"id": row["id"], "game": row["game_name"], "color": color,
                    "opponent": row["black_name"] if color == "w" else row["white_name"],
                    "opponent_rating": row["black_now"] if color == "w" else row["white_now"],
                    "my_turn": row["status"] == "active" and row["turn"] == color, "status": row["status"],
                    "slow": bool(row["slow"]), "friendly": bool(row["friendly"]),
                    "chess960": bool(row["chess960"]), "blind": bool(row["blind"]),
                    "winner": row["winner"], "reason": row["reason"], "ply": row["ply"],
                    "delta": row["white_delta"] if color == "w" else -row["white_delta"],
                    "last_move": row["last_move"]}

        return {"incoming": [invite_row(r, False) for r in invites if r["to_id"] == me],
                "outgoing": [invite_row(r, True) for r in invites if r["from_id"] == me],
                "active": [match_row(r) for r in active], "ended": [match_row(r) for r in ended]}

    # ------------------------------------------------------------ eine Partie

    def _load(self, user: dict, match_id: int, db=None) -> tuple:
        """(Zeile, eigene Farbe). Fremde Partien sieht man nicht."""
        def query(connection):
            return connection.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()

        if db is None:
            with self.db.connect() as connection:
                row = query(connection)
        else:
            row = query(db)
        if row is None or user["id"] not in (row["white_id"], row["black_id"]):
            raise ApiError(404, "Diese Partie gibt es nicht.")
        return row, "w" if row["white_id"] == user["id"] else "b"

    def _rules_state(self, row, history: list) -> dict:
        """Zustand des Zuggenerators nach `history` (fuer Standardschach zaehlt
        die gespeicherte FEN)."""
        if row["standard"]:
            return self.movegen.position(row["fen"])
        protocol = variants.protocol_of(row["definition"])
        return self.movegen.variant_state(protocol, [entry["move"] for entry in history])

    def position_at(self, user: dict, match_id: int, ply: int) -> dict:
        """Nur zum Ansehen: die Stellung nach `ply` Halbzuegen."""
        row, _ = self._load(user, match_id)
        history = json.loads(row["history"])
        if not 0 <= ply <= len(history):
            raise ApiError(404, "So viele Züge hat diese Partie nicht.")
        moves = [entry["move"] for entry in history[:ply]]
        if row["standard"]:
            state = self.movegen.standard_state(moves)
        else:
            state = self.movegen.variant_state(variants.protocol_of(row["definition"]), moves)
        state.pop("ok", None)
        state["legal"], state["reach"] = [], []
        return {"ply": ply, "total": len(history), "state": state, "last": moves[-1] if moves else None}

    def view(self, user: dict, match_id: int, known_version: str = "") -> dict:
        row, color = self._load(user, match_id)
        with self.db.connect() as db:
            players = {r["id"]: r for r in db.execute(
                "SELECT id, name, rating, last_seen FROM users WHERE id IN (?, ?)",
                (row["white_id"], row["black_id"]))}
        opponent = players[row["black_id"] if color == "w" else row["white_id"]]
        live = {"version": row["version"], "opponent_online": opponent["last_seen"] >= time.time() - 120,
                "idle_seconds": max(0, int(time.time()) - row["last_move"]),
                "claim_after": SLOW_CLAIM_SECONDS if row["slow"] else self.claim_after, "slow": bool(row["slow"]),
                "friendly": bool(row["friendly"]), "chess960": bool(row["chess960"]), "blind": bool(row["blind"])}
        if known_version == str(row["version"]):
            return {"unchanged": True, **live}
        history = json.loads(row["history"])
        state = self._rules_state(row, history)
        state.pop("ok", None)
        if row["status"] != "active":
            state["legal"], state["reach"] = [], []
        with self.db.connect() as db:
            invite = db.execute("SELECT variant_id FROM invites WHERE match_id = ?", (row["id"],)).fetchone()
        return {
            "variant_id": row["variant_id"] or (invite["variant_id"] if invite else None),
            **live, "id": row["id"], "game": row["game_name"], "definition": json.loads(row["definition"]),
            "state": state, "color": color, "status": row["status"], "winner": row["winner"],
            "reason": row["reason"], "ply": row["ply"], "draw_offer": row["draw_offer"],
            "history": [entry["text"] for entry in history],
            "last": history[-1]["move"] if history else None,
            "white": {"name": players[row["white_id"]]["name"], "id": row["white_id"],
                      "rating": row["white_rating"] if row["status"] == "finished" else
                      players[row["white_id"]]["rating"]},
            "black": {"name": players[row["black_id"]]["name"], "id": row["black_id"],
                      "rating": row["black_rating"] if row["status"] == "finished" else
                      players[row["black_id"]]["rating"]},
            "white_delta": row["white_delta"],
        }

    @staticmethod
    def _describe(definition: dict, state: dict, move: list) -> str:
        width = definition["width"]

        def square(index):
            return chr(ord("a") + index % width) + str(index // width + 1)

        source, target, promotion, kind = move
        piece = definition["pieces"][state["cells"][source][0]]
        if kind == 4:  # Evolution: kein Zug, die Figur wird auf ihrem Feld eine andere
            return f"{piece['name']} {square(source)} ⇒ {definition['pieces'][promotion]['name']}"
        victim = None if kind == 3 else state["cells"][target]  # Rochade: dort steht der Partner
        capture = victim is not None or kind == 2
        text = f"{piece['name']} {square(source)}{'×' if capture else '–'}{square(target)}"
        if victim is not None and victim[1] == state["cells"][source][1]:
            text += " (eigene Figur)"
        if kind == 3:
            text += " (Rochade)"
        if kind == 2:
            text += " e.p."
        if promotion >= 0:
            # Bauernumwandlung "=", Verwandlung (erweiterte Regeln) "→"
            last_rank = definition["height"] - 1 if state["cells"][source][1] == 0 else 0
            promoted = piece["pawn"] and piece["promotion"] and target // width == last_rank
            text += f" {'=' if promoted else '→'} {definition['pieces'][promotion]['name']}"
        return text

    def move(self, user: dict, match_id: int, move: object, ply: object) -> dict:
        row, color = self._load(user, match_id)
        self._require_active(row)
        if ply != row["ply"]:
            raise ApiError(409, "Das Brett hat sich inzwischen geändert.")
        if row["turn"] != color:
            raise ApiError(409, "Du bist nicht am Zug.")
        if not isinstance(move, list) or len(move) != 4 or not all(type(n) is int for n in move):
            raise ApiError(400, "Ungültiger Zug.")
        history = json.loads(row["history"])
        before = self._rules_state(row, history)
        index = next((i for i, legal in enumerate(before["legal"]) if legal[:4] == move), None)
        if index is None:
            raise ApiError(400, "Dieser Zug ist nicht erlaubt.")
        definition = json.loads(row["definition"])
        history.append({"move": move, "text": self._describe(definition, before, move)})
        positions = json.loads(row["positions"])
        if row["standard"]:
            uci = before["legal_uci"][index]
            history[-1]["uci"] = uci
            after = self.movegen.position(row["fen"], uci)
            positions.append(position_key(after["fen"]))
            outcome = standard_outcome(after, positions)
            fen = after["fen"]
        else:
            after = self._rules_state(row, history)
            outcome = variant_outcome(after, len(history))
            fen = ""
        now = int(time.time())
        with self.db.transaction() as db:
            current, _ = self._load(user, match_id, db)
            if current["version"] != row["version"]:
                raise ApiError(409, "Das Brett hat sich inzwischen geändert.")
            # Wer zieht, lehnt ein Remisangebot des Gegners damit ab.
            offer = current["draw_offer"] if current["draw_offer"] == color else ""
            db.execute("UPDATE matches SET history = ?, positions = ?, fen = ?, turn = ?, ply = ply + 1, "
                       "version = version + 1, last_move = ?, draw_offer = ? WHERE id = ?",
                       (json.dumps(history, ensure_ascii=False), json.dumps(positions), fen, after["turn"], now,
                        offer, match_id))
            if outcome:
                self._finish(db, match_id, *outcome)
        return self.view(user, match_id)

    @staticmethod
    def _require_active(row) -> None:
        if row["status"] != "active":
            raise ApiError(409, "Die Partie ist schon zu Ende.")

    @staticmethod
    def _finish(db, match_id: int, winner: str, reason: str) -> None:
        """Beendet die Partie und wertet sie - nur innerhalb einer Transaktion."""
        row = db.execute("SELECT * FROM matches WHERE id = ? AND status = 'active'", (match_id,)).fetchone()
        if row is None:
            return
        players = {r["id"]: r for r in db.execute(
            "SELECT id, rating, guest FROM users WHERE id IN (?, ?)", (row["white_id"], row["black_id"]))}
        white, black = players[row["white_id"]]["rating"], players[row["black_id"]]["rating"]
        score = {"w": 1.0, "b": 0.0}.get(winner, 0.5)
        # Mit einem Gast gibt es keine Wertung: Gaeste lassen sich beliebig neu anlegen
        # ... und ein Freundschaftsspiel zaehlt ausdruecklich nicht
        rated = not any(player["guest"] for player in players.values()) and not row["friendly"]
        delta = rating_change(white, black, score) if rated else 0
        for user_id, change, color in ((row["white_id"], delta, "w"), (row["black_id"], -delta, "b")):
            if not rated:
                break
            column = "draws" if not winner else "wins" if winner == color else "losses"
            db.execute(f"UPDATE users SET rating = rating + ?, {column} = {column} + 1 WHERE id = ?",
                       (change, user_id))
        db.execute("UPDATE matches SET status = 'finished', winner = ?, reason = ?, draw_offer = '', "
                   "white_rating = ?, black_rating = ?, white_delta = ?, version = version + 1, last_move = ? "
                   "WHERE id = ?", (winner, reason, white, black, delta, int(time.time()), match_id))

    def action(self, user: dict, match_id: int, what: str, detail: object = None) -> dict:
        """resign, abort, claim oder draw (detail: offer, accept, decline)."""
        with self.db.transaction() as db:
            row, color = self._load(user, match_id, db)
            self._require_active(row)
            if what == "resign":
                if row["ply"] < 2:
                    raise ApiError(409, "Vor dem zweiten Zug bitte „Abbrechen“ – das zählt nicht.")
                self._finish(db, match_id, opposite(color), "resign")
            elif what == "abort":
                if row["ply"] >= 2:
                    raise ApiError(409, "Abbrechen geht nur, bevor beide gezogen haben.")
                db.execute("UPDATE matches SET status = 'aborted', reason = 'abort', version = version + 1, "
                           "last_move = ? WHERE id = ?", (int(time.time()), match_id))
            elif what == "claim":
                waited = SLOW_CLAIM_SECONDS if row["slow"] else self.claim_after
                if row["ply"] < 2 or row["turn"] == color or time.time() - row["last_move"] < waited:
                    raise ApiError(409, "Einen Sieg wegen Zeit kannst du noch nicht beanspruchen.")
                self._finish(db, match_id, color, "timeout")
            elif what == "draw":
                self._draw(db, row, color, detail)
            else:
                raise ApiError(404, "Unbekannte Aktion.")
        return self.view(user, match_id)

    def _draw(self, db, row, color: str, detail: object) -> None:
        offered_by_opponent = row["draw_offer"] == opposite(color)
        if detail == "accept" or (detail == "offer" and offered_by_opponent):
            if not offered_by_opponent:
                raise ApiError(409, "Es liegt kein Remisangebot vor.")
            if row["ply"] < 2:
                raise ApiError(409, "Remis geht erst, nachdem beide gezogen haben.")
            self._finish(db, row["id"], "", "agreement")
            return
        if detail == "offer":
            if row["ply"] < 2:
                raise ApiError(409, "Remis geht erst, nachdem beide gezogen haben.")
            offer = color
        elif detail == "decline":
            if not offered_by_opponent:
                raise ApiError(409, "Es liegt kein Remisangebot vor.")
            offer = ""
        else:
            raise ApiError(400, "Ungültige Aktion.")
        db.execute("UPDATE matches SET draw_offer = ?, version = version + 1 WHERE id = ?", (offer, row["id"]))
