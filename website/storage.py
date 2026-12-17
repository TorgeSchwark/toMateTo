"""Gespeicherte eigene Spiele, Protokoll der Engine-Partien, Einstellungen."""

from __future__ import annotations

import json
import time
from pathlib import Path

from db import Database
from errors import ApiError

GAMES_PER_USER = 3
GAMES_TOTAL = 60  # eigene Spiele aller Konten zusammen (Standardschach zaehlt nicht)


class Storage:
    def __init__(self, database: Database):
        self.db = database
        self._forget_names()

    def _forget_names(self) -> None:
        """Im Protokoll der Engine-Partien steht kein Name mehr: Es zeigt nur noch
        Zeit, Farbe, Ergebnis und Zuege. Aelteren Datenbanken wird der Name
        beim Start genommen."""
        with self.db.connect() as db:
            if not db.execute("SELECT 1 FROM games WHERE nickname != '' OR user_id IS NOT NULL LIMIT 1").fetchone():
                return
            db.execute("PRAGMA secure_delete = ON")
            db.execute("UPDATE OR IGNORE games SET nickname = '', user_id = NULL WHERE nickname != '' OR user_id IS NOT NULL")
            # was sich wegen der Eindeutigkeit nicht umschreiben liess, war ein Duplikat
            db.execute("DELETE FROM games WHERE nickname != ''")
        self.db.scrub()

    # ------------------------------------------------------------ Protokoll Engine-Partien

    @staticmethod
    def log_engine_game(db, nickname: str, user_id: int, human_color: str, result: str, reason: str, moves: str,
                        final_fen: str, engine_id: str) -> None:
        """Innerhalb einer laufenden Transaktion (db). Name und Konto werden
        NICHT gespeichert (die Parameter bleiben nur der Aufrufer wegen)."""
        db.execute("INSERT INTO games (ts, nickname, user_id, human_color, result, reason, moves, final_fen, "
                   "engine_id) VALUES (?, '', NULL, ?, ?, ?, ?, ?, ?)",
                   (int(time.time()), human_color, result, reason, moves, final_fen, engine_id))

    def list_games(self, limit: int = 1000) -> list:
        with self.db.connect() as db:
            rows = db.execute("SELECT * FROM games ORDER BY ts DESC, id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in rows]

    def import_legacy_csv(self, path: Path) -> int:
        """Uebernimmt die games.csv der alten C++-Website. Die Datei wird nur
        gelesen; mehrfaches Importieren fuegt nichts doppelt ein."""
        try:
            lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return 0
        added = 0
        with self.db.transaction() as db:
            for line in lines[1:]:
                fields = line.split(",")
                if len(fields) != 7 or not fields[0].isdigit():
                    continue
                ts, _, color, result, reason, moves, fen = fields   # den Namen aus der alten Datei brauchen wir nicht
                cursor = db.execute(
                    "INSERT OR IGNORE INTO games (ts, nickname, human_color, result, reason, moves, final_fen, "
                    "source) VALUES (?, '', ?, ?, ?, ?, ?, 'csv')",
                    (int(ts), color, result, reason, moves, fen))
                added += cursor.rowcount
        return added

    # ------------------------------------------------------------ eigene Spiele

    def ensure_builtin(self, definition: dict) -> None:
        text = json.dumps(definition, ensure_ascii=False)
        with self.db.transaction() as db:
            row = db.execute("SELECT id FROM variants WHERE builtin = 1 AND name = ?",
                             (definition["name"],)).fetchone()
            if row:
                db.execute("UPDATE variants SET definition = ? WHERE id = ?", (text, row["id"]))
            else:
                db.execute("INSERT INTO variants (name, definition, created, builtin) VALUES (?, ?, ?, 1)",
                           (definition["name"], text, int(time.time())))

    def variant_limits(self, user_id: int | None) -> dict:
        with self.db.connect() as db:
            total = db.execute("SELECT COUNT(*) FROM variants WHERE builtin = 0").fetchone()[0]
            mine = db.execute("SELECT COUNT(*) FROM variants WHERE builtin = 0 AND owner_id = ?",
                              (user_id,)).fetchone()[0] if user_id is not None else 0
            per_user = self._games_allowed(db, user_id)
        return {"mine": mine, "per_user": per_user, "total": total, "max_total": GAMES_TOTAL}

    @staticmethod
    def _games_allowed(db, user_id: int | None) -> int:
        """3 je Konto; auf der Admin-Seite freigeschaltete Konten nur durch die Gesamtzahl begrenzt."""
        row = db.execute("SELECT many_games FROM users WHERE id = ?", (user_id,)).fetchone()
        return GAMES_TOTAL if row and row["many_games"] else GAMES_PER_USER

    def add_variant(self, definition: dict, owner_id: int) -> int:
        with self.db.transaction() as db:  # Zaehlen und Einfuegen ohne Luecke
            mine = db.execute("SELECT COUNT(*) FROM variants WHERE builtin = 0 AND owner_id = ?",
                              (owner_id,)).fetchone()[0]
            allowed = self._games_allowed(db, owner_id)
            if mine >= allowed:
                raise ApiError(409, f"Du hast schon {allowed} Custom Games gespeichert. "
                                    "Lösche eines davon, um ein neues zu speichern.")
            total = db.execute("SELECT COUNT(*) FROM variants WHERE builtin = 0").fetchone()[0]
            if total >= GAMES_TOTAL:
                raise ApiError(409, f"Es sind schon {GAMES_TOTAL} Spiele gespeichert – mehr geht zurzeit nicht.")
            cursor = db.execute(
                "INSERT INTO variants (name, definition, created, owner_id) VALUES (?, ?, ?, ?)",
                (definition["name"], json.dumps(definition, ensure_ascii=False), int(time.time()), owner_id))
            return cursor.lastrowid

    def list_variants(self, user_id: int | None = None, definitions: bool = False) -> list:
        with self.db.connect() as db:
            rows = db.execute(
                "SELECT variants.*, users.name AS owner_name FROM variants "
                "LEFT JOIN users ON users.id = variants.owner_id "
                "ORDER BY (variants.name = '10x10 Chess') DESC, builtin DESC, variants.created DESC, variants.id DESC").fetchall()
        result = []
        for row in rows:
            definition = json.loads(row["definition"])
            result.append({"id": row["id"], "name": row["name"], "created": row["created"],
                           "builtin": bool(row["builtin"]), "original": bool(row["original"] or row["builtin"]),
                           "owner": "" if row["original"] else row["owner_name"] or "",
                           "mine": user_id is not None and row["owner_id"] == user_id,
                           "width": definition["width"], "height": definition["height"],
                           "pieces": [{"name": p["name"], "image": p["image"]} for p in definition["pieces"]]})
            if definitions:
                result[-1]["definition"] = definition
        return result

    def get_variant(self, variant_id: int, user_id: int | None = None) -> dict | None:
        with self.db.connect() as db:
            row = db.execute("SELECT variants.*, users.name AS owner_name FROM variants "
                             "LEFT JOIN users ON users.id = variants.owner_id WHERE variants.id = ?",
                             (variant_id,)).fetchone()
        if not row:
            return None
        return {"id": row["id"], "builtin": bool(row["builtin"]), "original": bool(row["original"] or row["builtin"]),
                           "owner": "" if row["original"] else row["owner_name"] or "",
                "mine": user_id is not None and row["owner_id"] == user_id,
                "definition": json.loads(row["definition"])}

    def delete_variant(self, variant_id: int, owner_id: int | None = None) -> bool:
        """Mit owner_id nur eigene Spiele; ohne (Admin) jedes ausser den
        eingebauten. Laufende Partien haben eine eigene Kopie der Regeln."""
        query, values = "DELETE FROM variants WHERE id = ? AND builtin = 0", [variant_id]
        if owner_id is not None:
            query += " AND owner_id = ? AND original = 0"
            values.append(owner_id)
        with self.db.transaction() as db:
            deleted = db.execute(query, values).rowcount == 1
            if deleted:  # die Bewertungen gehoeren zum Spiel
                db.execute("DELETE FROM variant_ratings WHERE variant_id = ?", (variant_id,))
            return deleted

    # ------------------------------------------------------------ Einstellungen

    def get_setting(self, key: str) -> str:
        with self.db.connect() as db:
            row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else ""

    def set_setting(self, key: str, value: str) -> None:
        with self.db.connect() as db:
            db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
