"""Lastregler: passt die Grenzen laufend an Besucherzahl und Zustand des
Rechners an, und notiert, wenn etwas Auffaelliges passiert.

Vier Lagen:
  ruhig   wenige online: viele Plaetze gegen die Engine
  normal  die eingestellten Werte (stauen sich Wartende, mehr Plaetze)
  viele   viele online: Rechenzeit fuer alle, die gegeneinander spielen
  heiss   Hitze, Drosselung, Ueberlast, wenig Speicher: Engine zurueckfahren

Laufende Partien werden nie abgebrochen - eine kleinere Grenze verhindert nur
neue (dafuer gibt es die Warteliste). Eingeschaltet wird der Regler auf der
Admin-Seite; was dort an Grenzen gespeichert ist, gilt als Obergrenze fuer die
Engine-Plaetze bzw. Ausgangswert fuer die Partien zwischen Spielern.
Gespeichert werden nur Anzahlen, keine Namen.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import system_info

INTERVAL = 15              # Sekunden zwischen zwei Blicken
ONLINE_SECONDS = 150       # so lange gilt ein Konto als anwesend
ENGINE_MOST = 12           # gemessen: 10 Engine-Spieler + 50 Partien blieben unter 65 Grad
ENGINE_CROWD = 6
ENGINE_HOT = 3
MATCHES_CROWD = 300
HOT_AT, COOL_AGAIN = 75.0, 68.0
CROWD_ONLINE, CROWD_ONLINE_END = 15, 10
CROWD_MATCHES, CROWD_MATCHES_END = 8, 6
QUIET_ONLINE = 5
SIGNUP_BURST = 5           # neue Konten in 10 Minuten
WAITING_ALERT = 5
REPEAT_SECONDS = 1800      # dieselbe Meldung hoechstens so oft
KEEP_EVENTS = 200
MODES = {"quiet": "ruhig", "normal": "normal", "crowd": "viele Besucher", "hot": "überlastet"}


def decide(m: dict, previous: str, base_games: int, base_matches: int, games_cap: int) -> tuple:
    """(Lage, Engine-Plaetze, Partien zwischen Spielern, Vorausrechnen erlaubt).
    Zum Verlassen einer Lage gelten niedrigere Schwellen, damit nichts flattert."""
    temperature = m.get("temperature") or 0.0
    cores = m.get("cores") or 4
    load = m.get("load") or 0.0
    strained = (temperature >= HOT_AT or m.get("throttled") or load > cores * 1.5
                or m.get("memory_free", 1 << 40) < 1_000_000_000)
    if strained or (previous == "hot" and (temperature >= COOL_AGAIN or load > cores)):
        return "hot", min(ENGINE_HOT, games_cap), base_matches, False
    crowd = previous == "crowd"
    if (m["online"] >= (CROWD_ONLINE_END if crowd else CROWD_ONLINE)
            or m["matches"] >= (CROWD_MATCHES_END if crowd else CROWD_MATCHES)):
        return "crowd", min(ENGINE_CROWD, games_cap), max(base_matches, MATCHES_CROWD), False
    if m["online"] <= QUIET_ONLINE:
        return "quiet", min(ENGINE_MOST, games_cap), base_matches, True
    queue = m.get("waiting", 0) > 0 and temperature < COOL_AGAIN
    return "normal", min(ENGINE_MOST if queue else base_games, games_cap), base_matches, True


class LoadController:
    def __init__(self, app, folder: Path, log=print):
        self.app = app
        self.file = Path(folder) / "load_events.jsonl"
        self.log = log
        self.mode = "normal"
        self.active = False
        self.measured: dict = {}
        self.limits: dict = {}
        self._said: dict = {}
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.base_games = app.engine_games.max_games
        self.base_matches = app.matches.max_live

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True, name="load-control").start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(INTERVAL):
            try:
                self.tick()
            except Exception as error:  # der Regler darf die Website nie stoeren
                self.log(f"Lastregler: {error}")

    def measure(self) -> dict:
        now = int(time.time())
        with self.app.storage.db.connect() as db:
            def count(query, *values):
                return db.execute(query, values).fetchone()[0]
            online = count("SELECT COUNT(*) FROM users WHERE deleted = 0 AND last_seen >= ?", now - ONLINE_SECONDS)
            signups = count("SELECT COUNT(*) FROM users WHERE guest = 0 AND created >= ?", now - 600)
            waiting = count("SELECT COUNT(*) FROM waitlist")
        load = system_info.snapshot(self.app.runtime_folder)
        memory = load.get("memory") or {}
        flags = load.get("throttled") or []
        return {"online": online, "signups_10min": signups, "waiting": waiting,
                "matches": self.app.matches.slots()["running"],
                "engine_games": self.app.engine_games.slots()["running"],
                "temperature": load.get("temperature"), "cores": load.get("cores"),
                "load": load["load"][0] if load.get("load") else 0.0,
                # nur was jetzt anliegt, nicht "seit dem Start"
                "throttled": any("seit dem Start" not in flag for flag in flags),
                **({"memory_free": memory["total"] - memory["used"]} if memory else {})}

    def tick(self, measured: dict | None = None) -> None:
        with self._lock:
            if not self.app.settings.get("auto_limits"):
                if self.active:  # gerade abgeschaltet: zurueck zu den festen Werten
                    self.active, self.mode = False, "normal"
                    self.app.engine_games.max_games = self.app.variant_games.max_games = self.base_games
                    self.app.variant_engine.max_sessions = self.base_games
                    self.app.matches.max_live = self.base_matches
                    self.app.apply_settings()
                self.measured = measured or self.measure()
                self._alerts(self.measured)
                return
            m = self.measured = measured or self.measure()
            cap = self.app.settings.stored("max_engine_games") or ENGINE_MOST
            base_games = self.app.settings.stored("max_engine_games") or self.base_games
            base_matches = self.app.settings.stored("max_matches") or self.base_matches
            previous = self.mode
            self.mode, games, matches, ponder = decide(m, previous, base_games, base_matches, cap)
            self.active = True
            self.app.engine_games.max_games = self.app.variant_games.max_games = games
            # nie unter die laufenden Partien: sonst verloere eine ihren Prozess
            self.app.variant_engine.max_sessions = max(games, m["engine_games"])
            self.app.matches.max_live = matches
            ponder = ponder and bool(self.app.settings.get("pondering")) and self.app.brain.ponderer is not None
            if self.app.brain.ponderer:
                self.app.brain.ponderer.enabled = ponder
            self.app.variant_engine.ponder_seconds = self.app.ponder_seconds if ponder else 0
            self.limits = {"engine_games": games, "matches": matches, "pondering": ponder}
            if self.mode != previous:
                self._note(f"Lage jetzt „{MODES[self.mode]}“ – Engine-Plätze {games}, "
                           f"Partien zwischen Spielern {matches}", m, self.mode in ("crowd", "hot"))
            self._alerts(m)

    def _alerts(self, m: dict) -> None:
        for key, hit, text in [
            ("signups", m.get("signups_10min", 0) >= SIGNUP_BURST,
             f"Viele neue Konten: {m.get('signups_10min')} in 10 Minuten"),
            ("waiting", m.get("waiting", 0) >= WAITING_ALERT,
             f"{m.get('waiting')} warten auf einen Platz gegen die Engine"),
            ("hot", (m.get("temperature") or 0) >= HOT_AT or m.get("throttled"),
             f"Der Rechner ist heiß oder gedrosselt ({m.get('temperature')} °C)")]:
            if hit and time.monotonic() - self._said.get(key, -REPEAT_SECONDS) >= REPEAT_SECONDS:
                self._said[key] = time.monotonic()
                self._note(text, m, True)

    def _note(self, text: str, m: dict, important: bool) -> None:
        event = {"time": int(time.time()), "text": text, "important": important, "online": m.get("online"),
                 "matches": m.get("matches"), "engine_games": m.get("engine_games"),
                 "temperature": m.get("temperature")}
        self.log(("LAST-ALARM: " if important else "Lastregler: ") + text)
        try:
            lines = (self.events() + [event])[-KEEP_EVENTS:]
            self.file.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.file.with_suffix(".tmp")
            temporary.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in lines), encoding="utf-8")
            temporary.replace(self.file)
        except OSError as error:
            self.log(f"Lastregler: Meldung nicht gespeichert ({error})")

    def events(self) -> list:
        try:
            return [json.loads(line) for line in self.file.read_text(encoding="utf-8").splitlines() if line]
        except (OSError, ValueError):
            return []

    def view(self) -> dict:
        """Fuer die Admin-Seite."""
        return {"active": self.active, "mode": MODES[self.mode], "measured": self.measured, "limits": self.limits,
                "events": self.events()[-15:][::-1]}
