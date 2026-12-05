"""Die Info-Seite: ein persoenlicher Text zum Projekt und ein Bild.

Beides stellt der Betreiber auf der Admin-Seite ein. Der Text steht in der
Datenbank der Einstellungen (about.txt neben der Datenbank), das Bild als Datei
(about.img). Hochgeladen wird das Bild als Data-URL in JSON; geprueft werden
Typ (an den ersten Bytes, nicht am Namen) und Groesse. Ausgeliefert wird es
mit dem Typ, den wir selbst erkannt haben.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
from pathlib import Path

from errors import ApiError

MAX_TEXT = 12000
MAX_PHOTO = 180 * 1024   # die Seite verkleinert das Bild vor dem Hochladen (JSON-Grenze: 256 KB)
SIGNATURES = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"), (b"RIFF", "image/webp"))

DEFAULT_PARAGRAPHS = (
    "Hallo, ich bin der Entwickler von ToMateTo.",
    "ToMateTo ist mein Schach-Projekt: Eine Website, auf der man gegen eine selbst gebaute Engine spielt – und auf der man Schach umbauen kann. Eigene Figuren, andere Brettgrößen, Felder, die sich sperren lassen: Jeder kann ein neues Spiel erfinden und sofort spielen.",
    "Das Besondere: Der Computer lernt jedes neue Spiel selbst. Er spielt tausende Partien gegen sich selbst und merkt sich, was funktioniert (ein neuronales Netz, trainiert durch Self-Play). So kann er auch Figuren spielen, die es vorher nie gab – ohne dass ich ihm ihre Regeln erklären müsste.",
    "Gebaut habe ich das alles selbst, von der Zugerzeugung über die Suche bis zur Website. Sie läuft auf einem Raspberry Pi bei mir zu Hause.",
    "Viel Spaß beim Spielen und Erfinden!",
)
DEFAULT_TEXT = "\n\n".join(DEFAULT_PARAGRAPHS)


def detect_type(data: bytes) -> str | None:
    for signature, kind in SIGNATURES:
        if data.startswith(signature):
            if kind == "image/webp" and data[8:12] != b"WEBP":
                continue
            return kind
    return None


class About:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.text_file = self.directory / "about.txt"
        self.photo_file = self.directory / "about.img"

    def text(self) -> str:
        try:
            stored = self.text_file.read_text(encoding="utf-8")
        except OSError:
            return DEFAULT_TEXT
        return stored if stored.strip() else DEFAULT_TEXT

    def photo(self) -> tuple | None:
        """(Typ, Bytes) oder None."""
        try:
            data = self.photo_file.read_bytes()
        except OSError:
            return None
        kind = detect_type(data)
        return (kind, data) if kind else None

    def info(self) -> dict:
        photo = self.photo()
        return {"text": self.text(), "photo": bool(photo),
                "photo_version": hashlib.sha1(photo[1]).hexdigest()[:10] if photo else ""}

    def set_text(self, text: object) -> None:
        if not isinstance(text, str) or len(text) > MAX_TEXT:
            raise ApiError(400, "Der Text ist zu lang (höchstens 12000 Zeichen).")
        self._write(self.text_file, text.strip().encode("utf-8"))

    def set_photo(self, value: object) -> None:
        """value: eine Data-URL (data:image/jpeg;base64,...) - oder "", dann wird das Bild entfernt."""
        if value == "":
            self.photo_file.unlink(missing_ok=True)
            return
        if not isinstance(value, str) or not value.startswith("data:image/") or ";base64," not in value:
            raise ApiError(400, "Bitte ein Bild (JPEG, PNG oder WebP) auswählen.")
        try:
            data = base64.b64decode(value.split(";base64,", 1)[1], validate=True)
        except (binascii.Error, ValueError):
            raise ApiError(400, "Das Bild ist beschädigt.")
        if len(data) > MAX_PHOTO:
            raise ApiError(413, "Das Bild ist zu groß (höchstens 180 KB).")
        if detect_type(data) is None:
            raise ApiError(400, "Bitte ein Bild (JPEG, PNG oder WebP) auswählen.")
        self._write(self.photo_file, data)

    def _write(self, path: Path, data: bytes) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".new")
        temporary.write_bytes(data)
        os.replace(temporary, path)
