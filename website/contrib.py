"""Mithelfen: Freiwillige erzeugen auf dem eigenen Rechner Raetsel und schicken sie ein.

Das Hilfsprogramm (contributor/helper.py, als Windows-Programm gebaut) verbindet sich so:

  1. Es holt einen Kopplungs-Code (pair) und zeigt ihn an; die Person gibt ihn auf der
     Seite /contribute ein, waehrend sie angemeldet ist - ohne Passwort im Programm.
  2. Das Programm bekommt einen Schluessel (nur der Hash liegt auf dem Server) und holt
     damit die Spiele und die Pruefaufgabe.
  3. Pruefaufgabe: drei Raetsel, deren Loesung der Server kennt. Nur wer sie loest
     (also eine funktionierende Engine hat), darf einreichen - 24 Stunden lang.
  4. Eingereichte Raetsel werden NICHT geglaubt, sondern nachgespielt: jede Zugfolge
     muss legal sein, die Loesung muss im Matt enden, ein Matt in 1 muss tatsaechlich
     das einzige (oder eines von hoechstens 3) sein, ein laengeres Raetsel darf kein
     schnelleres Matt haben. Dazu Obergrenzen je Anfrage, je Tag und je Spiel, und
     jedes Raetsel merkt sich, von wem es kommt (Betreiber kann alles eines Schluessels
     auf einen Schlag entfernen).

Nicht ueberpruefbar ist allein mit den Regeln, ob die Loesung *eindeutig* ist, wenn sie
laenger als ein Zug ist; solche Raetsel sind als "ungeprueft" markiert und lassen sich
mit contributor/audit.py auf einem starken Rechner nachpruefen.
"""

from __future__ import annotations

import hashlib
import json
import random
import secrets
import threading
import time

import variants
from db import Database
from errors import ApiError
from movegen import Movegen, MovegenError
from puzzles import ORIGINAL, Puzzles, start_rating

