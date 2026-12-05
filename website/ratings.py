"""Spielarten bewerten - und daraus eine faire Bestenliste ("Schach 2.0").

Angemeldete geben einem eigenen Spiel anderer 1 bis 5 Sterne. Damit niemand
die Liste leicht faelschen kann, gilt:

  * Je Konto und Spiel eine Stimme (aenderbar, zuruecknehmbar).
  * Eigene Spiele kann man nicht bewerten, Standardschach auch nicht (es ist der
    Massstab, nicht der Kandidat).
  * Bewerten darf nur, wer das Spiel wirklich gespielt hat: eine Partie (gegen
    den Computer oder einen Mitspieler) mit mindestens MIN_OWN_MOVES eigenen
    Zuegen, oder eine regulaer beendete Partie (Matt, Patt ...) mit mindestens
    MIN_MOVES_FINISHED. "Allein ausprobieren" zaehlt nicht: der Server sieht es
    nicht.
  * Zuschauen reicht auch: ein eigenes Engine-Duell mit mindestens
    MIN_WATCHED_PLIES Halbzuegen. Spiele, die im Turnier auf der Startseite
    laufen, darf jedes Konto bewerten (das Zuschauen dort sieht der Server
    nicht).
  * Eine Stimme zaehlt erst, wenn das Konto VOTE_AGE_SECONDS alt ist
    (Standard 24 Stunden). Abgeben kann man sie sofort.
  * Der Wert ist ein gedaempfter Durchschnitt (Bayes): zu den echten Stimmen
    kommen PRIOR_VOTES gedachte Stimmen mit PRIOR_STARS Sternen. So macht eine
    einzige 5-Sterne-Stimme nur 3,33, zwanzig Stimmen mit 4,5 im Schnitt aber
    4,2.
  * In die Top 3 kommt nur, wer mindestens MIN_VOTES_TOP zaehlende Stimmen hat.
    Gleicher Wert: mehr Stimmen zuerst, danach das aeltere Spiel.

Alle Regeln werden beim Zaehlen geprueft, nicht nur beim Abgeben. Der Admin
kann die Stimmen eines Kontos entfernen.
"""

from __future__ import annotations

import json
import time

from db import Database
from errors import ApiError

MIN_OWN_MOVES = 6          # eigene Zuege in EINER Partie ...
MIN_MOVES_FINISHED = 2     # ... oder so viele in einer regulaer beendeten
MIN_WATCHED_PLIES = 12     # so viele Halbzuege eines eigenen Engine-Duells zaehlen als "angesehen"
VOTE_AGE_SECONDS = 24 * 3600
PRIOR_VOTES = 5
PRIOR_STARS = 3.0
MIN_VOTES_TOP = 3
TOP_COUNT = 3

# So endet eine Partie von selbst; Aufgeben und Abbrechen zaehlen nicht.
_NATURAL_ENDS = ("checkmate", "stalemate", "no_pieces", "repetition", "50move", "move_limit")

# (Konto, Spiel) fuer jede Partie, die fuers Bewerten reicht. Gegen den
# Computer steht die Spielnummer in der Partie, zwischen Konten in der Einladung.
_PLAYED = f"""
SELECT DISTINCT user_id, variant_id FROM (
    SELECT user_id, CAST(json_extract(variant, '$.variant_id') AS INTEGER) AS variant_id,
           (ply + (human_color = 'w')) / 2 AS own, status, reason
      FROM engine_games WHERE variant != ''
    UNION ALL
    SELECT matches.white_id, invites.variant_id, (matches.ply + 1) / 2, matches.status, matches.reason
      FROM matches JOIN invites ON invites.match_id = matches.id
    UNION ALL
    SELECT matches.black_id, invites.variant_id, matches.ply / 2, matches.status, matches.reason
      FROM matches JOIN invites ON invites.match_id = matches.id
)
WHERE own >= {MIN_OWN_MOVES}
   OR (own >= {MIN_MOVES_FINISHED} AND status = 'finished' AND reason IN ({",".join(f"'{r}'" for r in _NATURAL_ENDS)}))
"""

_WATCHED = f"""
SELECT DISTINCT user_id, CAST(json_extract(game, '$.variant_id') AS INTEGER) AS variant_id
  FROM duels WHERE game != '' AND ply >= {MIN_WATCHED_PLIES}
"""


def bayes_score(stars_sum: float, votes: int) -> float:
    return (stars_sum + PRIOR_VOTES * PRIOR_STARS) / (votes + PRIOR_VOTES)


