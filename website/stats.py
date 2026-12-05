"""Nutzungsstatistik fuer die Admin-Seite.

Die Zeit auf der Seite wird aus den Nachfragen der Seiten gezaehlt: Solange
ein Tab sichtbar ist, fragt er alle paar Sekunden nach dem Stand
(/api/status). Gespeichert werden nur Summen je Tag - nie je Person und nie
mit einem Konto verknuepft. IP-Adressen stehen nur im Speicher (um Besuche zu
unterscheiden) und werden nie gespeichert.
"""

from __future__ import annotations

import collections
import json
import re
import threading
import time

PING_GAP = 15          # Nachfragen kommen alle 5 s; laengere Pausen zaehlen nicht
MAX_CREDIT = 10
VISIT_GAP = 30 * 60    # so lange weg: der naechste Aufruf ist ein neuer Besuch
FLUSH_AFTER = 30       # so oft werden die Summen gespeichert
DAY = 24 * 60 * 60
CLICK_NAME = re.compile(r"[A-Za-z0-9_:/ .\-]{1,50}")
MAX_NAMES = 300        # verschiedene Namen je Tag und Art (gegen Muell von aussen)


def day_of(moment: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(moment))


class Usage:
    def __init__(self, database, clock=time.time):
        self.db, self.clock = database, clock
        self._lock = threading.Lock()
        self._last: dict = {}
        self._seconds: dict = collections.defaultdict(float)  # (Tag, angemeldet 1/0)
        self._visits: dict = collections.defaultdict(int)     # Tag
        self._events: collections.Counter = collections.Counter()  # (Tag, Art, Name)
        self._flushed = clock()

    def ping(self, address: str, member: bool = False) -> None:
        now = self.clock()
        key = address
        with self._lock:
            if len(self._last) > 20000:
                self._last = {k: t for k, t in self._last.items() if now - t < VISIT_GAP}
            last = self._last.get(key)
            if last is None or now - last > VISIT_GAP:
                self._visits[day_of(now)] += 1
                self._events[(day_of(now), "hour", str(time.localtime(now).tm_hour))] += 1
            elif 0 < now - last <= PING_GAP:
                self._seconds[(day_of(now), 1 if member else 0)] += min(now - last, MAX_CREDIT)
            self._last[key] = now
            due = now - self._flushed >= FLUSH_AFTER
        if due:
            self.flush()

    def count(self, kind: str, name: str, amount: int = 1) -> None:
        with self._lock:
            if len(self._events) < 5000:
                self._events[(day_of(self.clock()), kind, name)] += amount

    def record(self, report: dict, pages) -> None:
        """Meldung eines Tabs: Seite, sichtbare Sekunden, Klicks. Ohne Absender."""
        page = report.get("page")
        if not isinstance(page, str) or page not in pages:
            return
        seconds = report.get("seconds")
        if type(seconds) is int and 0 < seconds <= 120:
            self.count("page_seconds", page, seconds)
        if report.get("view") is True:
            self.count("page_view", page)
        clicks = report.get("clicks")
        if isinstance(clicks, dict):
            for name, amount in list(clicks.items())[:40]:
                if CLICK_NAME.fullmatch(name) and type(amount) is int and 0 < amount <= 200:
                    self.count("click", page + " " + name, amount)

    def flush(self) -> None:
        with self._lock:
            seconds = {k: v for k, v in self._seconds.items() if v >= 1}
            for key, value in seconds.items():
                self._seconds[key] = value - int(value)
            visits, self._visits = dict(self._visits), collections.defaultdict(int)
            events, self._events = self._events, collections.Counter()
            self._flushed = self.clock()
        if not seconds and not visits and not events:
            return
        with self.db.transaction() as db:
            for (day, kind, name), count in events.items():
                if db.execute("UPDATE usage_events SET count = count + ? WHERE day = ? AND kind = ? AND name = ?",
                              (count, day, kind, name)).rowcount:
                    continue
                if db.execute("SELECT COUNT(*) FROM usage_events WHERE day = ? AND kind = ?",
                              (day, kind)).fetchone()[0] < MAX_NAMES:
                    db.execute("INSERT INTO usage_events (day, kind, name, count) VALUES (?, ?, ?, ?)",
                               (day, kind, name, count))
            for day, count in visits.items():
                db.execute("INSERT INTO usage_daily (day, visits) VALUES (?, ?) ON CONFLICT(day) "
                           "DO UPDATE SET visits = visits + excluded.visits", (day, count))
            for (day, member), value in seconds.items():
                whole = int(value)
                db.execute("INSERT INTO usage_daily (day, seconds, member_seconds) VALUES (?, ?, ?) "
                           "ON CONFLICT(day) DO UPDATE SET seconds = seconds + excluded.seconds, "
                           "member_seconds = member_seconds + excluded.member_seconds",
                           (day, whole, whole if member else 0))


