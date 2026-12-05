"""Sicherungen der Datenbank unter <Laufzeit>/data/backup/.

Einmal am Tag entsteht eine "auto-…"-Sicherung; davon bleiben die letzten
KEEP. Andere Dateien in dem Ordner (von Hand angelegt) werden nie geloescht.
Die Sicherungen liegen auf derselben Speicherkarte wie die Datenbank. Gegen
eine kaputte Karte hilft nur, sie auf der Admin-Seite herunterzuladen.
"""

from __future__ import annotations

import io
import os
import re
import sqlite3
import threading
import time
import zipfile
from pathlib import Path

from errors import ApiError

KEEP = 14
DAY = 24 * 3600
NAME = re.compile(r"[A-Za-z0-9._-]{1,120}\.db")

README = """Sicherung von ToMateTo.

tomateto.db  alle Konten, Spiele, Partien, Bewertungen und Einstellungen

Die Datei ist vertraulich (Passwort-Hashes der Konten).
Wiederherstellen: Dienst anhalten, die Datei nach website/runtime/data/
kopieren (die Dateien tomateto.db-wal und tomateto.db-shm dort entfernen),
Dienst starten.
"""


class Backups:
    def __init__(self, database_path: Path, keep: int = KEEP, log=print, clock=time.time):
        self.database_path = Path(database_path)
        self.folder = self.database_path.parent / "backup"
        self.keep, self.log, self.clock = keep, log, clock
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def list(self) -> list:
        """Neueste zuerst."""
        found = []
        if self.folder.is_dir():
            for path in self.folder.glob("*.db"):
                if NAME.fullmatch(path.name) and path.is_file():
                    info = path.stat()
                    found.append({"name": path.name, "size": info.st_size, "time": int(info.st_mtime),
                                  "automatic": path.name.startswith("auto-")})
        return sorted(found, key=lambda entry: (entry["time"], entry["name"]), reverse=True)

    def create(self, kind: str = "hand") -> str:
        """Ein in sich stimmiger Abzug, auch waehrend die Seite schreibt."""
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock()))
            name, number = f"{kind}-{stamp}.db", 2
            while (self.folder / name).exists():
                name, number = f"{kind}-{stamp}-{number}.db", number + 1
            temporary = self.folder / f".{name}.{os.getpid()}"
            os.close(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
            source = sqlite3.connect(str(self.database_path), timeout=30)
            target = sqlite3.connect(str(temporary))
            try:
                source.backup(target)
            finally:
                target.close()
                source.close()
            os.replace(temporary, self.folder / name)
            os.utime(self.folder / name, (self.clock(), self.clock()))
            return name

    def prune(self) -> None:
        for old in [entry for entry in self.list() if entry["automatic"]][self.keep:]:
            (self.folder / old["name"]).unlink(missing_ok=True)

    def run_if_due(self) -> str:
        """Die taegliche Sicherung, falls die letzte aelter als ein Tag ist."""
        newest = next((entry["time"] for entry in self.list() if entry["automatic"]), 0)
        if self.clock() - newest < DAY:
            return ""
        name = self.create("auto")
        self.prune()
        return name

    def start(self) -> None:
        def work():
            while True:
                try:
                    name = self.run_if_due()
                    if name:
                        self.log(f"Sicherung angelegt: {name}")
                except (OSError, sqlite3.Error) as error:
                    self.log(f"Sicherung fehlgeschlagen: {error}")
                if self._stop.wait(600):
                    return
        threading.Thread(target=work, name="backups", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def archive(self, name: str) -> bytes:
        """Die Sicherung als zip."""
        if not NAME.fullmatch(name) or name not in {entry["name"] for entry in self.list()}:
            raise ApiError(404, "not found")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
            bundle.write(self.folder / name, "tomateto.db")
            bundle.writestr("LIES MICH.txt", README)
        return buffer.getvalue()