def rules_text() -> dict:
    """Die Regeln in Zahlen - die Website zeigt sie an."""
    return {"min_own_moves": MIN_OWN_MOVES, "min_moves_finished": MIN_MOVES_FINISHED, "prior_votes": PRIOR_VOTES,
            "prior_stars": PRIOR_STARS, "min_votes_top": MIN_VOTES_TOP, "top_count": TOP_COUNT}


class Ratings:
    def __init__(self, database: Database, vote_age: int = VOTE_AGE_SECONDS, shown=None):
        self.db = database
        self.shown = shown or (lambda: set())   # Nummern der Spiele im Turnier
        self.vote_age = max(0, int(vote_age))

    # ------------------------------------------------------------ wer darf was

    @staticmethod
    def _played_pairs(db, user_id: int | None = None) -> set:
        both = f"SELECT * FROM ({_PLAYED}) UNION SELECT * FROM ({_WATCHED})"
        query, values = both, ()
        if user_id is not None:
            query, values = f"SELECT * FROM ({both}) WHERE user_id = ?", (user_id,)
        return {(row["user_id"], row["variant_id"]) for row in db.execute(query, values)}

    def _refusal(self, user_id: int, variant, played: set, shown: set) -> str:
        """Warum dieses Konto das Spiel nicht bewerten darf ("" = darf es)."""
        if variant["builtin"]:
            return "Standardschach ist der Maßstab und wird nicht bewertet."
        if variant["owner_id"] == user_id:
            return "Die eigenen Custom Games kann man nicht bewerten."
        if (user_id, variant["id"]) not in played and variant["id"] not in shown:
            return (f"Spiel es zuerst: eine Partie gegen den Computer oder einen Mitspieler mit mindestens "
                    f"{MIN_OWN_MOVES} eigenen Zügen (oder bis zum Ende).")
        return ""

    # ------------------------------------------------------------ abgeben

    def rate(self, user: dict, variant_id: int, stars: object) -> dict:
        """stars 1..5, 0 nimmt die Stimme zurueck."""
        if type(stars) is not int or not 0 <= stars <= 5:
            raise ApiError(400, "Bitte 1 bis 5 Sterne (0 nimmt die Stimme zurück).")
        now = int(time.time())
        shown = self.shown()
        with self.db.transaction() as db:
            variant = db.execute("SELECT * FROM variants WHERE id = ?", (variant_id,)).fetchone()
            if variant is None:
                raise ApiError(404, "Dieses Spiel gibt es nicht (mehr).")
            if stars == 0:
                db.execute("DELETE FROM variant_ratings WHERE variant_id = ? AND user_id = ?", (variant_id, user["id"]))
            else:
                refusal = self._refusal(user["id"], variant, self._played_pairs(db, user["id"]), shown)
                if refusal:
                    raise ApiError(403, refusal)
                db.execute(
                    "INSERT INTO variant_ratings (variant_id, user_id, stars, created, updated) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT (variant_id, user_id) DO UPDATE SET stars = excluded.stars, updated = excluded.updated",
                    (variant_id, user["id"], stars, now, now))
        return self.for_user(user["id"]).get(variant_id, self._empty())

    # ------------------------------------------------------------ zaehlen

    @staticmethod
    def _empty() -> dict:
        return {"votes": 0, "average": None, "score": round(bayes_score(0, 0), 2), "pending": 0, "rank": None,
                "mine": 0, "can_vote": False, "why_not": ""}

    def _votes(self, db) -> list:
        """Jede Stimme mit der Antwort auf "zaehlt sie?"."""
        played = self._played_pairs(db)
        shown = self.shown()
        now = time.time()
        rows = db.execute(
            "SELECT r.variant_id, r.user_id, r.stars, r.updated, u.name AS user_name, u.created AS user_created, "
            "v.builtin, v.owner_id, v.name AS variant_name FROM variant_ratings r "
            "JOIN users u ON u.id = r.user_id JOIN variants v ON v.id = r.variant_id").fetchall()
        votes = []
        for row in rows:
            if row["builtin"] or row["owner_id"] == row["user_id"]:
                why = "das eigene Custom Game oder Standardschach"
            elif (row["user_id"], row["variant_id"]) not in played and row["variant_id"] not in shown:
                why = "nicht gespielt"
            elif now - row["user_created"] < self.vote_age:
                why = "Konto noch zu neu"
            else:
                why = ""
            votes.append({**dict(row), "counts": not why, "why": why})
        return votes

    def standings(self) -> list:
        """Alle eigenen Spiele mit Wertung, in Reihenfolge der Bestenliste.
        rank ist nur gesetzt, wenn genug Stimmen zaehlen."""
        with self.db.connect() as db:
            variants = db.execute(
                "SELECT variants.*, users.name AS owner_name FROM variants "
                "LEFT JOIN users ON users.id = variants.owner_id WHERE builtin = 0").fetchall()
            votes = self._votes(db)
        tally: dict = {}
        for vote in votes:
            entry = tally.setdefault(vote["variant_id"], {"sum": 0, "votes": 0, "pending": 0})
            if vote["counts"]:
                entry["sum"] += vote["stars"]
                entry["votes"] += 1
            elif vote["why"] == "Konto noch zu neu":
                entry["pending"] += 1
        result = []
        for row in variants:
            entry = tally.get(row["id"], {"sum": 0, "votes": 0, "pending": 0})
            count = entry["votes"]
            result.append({"id": row["id"], "name": row["name"], "original": bool(row["original"]),
                           "owner": "" if row["original"] else row["owner_name"] or "",
                           "created": row["created"], "definition": row["definition"], "votes": count,
                           "pending": entry["pending"],
                           "average": round(entry["sum"] / count, 2) if count else None,
                           "score": round(bayes_score(entry["sum"], count), 2),
                           "_exact": bayes_score(entry["sum"], count)})
        result.sort(key=lambda g: (g["votes"] < MIN_VOTES_TOP, -g["_exact"], -g["votes"], g["created"], g["id"]))
        for position, game in enumerate(result, 1):
            game["rank"] = position if game["votes"] >= MIN_VOTES_TOP else None
            del game["_exact"]
        return result

    def for_user(self, user_id: int | None) -> dict:
        """{Spielnummer: Wertung, eigene Stimme, darf bewerten?}"""
        standings = self.standings()
        mine, played = {}, set()
        if user_id is not None:
            with self.db.connect() as db:
                mine = {row["variant_id"]: row["stars"] for row in db.execute(
                    "SELECT variant_id, stars FROM variant_ratings WHERE user_id = ?", (user_id,))}
                played = self._played_pairs(db, user_id)
                owners = {row["id"]: row for row in db.execute("SELECT id, owner_id, builtin FROM variants")}
        result = {}
        shown = self.shown()
        for game in standings:
            info = {key: game[key] for key in ("votes", "average", "score", "pending", "rank")}
            info.update(mine=mine.get(game["id"], 0), can_vote=False, why_not="Zum Bewerten bitte anmelden.")
            if user_id is not None:
                refusal = self._refusal(user_id, owners[game["id"]], played, shown)
                info.update(can_vote=not refusal, why_not=refusal)
            result[game["id"]] = info
        return result

    def top(self, count: int = TOP_COUNT) -> list:
        return [game for game in self.standings() if game["rank"] is not None][:count]

    def export_games(self, count: int = TOP_COUNT, fill: bool = True) -> list:
        """Fuer das Nachttraining: die Top-Spiele, nur mit ihren Regeln. Gibt
        es noch nicht genug mit ausreichend Stimmen, kann der Rest mit den
        naechstbesten aufgefuellt werden (sonst rechnete die Nacht umsonst)."""
        standings = self.standings()
        chosen = [g for g in standings if g["rank"] is not None][:count]
        if fill:
            rest = sorted((g for g in standings if g["rank"] is None),
                          key=lambda g: (-g["score"], -g["votes"], g["created"], g["id"]))
            chosen += rest[:max(0, count - len(chosen))]
        import variants  # hier, damit die Zaehlung ohne den Spieleditor nutzbar bleibt
        games = []
        for position, game in enumerate(chosen, 1):
            definition = variants.normalize(json.loads(game["definition"]))
            games.append({"position": position, "ranked": game["rank"] is not None, "name": definition["name"],
                          "pieces": [piece["name"] for piece in definition["pieces"]],
                          "rules": variants.to_protocol(definition)})
        return games

    # ------------------------------------------------------------ Admin

    def all_votes(self) -> list:
        with self.db.connect() as db:
            votes = self._votes(db)
        keys = ("variant_id", "variant_name", "user_id", "user_name", "stars", "updated", "counts", "why")
        return sorted(({key: vote[key] for key in keys} for vote in votes),
                      key=lambda v: (v["variant_name"].casefold(), v["user_name"].casefold()))

    def remove_votes(self, user_id: int) -> int:
        with self.db.connect() as db:
            return db.execute("DELETE FROM variant_ratings WHERE user_id = ?", (user_id,)).rowcount
