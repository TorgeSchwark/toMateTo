"""Die acht Stufen der Computergegner - mit Elo.

Jede Stufe hat eine Elo, die wie bei Spielern steigt und faellt: Wer gewinnt,
nimmt der Stufe etwas ab, wer verliert, gibt ihr etwas. Gemessen sind nur die
Abstaende zwischen den Stufen (Partien gegeneinander, siehe README); die
Zahlen sind so verschoben, dass die unterste bei 800 liegt; die oberste (etwa 2000)
ist vorsichtig geschaetzt, weil sie mit voller Rechenzeit mehr kann als im Test.
Gegen Menschen gibt es keine Eichung - wie ueberall bei Programmen.

Fuer Schach und fuer eigene Spiele fuehrt die Website getrennte Zahlen: Dieselbe
Stufe ist je nach Spiel verschieden stark.
"""

from __future__ import annotations

import math
import random
import time

from db import Database
from rules import rating_change

# (Schluessel, Name, Start-Elo). Die alten Namen der eigenen Spiele bleiben gueltig.
LADDER = (
    ("l1", "Neuling", 800),
    ("l2", "Anfänger", 950),
    ("l3", "Einsteiger", 1150),
    ("l4", "Mittel", 1350),
    ("l5", "Fortgeschritten", 1500),
    ("l6", "Stark", 1650),
    ("l7", "Sehr stark", 1800),
    ("l8", "Meister", 2000),
)
LEGACY = {"anfaenger": "l2", "mittel": "l4", "stark": "l8"}
KINDS = ("chess", "variant")
# Wie viel eine Partie gegen die Engine zaehlt: Menschen halb, die Stufe ein Sechstel
HUMAN_SHARE = 0.5
ENGINE_SHARE = 0.17
ANCHOR_SPAN = 250            # die Stufe bleibt nahe an der Eichung
MIN_HUMAN_MOVES = 6          # sonst zaehlt es nicht (kein Wegklicken nach drei Zuegen)

# Schach: Bedenkzeit als Anteil der vollen Zeit, dazu Zufall unter den besten Zuegen
# (Linien der Analyse): (Anteil, Linien, Rand in Hundertstel-Bauern, Waerme)
CHESS_STYLE = {
    "l1": (0.004, 6, 500, 220.0),
    "l2": (0.006, 5, 300, 120.0),
    "l3": (0.01, 4, 180, 60.0),
    "l4": (0.02, 3, 90, 30.0),
    "l5": (0.04, 0, 0, 0.0),
    "l6": (0.12, 0, 0, 0.0),
    "l7": (0.35, 0, 0, 0.0),
    "l8": (1.0, 0, 0, 0.0),
}
NAMES = {key: name for key, name, _ in LADDER}
START = {key: elo for key, _, elo in LADDER}


def normal(level: str) -> str:
    return LEGACY.get(level, level)


def pick_line(lines: list, margin: int, warmth: float, rng: random.Random) -> dict:
    """Waehlt unter den Linien eine mit Zufall: Zuege bis `margin` hinter dem
    besten, je schlechter desto seltener. Ein Matt in Reichweite wird immer gespielt."""
    def value(line):
        if not line.get("mate"):
            return line["score"]
        return (30000 - abs(line["score"]) * 10) if line["score"] > 0 else -30000 + abs(line["score"]) * 10

    best = max(lines, key=value)
    if best.get("mate") and best["score"] > 0:
        return best
    top = value(best)
    allowed = [line for line in lines if top - value(line) <= margin]
    weights = [math.exp(-(top - value(line)) / warmth) for line in allowed]
    return rng.choices(allowed, weights)[0]


class EngineRatings:
    def __init__(self, database: Database):
        self.db = database

    def table(self, kind: str) -> list:
        with self.db.connect() as db:
            have = {row["level"]: row for row in db.execute(
                "SELECT * FROM engine_ratings WHERE kind = ?", (kind,))}
        return [{"id": key, "name": name, "elo": round(have[key]["rating"]) if key in have else start,
                 "games": have[key]["games"] if key in have else 0} for key, name, start in LADDER]

    def rating(self, db, kind: str, level: str) -> float:
        row = db.execute("SELECT rating FROM engine_ratings WHERE kind = ? AND level = ?",
                         (kind, normal(level))).fetchone()
        return row["rating"] if row else float(START[normal(level)])

    def settle(self, db, user_id: int, kind: str, level: str, score: float, human_moves: int) -> int | None:
        """Wertet eine beendete Partie (in der Transaktion des Aufrufers): aendert die
        Elo des Spielers und der Stufe, gibt die Aenderung des Spielers zurueck -
        oder None, wenn nichts gewertet wird (Gast, zu kurz)."""
        level = normal(level)
        if level not in START or human_moves < MIN_HUMAN_MOVES:
            return None
        player = db.execute("SELECT rating, guest FROM users WHERE id = ? AND deleted = 0", (user_id,)).fetchone()
        if player is None or player["guest"]:
            return None
        engine = self.rating(db, kind, level)
        full = rating_change(round(player["rating"]), round(engine), score)
        human = round(full * HUMAN_SHARE)
        engine_change = -full * ENGINE_SHARE
        low, high = START[level] - ANCHOR_SPAN, START[level] + ANCHOR_SPAN
        new_engine = min(high, max(low, engine + engine_change))
        column = "draws" if score == 0.5 else "wins" if score == 1.0 else "losses"
        db.execute(f"UPDATE users SET rating = rating + ?, {column} = {column} + 1 WHERE id = ?", (human, user_id))
        db.execute("INSERT INTO engine_ratings (kind, level, rating, games) VALUES (?, ?, ?, 1) "
                   "ON CONFLICT(kind, level) DO UPDATE SET rating = ?, games = games + 1",
                   (kind, level, new_engine, new_engine))
        return human
