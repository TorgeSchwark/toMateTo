"""Elo-Wertung und wann eine Partie zu Ende ist.

Elo (Standardformel):
    erwartet = 1 / (1 + 10 ^ ((Gegner - ich) / 400))
    neu      = alt + K * (Ergebnis - erwartet)      Sieg 1, Remis 0.5, Niederlage 0
"""

from __future__ import annotations

START_RATING = 1000
K_FACTOR = 32
MAX_PLIES = 1000  # Notbremse, damit keine Partie endlos laeuft


def expected_score(rating: float, opponent: float) -> float:
    return 1.0 / (1.0 + 10.0 ** ((opponent - rating) / 400.0))


def rating_change(rating: int, opponent: int, score: float) -> int:
    """Gewinn oder Verlust von `rating`; der Gegner bekommt genau das Gegenteil."""
    return round(K_FACTOR * (score - expected_score(rating, opponent)))


def opposite(color: str) -> str:
    return "b" if color == "w" else "w"


def position_key(fen: str) -> str:
    return " ".join(fen.split()[:4])  # ohne Zugzaehler


def insufficient_material(fen: str) -> bool:
    pieces = [c.lower() for c in fen.split()[0] if c.isalpha() and c.lower() != "k"]
    return not pieces or (len(pieces) == 1 and pieces[0] in "bn")


def standard_outcome(state: dict, keys: list) -> tuple | None:
    """(Sieger 'w'/'b'/'' bei Remis, Grund) oder None, wenn es weitergeht.
    `keys` sind die Stellungsschluessel aller Stellungen inklusive der aktuellen."""
    if state["status"] == "checkmate":
        return opposite(state["turn"]), "checkmate"
    if state["status"] in ("stalemate", "no_pieces"):
        return "", "stalemate"
    if int(state["fen"].split()[4]) >= 100:
        return "", "50move"
    if keys and keys.count(keys[-1]) >= 3:
        return "", "repetition"
    if insufficient_material(state["fen"]):
        return "", "insufficient"
    if len(keys) > MAX_PLIES:
        return "", "move_limit"
    return None


def variant_outcome(state: dict, plies: int) -> tuple | None:
    if state["status"] == "checkmate":
        return opposite(state["turn"]), "checkmate"
    if state["status"] == "no_pieces":
        return opposite(state["turn"]), "no_pieces"
    if state["status"] == "stalemate":
        return "", "stalemate"
    if plies >= MAX_PLIES:
        return "", "move_limit"
    return None