def _results(rows) -> dict:
    """Partien gegen Engine oder Computer, Ergebnis aus Sicht des Spielers."""
    out = {"started": 0, "active": 0, "won": 0, "lost": 0, "draw": 0, "aborted": 0}
    for row in rows:
        out["started"] += row["n"]
        if row["status"] == "active":
            out["active"] += row["n"]
        elif row["status"] != "finished":
            out["aborted"] += row["n"]
        elif not row["winner"]:
            out["draw"] += row["n"]
        elif row["winner"] == row["human_color"]:
            out["won"] += row["n"]
        else:
            out["lost"] += row["n"]
    return out


def statistics(database, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    since = {days: now - days * DAY for days in (1, 7, 30)}
    first_day = {days: day_of(now - (days - 1) * DAY) for days in (1, 7, 30)}
    with database.connect() as db:
        one = lambda sql, *values: db.execute(sql, values).fetchone()[0] or 0

        accounts = {"total": one("SELECT COUNT(*) FROM users WHERE deleted = 0"),
                    "new_7": one("SELECT COUNT(*) FROM users WHERE created >= ? AND deleted = 0", since[7]),
                    "new_30": one("SELECT COUNT(*) FROM users WHERE created >= ? AND deleted = 0", since[30]),
                    **{f"active_{d}": one("SELECT COUNT(*) FROM users WHERE last_seen >= ?", since[d])
                       for d in (1, 7, 30)}}

        time_spent = {"total": one("SELECT SUM(seconds) FROM usage_daily"),
                      "members_total": one("SELECT SUM(member_seconds) FROM usage_daily"),
                      "visits_total": one("SELECT SUM(visits) FROM usage_daily"),
                      "counted_since": db.execute("SELECT MIN(day) FROM usage_daily").fetchone()[0]}
        for days in (1, 7, 30):
            time_spent[f"seconds_{days}"] = one("SELECT SUM(seconds) FROM usage_daily WHERE day >= ?", first_day[days])
            time_spent[f"visits_{days}"] = one("SELECT SUM(visits) FROM usage_daily WHERE day >= ?", first_day[days])

        grouped = "SELECT status, winner, human_color, COUNT(*) AS n FROM engine_games WHERE {} GROUP BY 1, 2, 3"
        engine = _results(db.execute(grouped.format("variant = ''")))
        computer = _results(db.execute(grouped.format("variant != ''")))

        matches = {"started": 0, "active": 0, "finished": 0, "aborted": 0, "white": 0, "black": 0, "draw": 0,
                   "custom": one("SELECT COUNT(*) FROM matches WHERE standard = 0")}
        for row in db.execute("SELECT status, winner, COUNT(*) AS n FROM matches GROUP BY 1, 2"):
            matches["started"] += row["n"]
            matches[row["status"] if row["status"] in ("active", "finished") else "aborted"] += row["n"]
            if row["status"] == "finished":
                matches[{"w": "white", "b": "black"}.get(row["winner"], "draw")] += row["n"]

        games = {"total": one("SELECT COUNT(*) FROM variants WHERE builtin = 0"),
                 "new_7": one("SELECT COUNT(*) FROM variants WHERE builtin = 0 AND created >= ?", since[7]),
                 "new_30": one("SELECT COUNT(*) FROM variants WHERE builtin = 0 AND created >= ?", since[30]),
                 "ratings": one("SELECT COUNT(*) FROM variant_ratings")}

        plays: collections.Counter = collections.Counter()
        for row in db.execute("SELECT variant FROM engine_games WHERE variant != ''"):
            try:
                game = json.loads(row["variant"])
                name = (game.get("definition") or {}).get("name") or game.get("name")
            except (ValueError, AttributeError):
                name = None
            if name:
                plays[(name, "computer")] += 1
        for row in db.execute("SELECT game_name, COUNT(*) AS n FROM matches WHERE standard = 0 GROUP BY 1"):
            plays[(row["game_name"], "players")] += row["n"]
        names = collections.Counter()
        for (name, _), count in plays.items():
            names[name] += count
        popular = [{"name": name, "computer": plays[(name, "computer")], "players": plays[(name, "players")]}
                   for name, _ in names.most_common(10)]

        days = {day_of(now - back * DAY): {"day": day_of(now - back * DAY), "accounts": 0, "games_created": 0,
                                           "games_played": 0, "minutes": 0, "visits": 0} for back in range(14)}
        oldest = now - 14 * DAY
        for table, field, where in (("users", "accounts", "1"), ("variants", "games_created", "builtin = 0"),
                                    ("engine_games", "games_played", "1"), ("matches", "games_played", "1")):
            for row in db.execute(f"SELECT created FROM {table} WHERE {where} AND created >= ?", (oldest,)):
                day = day_of(row["created"])
                if day in days:
                    days[day][field] += 1
        for row in db.execute("SELECT day, seconds, visits FROM usage_daily WHERE day >= ?", (min(days),)):
            if row["day"] in days:
                days[row["day"]]["minutes"] = round(row["seconds"] / 60)
                days[row["day"]]["visits"] = row["visits"]

    return {"accounts": accounts, "time": time_spent, "engine": engine, "computer": computer, "matches": matches,
            "games": games, "popular": popular, "days": list(days.values())}


def usage_report(database, days: int = 30, now: float | None = None) -> dict:
    """Alles fuer /admin/stats - ausschliesslich Summen."""
    now = time.time() if now is None else now
    days = max(1, min(days, 365))
    table = {}
    for back in range(days - 1, -1, -1):
        day = day_of(now - back * DAY)
        table[day] = {"day": day, "visits": 0, "seconds": 0, "views": 0, "clicks": 0, "accounts": 0,
                      "games_created": 0, "games_played": 0}
    first = min(table)
    pages: dict = collections.defaultdict(lambda: {"views": 0, "seconds": 0})
    clicks, hours = collections.Counter(), [0] * 24
    created_events: collections.Counter = collections.Counter()
    with database.connect() as db:
        for row in db.execute("SELECT day, seconds, visits FROM usage_daily WHERE day >= ?", (first,)):
            if row["day"] in table:
                table[row["day"]].update(visits=row["visits"], seconds=row["seconds"])
        for row in db.execute("SELECT day, kind, name, count FROM usage_events WHERE day >= ?", (first,)):
            day, kind, name, count = row["day"], row["kind"], row["name"], row["count"]
            if day not in table:
                continue
            if kind == "page_view":
                pages[name]["views"] += count
                table[day]["views"] += count
            elif kind == "page_seconds":
                pages[name]["seconds"] += count
            elif kind == "click":
                clicks[name] += count
                table[day]["clicks"] += count
            elif kind == "hour" and name.isdigit() and int(name) < 24:
                hours[int(name)] += count
            elif kind == "event":
                created_events[(day, name)] += count
        stored: collections.Counter = collections.Counter()
        oldest = now - days * DAY
        for source, field, where in (("users", "accounts", "1"), ("variants", "games_created", "builtin = 0"),
                                     ("engine_games", "games_played", "1"), ("matches", "games_played", "1")):
            for row in db.execute(f"SELECT created FROM {source} WHERE {where} AND created >= ?", (oldest,)):
                stored[(day_of(row["created"]), field)] += 1
        # Geloeschtes verschwindet aus den Tabellen, der Zaehler behaelt es: das Groessere gilt
        for day, entry in table.items():
            for field in ("accounts", "games_created", "games_played"):
                entry[field] = max(stored[(day, field)], created_events[(day, field)])

        engine: dict = collections.defaultdict(list)
        for row in db.execute("SELECT variant, status, winner, human_color FROM engine_games"):
            name = "Standardschach (Schach-Engine)"
            if row["variant"]:
                try:
                    game = json.loads(row["variant"])
                    name = (game.get("definition") or {}).get("name") or game.get("name") or "?"
                except (ValueError, AttributeError):
                    name = "?"
            engine[name].append({"status": row["status"], "winner": row["winner"],
                                 "human_color": row["human_color"], "n": 1})
        matches: dict = {}
        for row in db.execute("SELECT game_name, standard, status, winner FROM matches"):
            name = "Standardschach" if row["standard"] else row["game_name"]
            entry = matches.setdefault(name, {"name": name, "started": 0, "white": 0, "black": 0, "draw": 0})
            entry["started"] += 1
            if row["status"] == "finished":
                entry[{"w": "white", "b": "black"}.get(row["winner"], "draw")] += 1

    return {"days": list(table.values()), "hours": hours,
            "pages": sorted(({"page": k, **v} for k, v in pages.items()), key=lambda p: -p["seconds"]),
            "clicks": [{"page": k.split(" ", 1)[0], "button": k.split(" ", 1)[-1], "count": v}
                       for k, v in clicks.most_common(100)],
            "engine": sorted(({"name": k, **_results(v)} for k, v in engine.items()), key=lambda g: -g["started"]),
            "matches": sorted(matches.values(), key=lambda m: -m["started"])}
