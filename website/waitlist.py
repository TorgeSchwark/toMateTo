"""Warteliste fuer die Plaetze gegen die Engine.

Sind alle Plaetze belegt, kann man sich eintragen. Wird ein Platz frei,
reserviert ihn der Server fuer den Ersten der Liste (READY_SECONDS lang); in
dieser Zeit kann sich niemand sonst vordraengeln. Die Seite fragt alle paar
Sekunden nach dem Stand - wer wegbleibt (Tab zu), faellt nach STALE_SECONDS
wieder heraus, und wer seinen Platz nicht abholt, ebenso.

Die Liste kennt nur das Konto und was es spielen wollte (Spiel, Farbe,
Spielstufe) - keine Namen, keine Zeiten ausser der Reihenfolge. Alles liegt in
der Datenbank, deshalb funktioniert sie auch, wenn der Server neu startet oder
eine neue Version eingeschaltet wird.
"""

from __future__ import annotations

import json
import time

from db import Database
from errors import ApiError

READY_SECONDS = 90
STALE_SECONDS = 25
MAX_WAITING = 200
FULL = "full"   # Fehler-Code, an dem die Seite erkennt: Warteliste anbieten


class Waitlist:
    def __init__(self, database: Database):
        self.db = database

    # ------------------------------------------------------------ Aufraeumen und Reservieren

    def settle(self, db, running: int, max_games: int) -> list:
        """Wirft Weggebliebene und Verpasste hinaus und reserviert freie Plaetze
        fuer die Ersten der Liste. Gibt die Liste in Reihenfolge zurueck. Nur
        innerhalb einer Transaktion aufrufen."""
        now = time.time()
        db.execute("DELETE FROM waitlist WHERE seen < ? OR (ready_until IS NOT NULL AND ready_until < ?)",
                   (now - STALE_SECONDS, now))
        rows = db.execute("SELECT user_id, ready_until FROM waitlist ORDER BY joined, user_id").fetchall()
        free = max(0, max_games - running) - sum(1 for row in rows if row["ready_until"] is not None)
        for row in rows:
            if free <= 0:
                break
            if row["ready_until"] is None:
                db.execute("UPDATE waitlist SET ready_until = ? WHERE user_id = ?", (now + READY_SECONDS, row["user_id"]))
                free -= 1
        return db.execute("SELECT user_id, ready_until, request FROM waitlist ORDER BY joined, user_id").fetchall()

    def allows(self, db, user_id: int, running: int, max_games: int) -> bool:
        """Darf dieses Konto jetzt eine Partie beginnen? Nur wenn ein Platz frei
        ist, der nicht fuer einen Wartenden bereitsteht (oder fuer es selbst)."""
        if running >= max_games:
            return False
        rows = self.settle(db, running, max_games)
        if any(row["user_id"] == user_id and row["ready_until"] is not None for row in rows):
            return True
        reserved = sum(1 for row in rows if row["ready_until"] is not None)
        return running + reserved < max_games

    @staticmethod
    def consume(db, user_id: int) -> None:
        db.execute("DELETE FROM waitlist WHERE user_id = ?", (user_id,))

    # ------------------------------------------------------------ fuer die Seite

    def _view(self, rows: list, user_id: int) -> dict:
        for position, row in enumerate(rows, 1):
            if row["user_id"] == user_id:
                ready = row["ready_until"] is not None
                return {"waiting": True, "position": position, "total": len(rows), "ready": ready,
                        "ready_in": max(0, round(row["ready_until"] - time.time())) if ready else None,
                        "request": json.loads(row["request"])}
        return {"waiting": False, "total": len(rows)}

    def join(self, user: dict, request: dict, running: int, max_games: int) -> dict:
        """Eintragen (bleibt der alte Platz bestehen, wenn man schon drin ist)."""
        now = time.time()
        with self.db.transaction() as db:
            rows = self.settle(db, running, max_games)
            if not any(row["user_id"] == user["id"] for row in rows):
                if len(rows) >= MAX_WAITING:
                    raise ApiError(503, "Die Warteliste ist voll – bitte später noch einmal versuchen.")
                db.execute("INSERT INTO waitlist (user_id, request, joined, seen) VALUES (?, ?, ?, ?)",
                           (user["id"], json.dumps(request, ensure_ascii=False), now, now))
            else:
                db.execute("UPDATE waitlist SET request = ?, seen = ? WHERE user_id = ?",
                           (json.dumps(request, ensure_ascii=False), now, user["id"]))
            rows = self.settle(db, running, max_games)
        return self._view(rows, user["id"])

    def status(self, user: dict, running: int, max_games: int) -> dict:
        """Wo steht das Konto? Fragen gilt als "ich bin noch da"."""
        with self.db.transaction() as db:
            db.execute("UPDATE waitlist SET seen = ? WHERE user_id = ?", (time.time(), user["id"]))
            rows = self.settle(db, running, max_games)
        return self._view(rows, user["id"])

    def leave(self, user: dict) -> dict:
        with self.db.connect() as db:
            db.execute("DELETE FROM waitlist WHERE user_id = ?", (user["id"],))
        return {"waiting": False}

    def count(self) -> int:
        with self.db.connect() as db:
            return db.execute("SELECT COUNT(*) FROM waitlist WHERE seen >= ?", (time.time() - STALE_SECONDS,)).fetchone()[0]
