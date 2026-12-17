"""Profile: Text, Farbschema und ein kleines Bild, dazu was andere ueber ein Konto sehen duerfen.

Das Bild liegt als Datei neben der Datenbank (avatars/<Konto>.img); hochgeladen
wird es als Data-URL, die Seite verkleinert es vorher. Geprueft werden Typ (an
den ersten Bytes) und Groesse.
"""

from __future__ import annotations

import base64
import binascii
import os
import time
from pathlib import Path

from about import detect_type
from db import Database
from errors import ApiError

MAX_BIO = 400
MAX_AVATAR = 100 * 1024
THEMES = ("", "gruen", "blau", "violett", "rosa", "grau", "rot", "tuerkis", "nacht")   # "" = das Gold der Seite
RECENT_GAMES = 50   # Profil: Liste "Letzte Partien" (scrollt)
OWN_GAMES = 12


class Profiles:
    def __init__(self, database: Database, folder: Path):
        self.db = database
        self.folder = Path(folder) / "avatars"

    def _file(self, user_id: int) -> Path:
        return self.folder / f"{int(user_id)}.img"

    def theme(self, user_id: int) -> str:
        with self.db.connect() as db:
            row = db.execute("SELECT theme FROM profiles WHERE user_id = ?", (user_id,)).fetchone()
        return row["theme"] if row else ""

    def avatar(self, user_id: int) -> tuple | None:
        try:
            data = self._file(user_id).read_bytes()
        except OSError:
            return None
        kind = detect_type(data)
        return (kind, data) if kind else None

    def view(self, viewer: dict | None, user_id: int) -> dict:
        me = viewer["id"] if viewer else 0
        with self.db.connect() as db:
            user = db.execute("SELECT * FROM users WHERE id = ? AND deleted = 0 AND blocked = 0",
                              (user_id,)).fetchone()
            if user is None:
                raise ApiError(404, "Diesen Spieler gibt es nicht.")
            profile = db.execute("SELECT * FROM profiles WHERE user_id = ?", (user_id,)).fetchone()
            recent = db.execute(
                "SELECT m.id, m.game_name, m.white_id, m.black_id, m.winner, m.reason, m.white_delta, m.last_move, "
                "w.name AS white_name, b.name AS black_name FROM matches m JOIN users w ON w.id = m.white_id "
                "JOIN users b ON b.id = m.black_id WHERE m.status = 'finished' AND (m.white_id = ? OR m.black_id = ?) "
                "ORDER BY m.last_move DESC LIMIT ?", (user_id, user_id, RECENT_GAMES)).fetchall()
            own = db.execute("SELECT id, name FROM variants WHERE owner_id = ? AND original = 0 ORDER BY id DESC LIMIT ?",
                             (user_id, OWN_GAMES)).fetchall()
            relation = "self" if me == user_id else "none"
            if me and me != user_id:
                row = db.execute("SELECT * FROM friendships WHERE (a_id = ? AND b_id = ?) OR (a_id = ? AND b_id = ?)",
                                 (me, user_id, user_id, me)).fetchone()
                if row:
                    relation = "friends" if row["status"] == "accepted" else \
                        "asked" if row["a_id"] == me else "asking"
            engine_games = db.execute("SELECT COUNT(*) FROM engine_games WHERE user_id = ?", (user_id,)).fetchone()[0]
        games = []
        for row in recent:
            white = row["white_id"] == user_id
            score = 0.5 if not row["winner"] else 1.0 if (row["winner"] == "w") == white else 0.0
            games.append({"game": row["game_name"], "opponent": row["black_name"] if white else row["white_name"],
                          "opponent_id": row["black_id"] if white else row["white_id"],
                          "result": "win" if score == 1.0 else "loss" if score == 0.0 else "draw",
                          "reason": row["reason"], "delta": row["white_delta"] if white else -row["white_delta"],
                          "time": row["last_move"], "match_id": row["id"] if me in (row["white_id"], row["black_id"]) else None})
        avatar = self.avatar(user_id)
        return {"id": user["id"], "name": user["name"], "rating": user["rating"], "wins": user["wins"],
                "losses": user["losses"], "draws": user["draws"], "guest": bool(user["guest"]),
                "member_since": time.strftime("%Y-%m-%d", time.gmtime(user["created"])),
                "online": user["last_seen"] >= time.time() - 120,
                "bio": profile["bio"] if profile else "", "theme": profile["theme"] if profile else "",
                "avatar": (profile["avatar"] if profile else 0) if avatar else 0, "relation": relation,
                "engine_games": engine_games, "recent": games,
                "games": [{"id": row["id"], "name": row["name"]} for row in own]}

    def stats(self, user_id: int) -> dict:
        """Statistik fuers Profil: Elo-Verlauf (aus den gewerteten Partien zurueckgerechnet),
        Ergebnisse je Spiel und der Verlauf der Raetsel-Elo."""
        with self.db.connect() as db:
            user = db.execute("SELECT rating FROM users WHERE id = ?", (user_id,)).fetchone()
            if user is None:
                return {}
            events = []   # (Zeit, Aenderung, Spiel, Ergebnis, gegen wen)
            for row in db.execute(
                    "SELECT m.white_id, m.winner, m.white_delta, m.last_move, m.game_name, m.friendly, "
                    "w.name AS white_name, b.name AS black_name FROM matches m JOIN users w ON w.id = m.white_id "
                    "JOIN users b ON b.id = m.black_id WHERE m.status = 'finished' AND (m.white_id = ? OR m.black_id = ?)",
                    (user_id, user_id)):
                white = row["white_id"] == user_id
                result = "draw" if not row["winner"] else "win" if (row["winner"] == "w") == white else "loss"
                delta = row["white_delta"] if white else -row["white_delta"]
                events.append((row["last_move"], delta, row["game_name"], result,
                               row["black_name"] if white else row["white_name"], bool(row["friendly"])))
            for row in db.execute(
                    "SELECT human_color, winner, delta, updated, engine_id, variant FROM engine_games "
                    "WHERE user_id = ? AND status = 'finished'", (user_id,)):
                game = row["engine_id"].removeprefix("Custom Game: ") if row["variant"] else "Standardschach"
                result = "draw" if not row["winner"] else "win" if row["winner"] == row["human_color"] else "loss"
                events.append((row["updated"], row["delta"] or 0, game, result, "Engine", row["delta"] is None))
            puzzle = db.execute("SELECT rating FROM puzzle_players WHERE user_id = ?", (user_id,)).fetchone()
            runs = db.execute("SELECT r.started, r.delta, r.game_delta, r.status, p.game FROM puzzle_runs r "
                              "JOIN puzzles p ON p.id = r.puzzle_id WHERE r.user_id = ? AND r.delta IS NOT NULL "
                              "AND r.status != 'open' ORDER BY r.started", (user_id,)).fetchall()
            puzzle_rows = {r["game"]: r for r in db.execute("SELECT * FROM puzzle_ratings WHERE user_id = ?", (user_id,))}
        events.sort(key=lambda e: e[0])
        # vom heutigen Stand rueckwaerts: so stimmt der Verlauf auch nach Korrekturen am Ende
        rating = round(user["rating"])
        curve = []
        for when, delta, game, result, opponent, unrated in reversed(events):
            curve.append({"t": when, "r": rating, "d": delta, "g": game, "res": result, "vs": opponent,
                          "unrated": unrated})
            rating -= delta
        curve.reverse()
        per_game = {}
        for when, delta, game, result, opponent, unrated in events:
            entry = per_game.setdefault(game, {"game": game, "played": 0, "win": 0, "loss": 0, "draw": 0,
                                               "delta": 0, "engine": 0, "last": 0})
            entry["played"] += 1
            entry[result] += 1
            entry["delta"] += delta
            entry["engine"] += opponent == "Engine"
            entry["last"] = when
        def backwards(now: float, rows: list, key: str) -> list:
            """Verlauf vom heutigen Stand rueckwaerts: erst der Start, dann nach jedem Raetsel."""
            points, value = [], now
            for row in reversed(rows):
                points.append({"t": row["started"], "r": round(value)})
                value -= row[key] if row[key] is not None else 0
            points.append({"t": rows[0]["started"] - 60 if rows else 0, "r": round(value)})
            return points[::-1][-400:]

        puzzle_curve = backwards(puzzle["rating"], runs, "delta") if puzzle and runs else []
        puzzle_games = []
        for game, row in sorted(puzzle_rows.items(), key=lambda kv: (-(kv[1]["solved"] + kv[1]["failed"]), kv[0])):
            mine = [r for r in runs if r["game"] == game]
            if not row["solved"] + row["failed"]:
                continue
            puzzle_games.append({"game": game, "rating": round(row["rating"]), "solved": row["solved"],
                                 "failed": row["failed"], "curve": backwards(row["rating"], mine, "game_delta")})
        return {"start": rating, "elo": curve[-400:],
                "games": sorted(per_game.values(), key=lambda e: (-e["played"], e["game"])),
                "puzzle": puzzle_curve, "puzzle_games": puzzle_games}

    def update(self, user: dict, body: dict) -> dict:
        user_id = user["id"]
        with self.db.transaction() as db:
            db.execute("INSERT OR IGNORE INTO profiles (user_id) VALUES (?)", (user_id,))
            if "bio" in body:
                bio = body["bio"]
                if not isinstance(bio, str) or len(bio.strip()) > MAX_BIO:
                    raise ApiError(400, "Der Text darf höchstens 400 Zeichen haben.")
                db.execute("UPDATE profiles SET bio = ? WHERE user_id = ?", (bio.strip(), user_id))
            if "theme" in body:
                if body["theme"] not in THEMES:
                    raise ApiError(400, "Dieses Farbschema gibt es nicht.")
                db.execute("UPDATE profiles SET theme = ? WHERE user_id = ?", (body["theme"], user_id))
            if "avatar" in body:
                if user["guest"]:
                    raise ApiError(403, "Ein Profilbild gibt es nur mit Konto, nicht für Gäste.")
                self._set_avatar(db, user_id, body["avatar"])
        return self.view(user, user_id)

    def _set_avatar(self, db, user_id: int, value: object) -> None:
        path = self._file(user_id)
        if value == "":
            path.unlink(missing_ok=True)
            db.execute("UPDATE profiles SET avatar = 0 WHERE user_id = ?", (user_id,))
            return
        if not isinstance(value, str) or not value.startswith("data:image/") or ";base64," not in value:
            raise ApiError(400, "Bitte ein Bild (JPEG, PNG oder WebP) auswählen.")
        try:
            data = base64.b64decode(value.split(";base64,", 1)[1], validate=True)
        except (binascii.Error, ValueError):
            raise ApiError(400, "Das Bild ist beschädigt.")
        if len(data) > MAX_AVATAR:
            raise ApiError(413, "Das Profilbild ist zu groß (höchstens 100 KB).")
        if detect_type(data) is None:
            raise ApiError(400, "Bitte ein Bild (JPEG, PNG oder WebP) auswählen.")
        self.folder.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".new")
        temporary.write_bytes(data)
        os.replace(temporary, path)
        db.execute("UPDATE profiles SET avatar = avatar + 1 WHERE user_id = ?", (user_id,))

    def delete(self, user_id: int) -> None:
        """Beim Loeschen eines Kontos: Bild und Profil entfernen."""
        self._file(user_id).unlink(missing_ok=True)
        with self.db.connect() as db:
            db.execute("DELETE FROM profiles WHERE user_id = ?", (user_id,))
