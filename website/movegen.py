"""Zugriff auf den allgemeinen Zuggenerator (variant_movegen, Programm vmg_cli).

Pro Anfrage wird das Programm einmal gestartet (wenige Millisekunden). So gibt
es keinen Zustand, der haengen bleiben kann, und eine neue Version des
Programms gilt sofort - ohne Neustart der Website.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"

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

    def run(self, request: str) -> dict:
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
        return data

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
