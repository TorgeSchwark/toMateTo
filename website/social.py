"""Freunde, Nachrichten und die Spielsuche.

Freundschaften und Nachrichten stehen in der Datenbank. Die Spielsuche lebt
nur im Speicher: wer sucht, meldet sich alle paar Sekunden, und wer sich nicht
mehr meldet, ist aus der Liste. Nach SEEK_FALLBACK Sekunden ohne Gegner schlaegt
der Server vor, gegen die Engine zu spielen.
"""

from __future__ import annotations

import json
import threading
import time

from db import Database
from errors import ApiError
from matches import Matches
from storage import Storage

ONLINE_SECONDS = 120
MAX_MESSAGE = 500
THREAD_LIMIT = 100
MAX_FRIENDS = 200
MAX_OPEN_REQUESTS = 30
SEEK_FALLBACK = 10          # Sekunden, dann gibt es den Vorschlag "gegen die Engine"
SEEK_ALIVE = 25             # so lange ohne Meldung bleibt eine Suche stehen
SEEK_CLOSE = 250            # so nah muessen die Elo-Zahlen anfangs sein ...
SEEK_CLOSE_SECONDS = 4      # ... aber nur so lange, danach passt jeder


class Social:
    def __init__(self, database: Database, storage: Storage, matches: Matches):
        self.db = database
        self.storage = storage
        self.matches = matches
        self._seeks: dict = {}
        self._matched: dict = {}   # Konto -> Partie, damit auch der zuerst Wartende sie erfaehrt
        self._lock = threading.Lock()

    # ------------------------------------------------------------ Freunde

    @staticmethod
    def _are_friends(db, a: int, b: int) -> bool:
        return db.execute("SELECT 1 FROM friendships WHERE status = 'accepted' AND "
                          "((a_id = ? AND b_id = ?) OR (a_id = ? AND b_id = ?))", (a, b, b, a)).fetchone() is not None

    def friends(self, user: dict) -> dict:
        me = user["id"]
        online_since = time.time() - ONLINE_SECONDS
        with self.db.connect() as db:
            rows = db.execute(
                "SELECT f.a_id, f.b_id, f.status, f.created, u.id AS uid, u.name, u.rating, u.guest, u.last_seen "
                "FROM friendships f JOIN users u ON u.id = CASE WHEN f.a_id = ? THEN f.b_id ELSE f.a_id END "
                "WHERE (f.a_id = ? OR f.b_id = ?) AND u.deleted = 0 AND u.blocked = 0 ORDER BY u.name_key",
                (me, me, me)).fetchall()
            unread = {r["from_id"]: r["n"] for r in db.execute(
                "SELECT from_id, COUNT(*) AS n FROM messages WHERE to_id = ? AND seen = 0 GROUP BY from_id", (me,))}

        def person(row):
            return {"id": row["uid"], "name": row["name"], "rating": row["rating"], "guest": bool(row["guest"]),
                    "online": row["last_seen"] >= online_since, "unread": unread.get(row["uid"], 0)}

        return {"friends": [person(r) for r in rows if r["status"] == "accepted"],
                "incoming": [person(r) for r in rows if r["status"] == "pending" and r["b_id"] == me],
                "outgoing": [person(r) for r in rows if r["status"] == "pending" and r["a_id"] == me]}

    def request_friend(self, user: dict, other: object) -> dict:
        if type(other) is not int or other == user["id"]:
            raise ApiError(400, "Bitte einen anderen Spieler wählen.")
        me = user["id"]
        with self.db.transaction() as db:
            target = db.execute("SELECT guest FROM users WHERE id = ? AND deleted = 0 AND blocked = 0",
                                (other,)).fetchone()
            if target is None:
                raise ApiError(404, "Diesen Spieler gibt es nicht.")
            existing = db.execute("SELECT * FROM friendships WHERE (a_id = ? AND b_id = ?) OR (a_id = ? AND b_id = ?)",
                                  (me, other, other, me)).fetchone()
            if existing and existing["status"] == "accepted":
                raise ApiError(409, "Ihr seid schon befreundet.")
            if existing and existing["a_id"] == other:   # er hat zuerst gefragt: dann ist es eine Zusage
                db.execute("UPDATE friendships SET status = 'accepted' WHERE a_id = ? AND b_id = ?", (other, me))
                return {"status": "accepted"}
            if existing:
                raise ApiError(409, "Die Anfrage ist schon unterwegs.")
            open_requests = db.execute("SELECT COUNT(*) FROM friendships WHERE a_id = ? AND status = 'pending'",
                                       (me,)).fetchone()[0]
            friends = db.execute("SELECT COUNT(*) FROM friendships WHERE status = 'accepted' AND "
                                 "(a_id = ? OR b_id = ?)", (me, me)).fetchone()[0]
            if open_requests >= MAX_OPEN_REQUESTS or friends >= MAX_FRIENDS:
                raise ApiError(409, "Du hast schon sehr viele Freunde oder offene Anfragen.")
            db.execute("INSERT INTO friendships (a_id, b_id, created) VALUES (?, ?, ?)", (me, other, int(time.time())))
        return {"status": "pending"}

    def answer_friend(self, user: dict, other: int, action: str) -> dict:
        """accept / decline (eine Anfrage an mich), cancel (meine Anfrage), remove (Freund entfernen)."""
        me = user["id"]
        with self.db.transaction() as db:
            if action == "accept":
                cursor = db.execute("UPDATE friendships SET status = 'accepted' WHERE a_id = ? AND b_id = ? AND "
                                    "status = 'pending'", (other, me))
            elif action == "decline":
                cursor = db.execute("DELETE FROM friendships WHERE a_id = ? AND b_id = ? AND status = 'pending'",
                                    (other, me))
            elif action == "cancel":
                cursor = db.execute("DELETE FROM friendships WHERE a_id = ? AND b_id = ? AND status = 'pending'",
                                    (me, other))
            elif action == "remove":
                cursor = db.execute("DELETE FROM friendships WHERE status = 'accepted' AND "
                                    "((a_id = ? AND b_id = ?) OR (a_id = ? AND b_id = ?))", (me, other, other, me))
            else:
                raise ApiError(404, "Unbekannte Aktion.")
            if cursor.rowcount == 0:
                raise ApiError(404, "Das gibt es nicht (mehr).")
        return {"ok": True}

    def counts(self, user_id: int) -> dict:
        with self.db.connect() as db:
            requests = db.execute("SELECT COUNT(*) FROM friendships WHERE b_id = ? AND status = 'pending'",
                                  (user_id,)).fetchone()[0]
            messages = db.execute("SELECT COUNT(*) FROM messages WHERE to_id = ? AND seen = 0",
                                  (user_id,)).fetchone()[0]
        return {"friend_requests": requests, "unread_messages": messages}

    # ------------------------------------------------------------ Nachrichten

    def _may_chat(self, db, a: int, b: int) -> bool:
        if self._are_friends(db, a, b):
            return True
        return db.execute("SELECT 1 FROM matches WHERE (white_id = ? AND black_id = ?) OR (white_id = ? AND "
                          "black_id = ?) LIMIT 1", (a, b, b, a)).fetchone() is not None

    def send(self, user: dict, to_id: object, body: object) -> dict:
        if type(to_id) is not int or to_id == user["id"]:
            raise ApiError(400, "Bitte einen Empfänger wählen.")
        if not isinstance(body, str):
            raise ApiError(400, "Die Nachricht ist leer.")
        text = "\n".join(line.rstrip() for line in body.strip().splitlines())
        if not text:
            raise ApiError(400, "Die Nachricht ist leer.")
        if len(text) > MAX_MESSAGE:
            raise ApiError(400, "Höchstens 500 Zeichen.")
        with self.db.transaction() as db:
            if not db.execute("SELECT 1 FROM users WHERE id = ? AND deleted = 0 AND blocked = 0", (to_id,)).fetchone():
                raise ApiError(404, "Diesen Spieler gibt es nicht.")
            if not self._may_chat(db, user["id"], to_id):
                raise ApiError(403, "Schreiben kannst du Freunden und Gegnern aus einer Partie. Schick erst eine "
                                    "Freundschaftsanfrage.")
            cursor = db.execute("INSERT INTO messages (from_id, to_id, body, created) VALUES (?, ?, ?, ?)",
                                (user["id"], to_id, text, int(time.time())))
        return {"id": cursor.lastrowid}

    def thread(self, user: dict, other: int, after: int = 0) -> dict:
        me = user["id"]
        with self.db.transaction() as db:
            person = db.execute("SELECT id, name, rating, guest, last_seen FROM users WHERE id = ? AND deleted = 0",
                                (other,)).fetchone()
            if person is None:
                raise ApiError(404, "Diesen Spieler gibt es nicht.")
            rows = db.execute(
                "SELECT * FROM (SELECT * FROM messages WHERE id > ? AND ((from_id = ? AND to_id = ?) OR "
                "(from_id = ? AND to_id = ?)) ORDER BY id DESC LIMIT ?) ORDER BY id",
                (after, me, other, other, me, THREAD_LIMIT)).fetchall()
            db.execute("UPDATE messages SET seen = 1 WHERE to_id = ? AND from_id = ? AND seen = 0", (me, other))
            can = self._may_chat(db, me, other)
        return {"with": {"id": person["id"], "name": person["name"], "rating": person["rating"],
                         "online": person["last_seen"] >= time.time() - ONLINE_SECONDS},
                "may_write": can,
                "messages": [{"id": r["id"], "mine": r["from_id"] == me, "body": r["body"], "time": r["created"]}
                             for r in rows]}

    def conversations(self, user: dict) -> list:
        me = user["id"]
        with self.db.connect() as db:
            rows = db.execute(
                "SELECT m.*, u.name, u.rating, u.last_seen, "
                "(SELECT COUNT(*) FROM messages x WHERE x.to_id = ? AND x.from_id = u.id AND x.seen = 0) AS unread "
                "FROM messages m JOIN users u ON u.id = CASE WHEN m.from_id = ? THEN m.to_id ELSE m.from_id END "
                "WHERE m.id IN (SELECT MAX(id) FROM messages WHERE from_id = ? OR to_id = ? GROUP BY "
                "CASE WHEN from_id = ? THEN to_id ELSE from_id END) AND u.deleted = 0 ORDER BY m.id DESC LIMIT 50",
                (me, me, me, me, me)).fetchall()
        return [{"id": r["from_id"] if r["to_id"] == me else r["to_id"], "name": r["name"], "last": r["body"][:80],
                 "time": r["created"], "unread": r["unread"], "mine": r["from_id"] == me,
                 "online": r["last_seen"] >= time.time() - ONLINE_SECONDS} for r in rows]

    # ------------------------------------------------------------ Spielsuche

    def _prune(self, now: float) -> None:
        for user_id in [u for u, s in self._seeks.items() if now - s["alive"] > SEEK_ALIVE]:
            del self._seeks[user_id]
        for user_id in [u for u, m in self._matched.items() if now - m["time"] > 120]:
            del self._matched[user_id]

    def seek(self, user: dict, variant_id: object) -> dict:
        """Sucht einen Gegner fuer dieses Spiel (oder fragt nach dem Stand der Suche)."""
        if type(variant_id) is not int:
            raise ApiError(400, "Bitte ein Spiel wählen.")
        variant = self.storage.get_variant(variant_id)
        if variant is None:
            raise ApiError(404, "Dieses Spiel gibt es nicht (mehr).")
        me, now = user["id"], time.time()
        with self._lock:
            self._prune(now)
            found = self._matched.pop(me, None)
            if found:
                self._seeks.pop(me, None)
                return {"state": "matched", "match_id": found["match_id"]}
            mine = self._seeks.get(me)
            if mine is None or mine["variant_id"] != variant_id:
                mine = self._seeks[me] = {"variant_id": variant_id, "since": now, "rating": user["rating"],
                                          "name": variant["definition"]["name"], "guest": bool(user["guest"])}
            mine["alive"] = now
            waited = now - mine["since"]
            opponent = self._pick(me, mine, waited)
            if opponent is not None:
                try:
                    match_id = self._pair(user, opponent, variant, now)
                except ApiError as error:
                    return {"state": "error", "message": str(error)}
                return {"state": "matched", "match_id": match_id}
            others: dict = {}
            for user_id, seek in self._seeks.items():
                if user_id != me and seek["variant_id"] != variant_id:
                    entry = others.setdefault(seek["variant_id"], {"variant_id": seek["variant_id"],
                                                                   "name": seek["name"], "count": 0})
                    entry["count"] += 1
            return {"state": "waiting", "waited": int(waited), "fallback": waited >= SEEK_FALLBACK,
                    "rating": user["rating"], "others": sorted(others.values(), key=lambda e: -e["count"])[:5],
                    "searching": sum(1 for s in self._seeks.values() if s["variant_id"] == variant_id)}

    def _pick(self, me: int, mine: dict, waited: float):
        best = None
        for user_id, seek in self._seeks.items():
            if user_id == me or seek["variant_id"] != mine["variant_id"]:
                continue
            gap = abs(seek["rating"] - mine["rating"])
            patience = max(waited, time.time() - seek["since"])
            if gap > SEEK_CLOSE and patience < SEEK_CLOSE_SECONDS:
                continue
            if best is None or gap < best[0]:
                best = (gap, user_id, seek)
        return best

    def _pair(self, user: dict, found: tuple, variant: dict, now: float) -> int:
        _, other_id, _ = found
        definition = variant["definition"]
        with self.db.transaction() as db:
            self.matches._expire_invites(db, int(now))
            match_id = self.matches.create_match(
                db, user["id"], other_id, "r", definition["name"], json.dumps(definition, ensure_ascii=False),
                bool(variant["builtin"]), False, int(now), variant_id=variant["id"])
        self._seeks.pop(user["id"], None)
        self._seeks.pop(other_id, None)
        self._matched[other_id] = {"match_id": match_id, "time": now}
        return match_id

    def stop_seek(self, user: dict) -> dict:
        with self._lock:
            self._seeks.pop(user["id"], None)
            self._matched.pop(user["id"], None)
        return {"ok": True}

    def seeking(self) -> int:
        with self._lock:
            self._prune(time.time())
            return len(self._seeks)