PAIR_SECONDS = 900
VERIFIED_SECONDS = 24 * 3600
CHALLENGE_SECONDS = 600
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
MAX_BATCH = 10
MAX_PER_DAY = 300
MAX_PER_GAME = 5000
MAX_KEYS = 5
MIN_START, MAX_START = 4, 300
MAX_ALTERNATIVES = 3


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class Contrib:
    def __init__(self, database: Database, puzzles: Puzzles, movegen: Movegen):
        self.db = database
        self.puzzles = puzzles
        self.movegen = movegen
        self._challenges: dict = {}          # id -> {"key": key id, "answers": [...], "expires": t}
        self._lock = threading.Lock()        # eine Pruefung nach der anderen (jede startet Rechenprozesse)

    # ------------------------------------------------------------ Kopplung

    def pair_start(self, name: object) -> dict:
        name = " ".join(str(name or "").split())[:40] or "Mein Rechner"
        now = int(time.time())
        with self.db.transaction() as db:
            db.execute("DELETE FROM contrib_pairs WHERE expires < ?", (now,))
            if db.execute("SELECT COUNT(*) FROM contrib_pairs").fetchone()[0] >= 200:
                raise ApiError(429, "Gerade sind zu viele Kopplungen offen. Bitte später noch einmal.")
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
            secret = secrets.token_urlsafe(24)
            db.execute("INSERT INTO contrib_pairs (code, secret_hash, name, expires) VALUES (?, ?, ?, ?)",
                       (code, _hash(secret), name, now + PAIR_SECONDS))
        return {"code": code[:4] + "-" + code[4:], "secret": secret, "seconds": PAIR_SECONDS}

    def pair_approve(self, user: dict, code: object) -> dict:
        if user["guest"]:
            raise ApiError(403, "Zum Mithelfen brauchst du ein Konto (kein Gast).")
        code = "".join(c for c in str(code or "").upper() if c.isalnum())
        now = int(time.time())
        with self.db.transaction() as db:
            pair = db.execute("SELECT * FROM contrib_pairs WHERE code = ? AND expires >= ?", (code, now)).fetchone()
            if pair is None:
                raise ApiError(404, "Diesen Code gibt es nicht (mehr). Bitte im Programm einen neuen holen.")
            if pair["user_id"]:
                raise ApiError(409, "Dieser Code wurde schon benutzt.")
            if db.execute("SELECT COUNT(*) FROM contrib_keys WHERE user_id = ? AND revoked = 0", (user["id"],)).fetchone()[0] >= MAX_KEYS:
                raise ApiError(409, "Du hast schon so viele Rechner verbunden. Entferne einen, dann geht es weiter.")
            token = secrets.token_urlsafe(32)
            db.execute("INSERT INTO contrib_keys (user_id, token_hash, name, created) VALUES (?, ?, ?, ?)",
                       (user["id"], _hash(token), pair["name"], now))
            db.execute("UPDATE contrib_pairs SET user_id = ?, token = ? WHERE code = ?", (user["id"], token, code))
        return {"ok": True, "name": pair["name"]}

    def pair_poll(self, secret: object) -> dict:
        now = int(time.time())
        with self.db.transaction() as db:
            pair = db.execute("SELECT * FROM contrib_pairs WHERE secret_hash = ? AND expires >= ?",
                              (_hash(str(secret or "")), now)).fetchone()
            if pair is None:
                return {"status": "expired"}
            if not pair["user_id"]:
                return {"status": "waiting"}
            db.execute("DELETE FROM contrib_pairs WHERE code = ?", (pair["code"],))   # der Schluessel wird nur einmal herausgegeben
            name = db.execute("SELECT name FROM users WHERE id = ?", (pair["user_id"],)).fetchone()["name"]
        return {"status": "ok", "key": pair["token"], "user": name}

    # ------------------------------------------------------------ Schluessel

    def key(self, token: str) -> dict:
        if not token:
            raise ApiError(401, "Kein Schlüssel.")
        with self.db.transaction() as db:
            row = db.execute("SELECT k.*, u.name AS user_name, u.blocked, u.deleted FROM contrib_keys k JOIN users u ON u.id = k.user_id "
                             "WHERE k.token_hash = ? AND k.revoked = 0", (_hash(token),)).fetchone()
            if row is None or row["blocked"] or row["deleted"]:
                raise ApiError(401, "Dieser Schlüssel gilt nicht (mehr). Bitte das Programm neu verbinden.")
            db.execute("UPDATE contrib_keys SET last_seen = ? WHERE id = ?", (int(time.time()), row["id"]))
        return dict(row)

    def mine(self, user: dict) -> dict:
        with self.db.connect() as db:
            keys = [{"id": r["id"], "name": r["name"], "created": r["created"], "last_seen": r["last_seen"],
                     "verified": r["verified_until"] > time.time()}
                    for r in db.execute("SELECT * FROM contrib_keys WHERE user_id = ? AND revoked = 0 ORDER BY id", (user["id"],))]
            rows = db.execute("SELECT kind, game, SUM(accepted) AS ok, SUM(rejected) AS no, MAX(created) AS last FROM contrib_items "
                              "WHERE user_id = ? GROUP BY kind, game ORDER BY last DESC", (user["id"],)).fetchall()
            total = db.execute("SELECT COALESCE(SUM(accepted), 0) FROM contrib_items WHERE user_id = ?", (user["id"],)).fetchone()[0]
        return {"keys": keys, "total": total, "items": [{"kind": r["kind"], "game": r["game"], "accepted": r["ok"],
                                                          "rejected": r["no"], "last": r["last"]} for r in rows]}

    def revoke(self, user: dict, key_id: int) -> None:
        with self.db.transaction() as db:
            db.execute("UPDATE contrib_keys SET revoked = 1 WHERE id = ? AND user_id = ?", (key_id, user["id"]))

    def leaders(self, limit: int = 10) -> list:
        with self.db.connect() as db:
            rows = db.execute("SELECT u.id, u.name, SUM(c.accepted) AS n FROM contrib_items c JOIN users u ON u.id = c.user_id "
                              "WHERE u.deleted = 0 AND u.blocked = 0 AND u.guest = 0 GROUP BY u.id HAVING n > 0 "
                              "ORDER BY n DESC LIMIT ?", (limit,)).fetchall()
        return [{"id": r["id"], "name": r["name"], "count": r["n"]} for r in rows]

    # ------------------------------------------------------------ Spiele

    def definition(self, name: str) -> dict | None:
        with self.db.connect() as db:
            row = db.execute("SELECT definition, builtin FROM variants WHERE name = ? AND (builtin = 1 OR original = 1) "
                             "ORDER BY builtin DESC, id LIMIT 1", (name,)).fetchone()
        if row is None:
            return None
        if row["builtin"]:
            return variants.normalize(variants.standard_chess(), one_king=True)
        return variants.normalize(json.loads(row["definition"]), one_king=True)

    def games(self, key: dict) -> dict:
        with self.db.connect() as db:
            rows = db.execute("SELECT v.name, v.builtin FROM variants v WHERE v.builtin = 1 OR v.original = 1 "
                              "ORDER BY v.name = '10x10 Chess' DESC, v.builtin DESC, v.name").fetchall()
            counts = {r["game"]: r["n"] for r in db.execute("SELECT game, COUNT(*) AS n FROM puzzles WHERE retired = 0 GROUP BY game")}
        out = []
        for row in rows:
            definition = self.definition(row["name"])
            if definition is None:
                continue
            out.append({"name": definition["name"], "definition": definition, "puzzles": counts.get(definition["name"], 0),
                        "max_puzzles": MAX_PER_GAME})
        return {"games": out, "verified": key["verified_until"] > time.time(), "batch": MAX_BATCH,
                "user": key["user_name"], "total": self.mine({"id": key["user_id"]})["total"]}

    # ------------------------------------------------------------ Pruefaufgabe

    def challenge(self, key: dict) -> dict:
        with self.db.connect() as db:
            rows = db.execute("SELECT * FROM puzzles WHERE contributor IS NULL AND mate_in <= 2 AND kind = 'mate' AND retired = 0 AND "
                              + ORIGINAL.format(col="puzzles.game") + " ORDER BY RANDOM() LIMIT 3").fetchall()
        if len(rows) < 3:
            # zu wenige Raetsel auf dem Server: wer ein Konto hat, darf trotzdem (rein regelgepruefte) Raetsel schicken
            self._verify(key["id"])
            return {"id": None, "tasks": [], "verified": True}
        cid = secrets.token_urlsafe(10)
        answers = []
        for row in rows:
            solution = json.loads(row["solution"])
            first = [solution[0]] + [line[0] for line in json.loads(row["alts"] or "[]") if line]
            answers.append([m[:4] for m in first])
        with self._lock:
            now = time.time()
            self._challenges = {k: v for k, v in self._challenges.items() if v["expires"] > now}
            self._challenges[cid] = {"key": key["id"], "answers": answers, "expires": now + CHALLENGE_SECONDS}
        return {"id": cid, "tasks": [{"game": r["game"], "start": json.loads(r["start"]), "mate_in": r["mate_in"]} for r in rows]}

    def challenge_answer(self, key: dict, cid: object, moves: object) -> dict:
        with self._lock:
            entry = self._challenges.pop(cid, None) if isinstance(cid, str) else None
        if entry is None or entry["key"] != key["id"] or entry["expires"] < time.time():
            raise ApiError(404, "Diese Prüfaufgabe gibt es nicht (mehr). Bitte eine neue holen.")
        good = (isinstance(moves, list) and len(moves) == len(entry["answers"])
                and all(isinstance(m, list) and m[:4] in ok for m, ok in zip(moves, entry["answers"])))
        if not good:
            return {"verified": False, "message": "Die Prüfaufgabe wurde nicht gelöst – die Engine auf diesem Rechner arbeitet nicht richtig."}
        self._verify(key["id"])
        return {"verified": True}

    def _verify(self, key_id: int) -> None:
        with self.db.transaction() as db:
            db.execute("UPDATE contrib_keys SET verified_until = ? WHERE id = ?", (int(time.time()) + VERIFIED_SECONDS, key_id))

    # ------------------------------------------------------------ Raetsel pruefen und aufnehmen

    def _moves(self, value: object, limit: int) -> list:
        if not isinstance(value, list) or not 1 <= len(value) <= limit:
            raise ValueError("Zugliste ungültig")
        out = []
        for move in value:
            if not isinstance(move, list) or len(move) != 4 or not all(type(n) is int for n in move):
                raise ValueError("Zug ungültig")
            out.append(list(move))
        return out

    def check_puzzle(self, protocol: str, item: object) -> dict:
        """Spielt das Raetsel nach. Gibt das bereinigte Raetsel zurueck oder wirft ValueError(Grund)."""
        if not isinstance(item, dict):
            raise ValueError("kein Rätsel")
        start = self._moves(item.get("start"), MAX_START)
        if len(start) < MIN_START:
            raise ValueError("Stellung zu früh in der Partie")
        solution = self._moves(item.get("solution"), 5)
        if len(solution) % 2 == 0:
            raise ValueError("Die Lösung muss mit einem Zug des Lösers enden")
        try:
            state = self.movegen.variant_state(protocol, start)
        except MovegenError:
            raise ValueError("Die Stellung ist nicht erreichbar (illegaler Zug)")
        if state["status"] != "ongoing" or len(state["legal"]) < 4:
            raise ValueError("Stellung ist schon beendet oder hat zu wenige Züge")
        history = list(start)
        for index, move in enumerate(solution):
            if not any(legal[:4] == move for legal in state["legal"]):
                raise ValueError("Ein Lösungszug ist nicht erlaubt")
            history.append(move)
            state = self.movegen.variant_state(protocol, history)
            last = index == len(solution) - 1
            if last and state["status"] != "checkmate":
                raise ValueError("Die Lösung endet nicht im Matt")
            if not last and state["status"] != "ongoing":
                raise ValueError("Die Partie endet vor der Lösung")
        first_state = self.movegen.variant_state(protocol, start)
        mates = []
        for legal in first_state["legal"]:
            move = legal[:4]
            if self.movegen.variant_state(protocol, start + [move])["status"] == "checkmate":
                mates.append(move)
        alternatives: list = []
        verified = False
        if len(solution) == 1:
            if solution[0] not in mates:
                raise ValueError("Der Lösungszug setzt nicht matt")
            if len(mates) > MAX_ALTERNATIVES:
                raise ValueError("Zu viele Mattzüge – kein gutes Rätsel")
            alternatives = [[m] for m in mates if m != solution[0]]
            verified = True                         # Matt in 1: alle Mattzuege sind bekannt - vollstaendig geprueft
        elif mates:
            raise ValueError("Es gibt ein schnelleres Matt (Matt in 1)")
        return {"start": start, "solution": solution, "alternatives": alternatives, "mate_in": (len(solution) + 1) // 2,
                "legal": len(first_state["legal"]), "verified": verified}

    def submit_puzzles(self, key: dict, game: object, items: object) -> dict:
        if key["verified_until"] <= time.time():
            raise ApiError(403, "Der Rechner ist noch nicht geprüft. Bitte zuerst die Prüfaufgabe lösen.")
        definition = self.definition(str(game or ""))
        if definition is None:
            raise ApiError(404, "Dieses Spiel gibt es nicht oder es nimmt keine Rätsel an.")
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_BATCH:
            raise ApiError(400, "Bitte 1 bis 10 Rätsel auf einmal schicken.")
        now = int(time.time())
        with self.db.connect() as db:
            today = db.execute("SELECT COALESCE(SUM(accepted + rejected), 0) FROM contrib_items WHERE user_id = ? AND created > ?",
                               (key["user_id"], now - 86400)).fetchone()[0]
            have = db.execute("SELECT COUNT(*) FROM puzzles WHERE game = ? AND retired = 0", (definition["name"],)).fetchone()[0]
        if today + len(items) > MAX_PER_DAY:
            raise ApiError(429, "Für heute ist das Limit erreicht – danke! Morgen geht es weiter.")
        if have >= MAX_PER_GAME:
            raise ApiError(409, "Für dieses Spiel gibt es schon genug Rätsel. Danke!")
        protocol = variants.to_protocol(definition)
        accepted, reasons = 0, []
        text = json.dumps(definition, ensure_ascii=False)
        with self._lock:
            for item in items:
                try:
                    clean = self.check_puzzle(protocol, item)
                except (ValueError, MovegenError) as error:
                    reasons.append(str(error))
                    continue
                uid = hashlib.sha1((definition["name"] + json.dumps(clean["start"])).encode()).hexdigest()
                with self.db.transaction() as db:
                    if db.execute("SELECT 1 FROM puzzles WHERE uid = ?", (uid,)).fetchone():
                        reasons.append("Gibt es schon")
                        continue
                    db.execute("INSERT INTO puzzles (uid, game, definition, start, solution, mate_in, rating, kind, alts, contributor, checked) "
                               "VALUES (?, ?, ?, ?, ?, ?, ?, 'mate', ?, ?, ?)",
                               (uid, definition["name"], text, json.dumps(clean["start"]), json.dumps(clean["solution"]),
                                clean["mate_in"], start_rating(clean["mate_in"], clean["legal"]),
                                json.dumps(clean["alternatives"][:2]), key["user_id"], 1 if clean["verified"] else 0))
                accepted += 1
        rejected = len(items) - accepted
        with self.db.transaction() as db:
            db.execute("INSERT INTO contrib_items (user_id, key_id, kind, game, accepted, rejected, created) "
                       "VALUES (?, ?, 'puzzles', ?, ?, ?, ?)", (key["user_id"], key["id"], definition["name"], accepted, rejected, now))
        total = self.mine({"id": key["user_id"]})["total"]
        return {"accepted": accepted, "rejected": rejected, "reasons": sorted(set(reasons))[:5], "total": total}

    def remove_all(self, user_id: int) -> int:
        """Betreiber: alle Raetsel eines Mitwirkenden entfernen (z. B. bei Missbrauch)."""
        with self.db.transaction() as db:
            return db.execute("DELETE FROM puzzles WHERE contributor = ?", (user_id,)).rowcount
