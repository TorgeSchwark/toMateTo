"""Das Engine-Turnier auf der Startseite: Partien, die vorher auf einem starken
Rechner gespielt und analysiert wurden (tournament_build.py). Der Server
rechnet dafuer nichts - er liefert nur Dateien aus.

    <Laufzeit>/tournament/index.json     Spiel, die vier Engines, alle Partien (Name, Ergebnis, Zuglaenge)
    <Laufzeit>/tournament/game-N.json    Zuege, Stellungen und Analyse einer Partie (N ab 1)

Jede Datei wird einmal gelesen und gepackt im Speicher gehalten, solange sie
sich nicht aendert; ein neues Turnier gilt deshalb ohne Neustart.
"""

from __future__ import annotations

import gzip
import json
import re
import threading
from pathlib import Path

GAME_FILE = re.compile(r"game-(\d{1,3})\.json")


class Tournament:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self._cache: dict = {}   # Dateiname -> (Stand, gepackte Bytes)
        self._lock = threading.Lock()

    def _packed(self, name: str) -> bytes | None:
        path = self.directory / name
        try:
            stat = path.stat()
        except OSError:
            return None
        mark = (stat.st_mtime_ns, stat.st_size)
        with self._lock:
            cached = self._cache.get(name)
            if cached and cached[0] == mark:
                return cached[1]
        try:
            packed = gzip.compress(path.read_bytes(), 6)
        except OSError:
            return None
        with self._lock:
            self._cache[name] = (mark, packed)
        return packed

    def index(self) -> dict:
        packed = self._packed("index.json")
        if packed is None:
            return {"ready": False}
        try:
            return {"ready": True, **json.loads(gzip.decompress(packed))}
        except ValueError:
            return {"ready": False}

    def game_packed(self, number: int) -> bytes | None:
        """Die Partie als gzip-Bytes, oder None."""
        return self._packed(f"game-{int(number)}.json")
