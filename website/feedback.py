"""Rueckmeldungen der Besucher (Knopf "Feedback" unten auf jeder Seite).

Gespeichert werden nur Art, Text, die Seite, auf der man war, und der Zeitpunkt -
kein Name, keine Adresse, kein Konto. Wer eine Antwort moechte, kann sie im Text
selbst angeben. Der Betreiber liest und loescht sie auf der Admin-Seite.
"""

from __future__ import annotations

import time

from db import Database
from errors import ApiError

KINDS = ("idea", "bug", "game", "other", "puzzle")
MAX_TEXT = 2000
MAX_STORED = 2000


class Feedback:
    def __init__(self, database: Database):
        self.db = database

    def add(self, body: dict) -> None:
        kind = body.get("kind", "other")
        text = body.get("text")
        page = body.get("page", "")
        if kind not in KINDS:
            raise ApiError(400, "Unbekannte Art der Rückmeldung.")
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "Bitte schreibe etwas.")
        if len(text) > MAX_TEXT:
            raise ApiError(400, "Bitte höchstens 2000 Zeichen.")
        page = page[:80] if isinstance(page, str) and page.startswith("/") else ""
        with self.db.transaction() as db:
            if db.execute("SELECT COUNT(*) FROM feedback").fetchone()[0] >= MAX_STORED:
                raise ApiError(409, "Der Briefkasten ist voll – bitte später noch einmal versuchen.")
            db.execute("INSERT INTO feedback (ts, kind, text, page) VALUES (?, ?, ?, ?)",
                       (int(time.time()), kind, text.strip(), page))

    def list(self) -> list:
        with self.db.connect() as db:
            rows = db.execute("SELECT id, ts, kind, text, page FROM feedback ORDER BY id DESC").fetchall()
        return [dict(row) for row in rows]

    def delete(self, number: object) -> None:
        if type(number) is not int:
            raise ApiError(400, "Welche Rückmeldung?")
        with self.db.transaction() as db:
            db.execute("DELETE FROM feedback WHERE id = ?", (number,))
