"""Zugriff auf den allgemeinen Zuggenerator (variant_movegen, Programm vmg_cli).

Pro neuer Anfrage wird das Programm einmal gestartet (wenige Millisekunden). So
gibt es keinen Zustand, der haengen bleiben kann, und eine neue Version des
Programms gilt sofort - ohne Neustart der Website. Die letzten Antworten bleiben
im Speicher: dieselbe Anfrage startet nichts mehr.
"""

from __future__ import annotations

import collections
import json
import os
import re
import subprocess
import threading
from pathlib import Path

START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
CACHE_BYTES = 8_000_000  # Anfragen und Antworten, die im Speicher bleiben


def random_960_fen(rng=None) -> str:
    """Chess960: Grundreihe gemischt (Laeufer auf verschiedenfarbigen Feldern, Koenig
    zwischen den Tuermen), beide Seiten gleich. Rochade ist hier ausgeschaltet."""
    import random
    rng = rng or random.SystemRandom()
    row = [""] * 8
    row[rng.choice((0, 2, 4, 6))] = "b"
    row[rng.choice((1, 3, 5, 7))] = "b"
    free = [i for i in range(8) if not row[i]]
    row[free.pop(rng.randrange(len(free)))] = "q"
    for i, piece in zip(sorted(rng.sample(free, 2)), ("n", "n")):
        row[i] = piece
    left = [i for i in range(8) if not row[i]]
    for i, piece in zip(left, "rkr"):
        row[i] = piece
    black = "".join(row)
    return f"{black}/pppppppp/8/8/8/8/PPPPPPPP/{black.upper()} w - - 0 1"

_FEN_FIELD = re.compile(r"[A-Za-z0-9/\-]+")
_UCI_MOVE = re.compile(r"[a-h][1-8][a-h][1-8][qrbn]?")
MAX_HISTORY = 2000
# Zahlenbereiche eines Zugs [von, nach, umwandlung, art]; bis 20x20 Felder
MOVE_RANGES = ((0, 399), (0, 399), (-1, 19), (0, 4))


class MovegenError(Exception):
    """Die Anfrage ist ungueltig (kaputte FEN, illegaler Zug, ...)."""


class MovegenUnavailable(Exception):
    """Der Zuggenerator selbst funktioniert nicht."""


def clean_fen(fen: object) -> str:
    """Prueft die FEN so streng, dass sie gefahrlos weitergereicht werden kann
    (an den Zuggenerator und als UCI-Zeile an die Engine)."""
    if not isinstance(fen, str) or len(fen) > 100:
        raise MovegenError("invalid fen")
    fields = fen.split()
    if not 2 <= len(fields) <= 6 or not all(_FEN_FIELD.fullmatch(f) for f in fields):
        raise MovegenError("invalid fen")
    fields += ["", "w", "-", "-", "0", "1"][len(fields):]
    for clock in fields[4:]:
        if not clock.isdigit() or len(clock) > 5:
            raise MovegenError("invalid fen")
    return " ".join(fields)


class Movegen:
    def __init__(self, binary: Path, timeout: float = 10.0):
        self.binary = Path(binary)
        self.timeout = timeout
        self._cache: collections.OrderedDict = collections.OrderedDict()  # Anfrage -> Antworttext
        self._cached = 0
        self._lock = threading.Lock()

    def run(self, request: str) -> dict:
        # Die Antwort haengt nur an der Anfrage (und am Programm). Dieselbe Stellung
        # fragen beide Spieler, beim Zug und bei jedem neuen Laden - dafuer nicht
        # jedes Mal neu starten.
        try:
            stamp = os.stat(self.binary)
        except OSError as error:
            raise MovegenUnavailable(f"cannot start {self.binary}: {error}")
        key = (stamp.st_ino, stamp.st_mtime_ns, stamp.st_size, request)
        with self._lock:
            text = self._cache.get(key)
            if text is not None:
                self._cache.move_to_end(key)
        if text is not None:
            return json.loads(text)  # jeder Aufrufer bekommt seine eigene Kopie
        try:
            done = subprocess.run([str(self.binary)], input=request, capture_output=True, text=True,
                                  timeout=self.timeout)
        except subprocess.TimeoutExpired:
            raise MovegenError("move generation took too long")
        except OSError as error:
            raise MovegenUnavailable(f"cannot start {self.binary}: {error}")
        try:
            data = json.loads(done.stdout)
        except ValueError:
            raise MovegenUnavailable(f"move generator failed (exit code {done.returncode})")
        if not data.get("ok"):
            raise MovegenError(str(data.get("error", "error")))
        self._remember(key, done.stdout)
        return data

    def _remember(self, key: tuple, text: str) -> None:
        size = len(key[-1]) + len(text)
        if size > CACHE_BYTES // 8:
            return
        with self._lock:
            if key in self._cache:
                return
            self._cache[key] = text
            self._cached += size
            while self._cached > CACHE_BYTES:
                old, answer = self._cache.popitem(last=False)
                self._cached -= len(old[-1]) + len(answer)

    def position(self, fen: str, move: str | None = None) -> dict:
        """Standardschach: Zustand der Stellung, wahlweise nach einem Zug.
        Ist der Zug nicht legal, gibt es MovegenError."""
        request = f"standard fen {clean_fen(fen)}"
        if move is not None:
            if not isinstance(move, str) or not _UCI_MOVE.fullmatch(move):
                raise MovegenError("illegal move")
            request += f" move {move}"
        return self.run(request + " go")

    def standard_state(self, history: list) -> dict:
        """Standardschach nach Zuegen [von, nach, umwandlung, art] (Brettansicht
        wie bei eigenen Spielen)."""
        return self.variant_state("standard", history)

    def variant_state(self, protocol: str, history: list) -> dict:
        """Eigene Variante (protocol von variants.to_protocol) nach den Zuegen
        in history: Liste von [von, nach, umwandlung, art]."""
        if not isinstance(history, list) or len(history) > MAX_HISTORY:
            raise MovegenError("bad move history")
        numbers = []
        for entry in history:
            if (not isinstance(entry, list) or len(entry) != 4
                    or not all(type(n) is int and low <= n <= high for n, (low, high) in zip(entry, MOVE_RANGES))):
                raise MovegenError("bad move history")
            numbers.extend(str(n) for n in entry)
        return self.run(f"{protocol} history {len(history)} {' '.join(numbers)} go")

    def perft(self, protocol: str, depth: int) -> int:
        return self.run(f"{protocol} perft {int(depth)} go")["nodes"]
