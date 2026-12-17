#!/usr/bin/env python3
"""Die ToMateTo-Website: Konten, Partien gegeneinander und gegen die Engine,
eigene Spiele und Admin-Seite.

Nur Standardbibliothek. Engines laufen als eigene Prozesse (engine_pool.py)
und koennen im laufenden Betrieb ausgetauscht werden (deploy_engine.py oder
Admin-Seite); der Zuggenerator ebenso.

    python3 server.py [--port 8080]

Umgebungsvariablen (alle optional):
  TOMATETO_ADMIN_PASSWORD    Admin-Seite (Benutzer "admin"); ohne: gesperrt
  TOMATETO_MAX_ENGINE_GAMES  gleichzeitige Partien gegen die Engine (3)
  TOMATETO_ENGINE_IDLE_SECONDS  so lange ohne Zug, dann wird der Platz frei (900)
  TOMATETO_PONDER=1          vorausrechnen, solange ein Mensch nachdenkt
  TOMATETO_PONDER_THREADS    so viele Kerne dafuer (Kerne - 1)
  TOMATETO_PONDER_SECONDS    hoechstens so lange je Stellung (120)
  TOMATETO_IDLE_TRAINING=1   in der uebrigen Zeit eigene Spiele trainieren (nie von allein; sonst extern: game_pipeline.py)
  TOMATETO_COMPUTE           local | remote_first | remote_only: wer Zuege fuer eigene Spiele rechnet (siehe worker/README.md)
  TOMATETO_TRAINING_ALLOWED=0  auf diesem Rechner nie trainieren, auch nicht ueber die Admin-Seite
  TOMATETO_TRAINING_THREADS  Threads des Trainings (alle Kerne, niedrigste Prioritaet)
  TOMATETO_TRAINING_ROUNDS   Runden je Spiel (30)
  TOMATETO_CLAIM_AFTER_SECONDS  Sieg beanspruchen, wenn der Gegner so lange nicht zieht (259200)
  TOMATETO_MAX_MATCHES       gleichzeitige Partien zwischen Spielern (100)
  TOMATETO_MATCHES_PER_PLAYER  davon je Konto (5)
  TOMATETO_REGISTER_LIMIT    neue Konten je Absender und Stunde (10)
  TOMATETO_VOTE_AGE_SECONDS  erst so alte Konten zaehlen bei der Bestenliste (86400)
  TOMATETO_SECURE_COOKIES=1  hinter HTTPS: Cookie nur verschluesselt senden
  TOMATETO_TRUST_PROXY=1     ein Tunnel oder Proxy AUF DIESEM RECHNER: nur dessen Angaben gelten
                             (Absender aus X-Forwarded-For, "Secure"-Cookie bei X-Forwarded-Proto: https,
                             http wird auf https umgeleitet)
                             wer direkt aus dem Netz kommt, kann damit nichts vortaeuschen
  TOMATETO_DONATE_URL        PayPal-Link, solange auf der Admin-Seite keiner steht
  TOMATETO_PREVIEW=1         Vorschau neben der echten Seite: jede Anfrage braucht erst das Vorschau-Passwort
                             (preview_gate.py); die Pruefsumme steht in TOMATETO_PREVIEW_PASSWORD_HASH
                             (python3 preview_password.py), ohne sie bleibt alles gesperrt
"""

from __future__ import annotations

import argparse
import base64
import collections
import contextlib
import gzip
import hashlib
import hmac
import json
import os
import random
import re
import signal
import socket
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import config
import deploy_site
import preview_gate
import releases
import system_info
import variants
from accounts import verify_password
from accounts import GUEST_SESSION_SECONDS, SESSION_SECONDS, Accounts, public_user
from admin_guard import AdminGuard
from analysis import Analysis
from backups import Backups
from brain import PONDER_SECONDS, Brain, IdleTrainer, Ponderer, pipeline_command
from chess_analyst import ChessAnalyst
from db import Database
from donate import normalize_donate_link
from duels import Duels
from engine_games import IDLE_SECONDS, MAX_ENGINE_GAMES, EngineGames
from engine_pool import ENGINE_ID, EngineBusy, EngineError, EnginePool
from errors import ApiError
from matches import CLAIM_AFTER_SECONDS, LIVE_PER_PLAYER, MAX_LIVE_MATCHES, Matches
from load_control import LoadController
from movegen import Movegen, MovegenError, MovegenUnavailable
from ratings import VOTE_AGE_SECONDS, Ratings, rules_text
from site_settings import SiteSettings
from stats import Usage, statistics, usage_report
from profiles import Profiles
from puzzles import LEVEL_NAMES, Puzzles
from puzzle_rush import Rush
from contrib import Contrib
from remote_workers import WorkerHub
from engine_levels import EngineRatings
from social import Social
from storage import Storage
from variant_engine import DEFAULT_LEVEL, NO_COMPUTE, NoCompute, VariantEngine
from variant_engine_games import VariantEngineGames
from about import About
from tournament import Tournament
from waitlist import Waitlist
from feedback import Feedback

MAX_BODY = 256 * 1024
COOKIE = "tm_session"
HOST = re.compile(r"[A-Za-z0-9.\-]{1,253}(:\d{1,5})?")
HSTS = "max-age=15552000"  # ein halbes Jahr: der Browser nimmt dann von selbst https
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".js": "text/javascript; charset=utf-8"}
PAGES = {"/": "home.html", "/index.html": "home.html", "/chess": "index.html", "/play": "variants.html",
         "/variants": "variants.html", "/editor": "editor.html",
         "/lobby": "lobby.html", "/match": "match.html", "/account": "account.html", "/computer": "variants.html", "/local": "variants.html",
         "/top": "top.html", "/info": "info.html", "/about": "about.html", "/impressum": "legal.html",
         "/datenschutz": "legal.html", "/duels": "duels.html", "/analyse": "analysis.html",
         "/profile": "profile.html", "/friends": "friends.html", "/puzzles": "puzzles.html", "/rush": "rush.html", "/contribute": "contribute.html",
         "/puzzle-feedback": "puzzle_feedback.html"}
STATIC_FILES = {"common.css", "site.css", "site.js", "pieces.js", "pieceinfo.js", "board.js",
                "lang-en.js", "i18n.js", "levy.js", "review.js", "info.js", "engine-view.js", "waitlist.js"}
# Rechte, die der Betreiber einzelnen Konten gibt: Spalte -> Meldung ohne Recht
RIGHTS = {"can_duel": "Engine-Duelle sind für dein Konto nicht freigeschaltet.",
          "can_analyse": "Die Analyse ist für dein Konto nicht freigeschaltet."}
# Eigene Aufnahmen fuer den Levy-Modus statt der Vorlese-Stimme: Dateien wie
# <Laufzeit-Verzeichnis>/sounds/rook.mp3. Nur diese Namen werden ausgeliefert.
SOUND_NAMES = ("rook", "mate", "loss", "sponsor", "start", "check", "win")
SOUND_TYPES = {".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".wav": "audio/wav", ".m4a": "audio/mp4"}
MAX_SOUND = 4 * 1024 * 1024


def own_sounds(directory: Path) -> dict:
    """{Name: Datei} der vorhandenen eigenen Aufnahmen."""
    found = {}
    for name in SOUND_NAMES:
        for suffix in SOUND_TYPES:
            path = directory / (name + suffix)
            if path.is_file() and path.stat().st_size <= MAX_SOUND:
                found[name] = path
                break
    return found


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        sys.exit(f"{name} muss eine ganze Zahl sein.")


_static: dict = {}  # Pfad -> (Stand der Datei, Inhalt, gepackt, Kennzeichen)


def static_file(path: Path) -> tuple:
    """Eine Seite oder ein Skript aus dem Speicher; neu gelesen und gepackt wird nur,
    wenn sich die Datei geaendert hat."""
    stat = os.stat(path)
    stamp = (stat.st_mtime_ns, stat.st_size)
    entry = _static.get(path)
    if entry is None or entry[0] != stamp:
        body = path.read_bytes()
        entry = _static[path] = (stamp, body, gzip.compress(body, 9), hashlib.sha256(body).hexdigest()[:20])
    return entry


_versioned_pages: dict = {}  # (Kennzeichen der Seite, Kennzeichen der Dateien) -> (Inhalt, gepackt, Kennzeichen)
_ASSET_REF = re.compile(rb'/static/([A-Za-z0-9_.-]+\.(?:js|css))(?=["\'])')


def versioned_page(body: bytes, mark: str) -> tuple:
    """Die Seite mit Versionsnummer an jedem Skript und Stil (/static/x.css?v=...).
    Vor einem Cloudflare-Zwischenspeicher und dem Browser gilt so nach jedem Update
    sofort die neue Datei, ohne dass jemand etwas leeren muss."""
    marks = {}
    for match in _ASSET_REF.finditer(body):
        name = match.group(1).decode()
        if name != "config.js" and name not in marks:
            try:
                marks[name] = static_file(config.STATIC_DIR / name)[3]
            except OSError:
                pass
    key = (mark, tuple(sorted(marks.items())))
    entry = _versioned_pages.get(key)
    if entry is None:
        def add(match):
            name = match.group(1).decode()
            return match.group(0) + (b"?v=" + marks[name].encode() if name in marks else b"")
        text = _ASSET_REF.sub(add, body)
        if len(_versioned_pages) > 200:
            _versioned_pages.clear()
        entry = _versioned_pages[key] = (text, gzip.compress(text, 9), hashlib.sha256(text).hexdigest()[:20])
    return entry


class RateLimiter:
    """Hoechstens `limit` Ereignisse je Absender in `window` Sekunden."""

    def __init__(self, limit: int, window: float):
        self.limit, self.window = limit, window
        self._events: dict = collections.defaultdict(collections.deque)
        self._lock = threading.Lock()

    def _recent(self, key) -> collections.deque:
        if len(self._events) > 20000:  # Speicher begrenzen
            self._events.clear()
        events = self._events[key]
        while events and events[0] <= time.monotonic() - self.window:
            events.popleft()
        return events

    def check(self, key, message: str) -> None:
        with self._lock:
            if len(self._recent(key)) >= self.limit:
                raise ApiError(429, message)

    def record(self, key) -> None:
        with self._lock:
            self._recent(key).append(time.monotonic())

    def use(self, key, message: str) -> None:
        self.check(key, message)
        self.record(key)


def total_memory() -> int:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        return 0


def default_searches() -> int:
    """Gleichzeitige Engine-Suchen: mit mehr Kernen mehr (je 150-300 MB RAM)."""
    return max(2, (os.cpu_count() or 2) // 2)


def background_defaults() -> dict:
    """Ob ohne Einstellung vorausgerechnet und trainiert wird: auf Wunsch
    (TOMATETO_PONDER, TOMATETO_IDLE_TRAINING), sonst wenn die Maschine genug
    Kerne und RAM hat."""
    automatic = "1" if (os.cpu_count() or 2) >= 4 and total_memory() >= 3_000_000_000 else "0"
    mode = os.environ.get("TOMATETO_COMPUTE", "local")
    # Training startet nie von allein: Die Pipeline laeuft extern (game_pipeline.py auf dem Laptop)
    return {"pondering": os.environ.get("TOMATETO_PONDER", automatic) == "1",
            "idle_training": os.environ.get("TOMATETO_IDLE_TRAINING", "0") == "1",
            "compute_mode": mode if mode in ("local", "remote_first", "remote_only") else "local"}


def make_brain(runtime: Path, database: Database, pool: EnginePool, movegen: Movegen, log) -> Brain:
    """Beides steht bereit; ob es laeuft, bestimmen die Einstellungen."""
    cores = os.cpu_count() or 2
    ponderer = Ponderer(database, pool, movegen,
                        threads=env_int("TOMATETO_PONDER_THREADS", max(1, cores - 1)),
                        max_seconds=env_int("TOMATETO_PONDER_SECONDS", PONDER_SECONDS), log=log)
    trainer = None
    pipeline = config.REPO_DIR / "nnue-chess" / "generalized" / "pipeline.py"
    if os.environ.get("TOMATETO_TRAINING_ALLOWED") == "0":
        log("Training ist auf diesem Rechner gesperrt (TOMATETO_TRAINING_ALLOWED=0)")
    elif pipeline.is_file():
        command = pipeline_command(pipeline, runtime, env_int("TOMATETO_TRAINING_THREADS", cores),
                                   env_int("TOMATETO_TRAINING_ROUNDS", 30))
        trainer = IdleTrainer(command, pipeline.parent, runtime / "training.log",
                              busy=lambda: pool.foreground_searches() > 0, log=log)
    return Brain(ponderer, trainer)


class App:
    draining = False  # True: diese Version beendet nur noch laufende Anfragen
    preview = None    # PreviewGate, wenn TOMATETO_PREVIEW=1 (Vorschau mit Passwort)

    def __init__(self, runtime: Path, max_searches: int, log):
        self._active = 0
        self._active_lock = threading.Lock()
        self.sounds_dir = runtime / "sounds"
        database = Database(runtime / "data" / "tomateto.db")
        self.database = database
        self.usage = Usage(database)
        self.usage_limit = RateLimiter(30, 60)
        self.admin_hash_file = runtime / "data" / "admin.hash"
        self._admin_verified = None   # (Dateistand, sha256) des zuletzt geprueften Passworts
        self.admin_guard = AdminGuard()
        self.admin_check_lock = threading.Lock()  # sonst umgingen parallele Anfragen die Sperre
        self.movegen = Movegen(config.movegen_binary(runtime))
        self.storage = Storage(database)
        self.storage.ensure_builtin(variants.standard_chess())
        self.accounts = Accounts(database)
        self._guests_cleaned = time.time()
        self.waitlist = Waitlist(database)
        self.about = About(runtime / "data")
        self.feedback = Feedback(database)
        self.tournament = Tournament(runtime / "tournament")
        self.runtime_folder = runtime
        self._more_tournaments: dict = {}
        self.pool = EnginePool(runtime, self.movegen, max_searches=max_searches, log=log)
        self.matches = Matches(database, self.storage, self.movegen,
                               claim_after=env_int("TOMATETO_CLAIM_AFTER_SECONDS", CLAIM_AFTER_SECONDS),
                               max_live=env_int("TOMATETO_MAX_MATCHES", MAX_LIVE_MATCHES),
                               per_player=env_int("TOMATETO_MATCHES_PER_PLAYER", LIVE_PER_PLAYER))
        self.social = Social(database, self.storage, self.matches)
        self.profiles = Profiles(database, runtime / "data")
        self.puzzles = Puzzles(database, self.movegen, Path(os.environ.get("TOMATETO_PUZZLES_DIR") or Path(__file__).resolve().parent / "puzzles"))
        self.rush = Rush(database, self.puzzles)
        self.contrib = Contrib(database, self.puzzles, self.movegen)
        self.contrib_limit = RateLimiter(120, 600)
        self.engine_games = EngineGames(
            database, self.movegen, self.pool,
            max_games=env_int("TOMATETO_MAX_ENGINE_GAMES", MAX_ENGINE_GAMES),
            idle_seconds=env_int("TOMATETO_ENGINE_IDLE_SECONDS", IDLE_SECONDS))
        self.workers = WorkerHub(database, config.REPO_DIR, log)
        self.variant_engine = VariantEngine(runtime)
        self.variant_engine.remote = self.workers
        self.variant_engine.max_sessions = env_int("TOMATETO_MAX_ENGINE_GAMES", MAX_ENGINE_GAMES)
        self.variant_games = VariantEngineGames(self.engine_games, self.storage, self.variant_engine)
        self.engine_games.waitlist = self.variant_games.waitlist = self.waitlist
        self.engine_ratings = EngineRatings(database)
        self.engine_games.ratings = self.variant_games.ratings = self.engine_ratings
        self.analyst = ChessAnalyst(runtime)
        self.engine_games.analyst = self.analyst
        self.duels = Duels(database, self.movegen, self.pool, self.analyst, self.variant_engine, self.storage)
        self.analysis = Analysis(database, self.movegen, self.pool, self.analyst, self.variant_engine, self.duels)
        self.ratings = Ratings(database, vote_age=env_int("TOMATETO_VOTE_AGE_SECONDS", VOTE_AGE_SECONDS),
                               shown=self.tournament_variants)
        self.storage.set_setting("vote_age", str(self.ratings.vote_age))  # fuer export_top.py
        self.brain = make_brain(runtime, database, self.pool, self.movegen, log)
        self.runtime = runtime
        self.ponder_seconds = env_int("TOMATETO_PONDER_SECONDS", PONDER_SECONDS)
        self.settings = SiteSettings(self.storage, {
            "max_engine_games": self.engine_games.max_games,
            "engine_idle_minutes": max(1, round(self.engine_games.idle_seconds / 60)),
            "claim_hours": max(1, round(self.matches.claim_after / 3600)),
            "max_matches": self.matches.max_live,
            **background_defaults()})
        self.backups = Backups(runtime / "data" / "tomateto.db", log=log)
        self.load = LoadController(self, runtime / "data", log=log)  # merkt sich die Werte vom Start
        self.apply_settings()
        self.admin_password = os.environ.get("TOMATETO_ADMIN_PASSWORD", "")
        self.secure_cookies = os.environ.get("TOMATETO_SECURE_COOKIES") == "1"
        self.trust_proxy = os.environ.get("TOMATETO_TRUST_PROXY") == "1"
        self.preview = preview_gate.PreviewGate.from_env(os.environ)

        self.register_limit = RateLimiter(env_int("TOMATETO_REGISTER_LIMIT", 10), 3600)
        self.guest_limit = RateLimiter(env_int("TOMATETO_GUEST_LIMIT", 20), 3600)
        self.waitlist_limit = RateLimiter(120, 600)
        self.feedback_limit = RateLimiter(env_int("TOMATETO_FEEDBACK_LIMIT", 5), 600)
        self.login_by_client = RateLimiter(30, 300)  # nur Fehlversuche
        self.login_by_name = RateLimiter(8, 300)
        self.action_limit = RateLimiter(30, 600)     # Einladungen, neue Spiele
        self.puzzle_limit = RateLimiter(600, 600)    # Raetselzuege
        self.chat_limit = RateLimiter(40, 60)        # Nachrichten
        self.worker_limit = RateLimiter(10, 3600)    # neue Worker je Adresse
        self.friend_limit = RateLimiter(30, 600)     # Freundschaftsanfragen
        self.engine_limit = RateLimiter(40, 600)     # neue Engine-Partien
        self.vote_limit = RateLimiter(60, 600)       # Bewertungen
        self.check_limit = RateLimiter(240, 600)     # Aufbau pruefen im Editor
        self.review_limit = RateLimiter(900, 600)    # in Partien zurueckblaettern
        self.analysis_limit = RateLimiter(300, 600)  # Stellungen analysieren

    def apply_settings(self) -> None:
        """Die Einstellungen der Admin-Seite wirksam machen. Was dort nie
        gespeichert wurde, bleibt wie beim Start."""
        games = self.settings.stored("max_engine_games")
        if games is not None:
            self.engine_games.max_games = self.variant_games.max_games = games
            self.variant_engine.max_sessions = games
        idle = self.settings.stored("engine_idle_minutes")
        if idle is not None:
            self.engine_games.idle_seconds = self.variant_games.idle_seconds = idle * 60
        claim = self.settings.stored("claim_hours")
        if claim is not None:
            self.matches.claim_after = claim * 3600
        live = self.settings.stored("max_matches")
        if live is not None:
            self.matches.max_live = live
        self.variant_engine.compute = self.settings.get("compute_mode")
        if self.brain.trainer:
            self.brain.trainer.enabled = bool(self.settings.get("idle_training"))
        pondering = False
        if self.brain.ponderer:
            pondering = self.brain.ponderer.enabled = bool(self.settings.get("pondering"))
        # Wer vorausrechnet, tut es auch bei den eigenen Spielen
        self.variant_engine.ponder_seconds = self.ponder_seconds if pondering else 0

    # ------------------------------------------------------------ Konten

    def donate_url(self) -> str:
        stored = self.storage.get_setting("donate_url")
        if stored:
            return stored
        try:
            return normalize_donate_link(os.environ.get("TOMATETO_DONATE_URL", ""))
        except ApiError:
            return ""

    @contextlib.contextmanager
    def request_running(self):
        with self._active_lock:
            self._active += 1
        try:
            yield
        finally:
            with self._active_lock:
                self._active -= 1

    def active_requests(self) -> int:
        with self._active_lock:
            return self._active

    def levy_enabled(self) -> bool:
        """Den Levy-Modus gibt es nur, wenn er auf der Admin-Seite eingeschaltet ist."""
        return self.storage.get_setting("levy_mode") == "1"

    def sounds(self, request) -> dict:
        names = own_sounds(self.sounds_dir) if self.levy_enabled() else {}
        return {"files": {name: "/sounds/" + name for name in names}}

    def admin_configured(self) -> bool:
        return bool(self.admin_password) or self.admin_hash_file.is_file()

    def admin_password_ok(self, password: str) -> bool:
        if self.admin_password and hmac.compare_digest(password.encode(), self.admin_password.encode()):
            return True
        try:
            changed = self.admin_hash_file.stat().st_mtime_ns
            stored = self.admin_hash_file.read_text().strip()
        except OSError:
            return False
        # scrypt ist absichtlich langsam: das zuletzt richtige Passwort merken
        # wir uns (nur im Speicher, als Pruefsumme).
        mark = (changed, hashlib.sha256(password.encode()).hexdigest())
        if mark == self._admin_verified:
            return True
        if verify_password(password, stored):
            self._admin_verified = mark
            return True
        return False

    def admin_about(self, request) -> dict:
        """Text und Bild der Info-Seite."""
        body = request.body
        if "text" in body:
            self.about.set_text(body.get("text"))
        if "photo" in body:
            self.about.set_photo(body.get("photo"))
        return self.about.info()

    def send_feedback(self, request) -> dict:
        self.feedback_limit.check(request.client, "Du hast gerade schon mehrere Nachrichten geschickt – danke! Bitte warte ein paar Minuten.")
        self.feedback.add(request.body)
        self.feedback_limit.record(request.client)
        return {"ok": True}

    def admin_feedback(self, request) -> dict:
        if "delete" in request.body:
            self.feedback.delete(request.body["delete"])
        return {"items": self.feedback.list()}

    def admin_statistics(self, request) -> dict:
        self.usage.flush()
        return statistics(self.database)

    def admin_usage(self, request) -> dict:
        self.usage.flush()
        days = request.query.get("days", "30")
        return usage_report(self.database, int(days) if days.isdigit() and len(days) < 5 else 30)

    def report_usage(self, request) -> dict:
        self.usage_limit.use(("usage", request.client), "Zu viele Versuche – bitte kurz warten.")
        self.usage.record(request.body, PAGES)
        return {"ok": True}

    def status(self, request) -> dict:
        user = request.user
        result = {"user": None, "engine_games": self.engine_games.slots(), "invites": 0, "my_turn": 0,
                  "donate_url": self.donate_url(), "engine": self.pool.ready_info(), "top_list": True,
                  "levy": self.levy_enabled(), "registration_open": self.settings.get("registration_open"),
                  "notice": self.settings.get("notice"),
                  "compute_paused": self.settings.get("compute_mode") == "remote_only" and self.workers.capacity("vplay") <= 0}
        self.usage.ping(request.client, bool(user))
        if time.time() - self._guests_cleaned > 600:
            self._guests_cleaned = time.time()
            self.accounts.cleanup_guests()
        result["waiting"] = self.waitlist.count()
        if user:
            result["user"] = public_user(user)
            result["features"] = {"duels": bool(user["can_duel"]), "analysis": bool(user["can_analyse"])}
            result.update(self.matches.counts(user["id"]))
            result.update(self.social.counts(user["id"]))
            result["invite"] = self.matches.newest_invite(user["id"])
            result["theme"] = self.profiles.theme(user["id"])
            result["running_game"] = self.engine_games.running_for(user["id"])
        return result

    def _start_session(self, request, user_id: int, seconds: int = SESSION_SECONDS) -> dict:
        if request.token:
            self.accounts.logout(request.token)
        token = self.accounts.create_session(user_id, seconds)
        request.set_cookie(token, seconds, self.secure_cookies)
        return {"ok": True}

    def legal(self, request) -> dict:
        return {"impressum": self.settings.get("impressum"), "privacy": self.settings.get("privacy")}

    def register(self, request) -> dict:
        if not self.settings.get("registration_open"):
            raise ApiError(403, "Neue Konten sind zurzeit nicht möglich.")
        self.register_limit.use(request.client, "Zu viele neue Konten – bitte später noch einmal versuchen.")
        body = request.body
        user_id = self.accounts.register(body.get("name"), body.get("password"))
        return self._start_session(request, user_id)

    def guest(self, request) -> dict:
        """Als Gast spielen: nur ein Name, kein Passwort."""
        if not self.settings.get("registration_open"):
            raise ApiError(403, "Neue Konten sind zurzeit nicht möglich.")
        self.guest_limit.use(request.client, "Zu viele neue Gäste – bitte später noch einmal versuchen.")
        user_id = self.accounts.create_guest(request.body.get("name"))
        return self._start_session(request, user_id, GUEST_SESSION_SECONDS)

    def upgrade_guest(self, request) -> dict:
        self.accounts.upgrade_guest(request.user["id"], request.body.get("password"))
        return self._start_session(request, request.user["id"])

    def login(self, request) -> dict:
        typed = str(request.body.get("name", "")).strip().casefold()[:100]
        identifier = hashlib.sha256(typed.encode("utf-8")).hexdigest()
        wait = "Zu viele Fehlversuche – bitte ein paar Minuten warten."
        self.login_by_client.check(request.client, wait)
        self.login_by_name.check((request.client, identifier), wait)
        try:
            user_id = self.accounts.login(request.body.get("name"), request.body.get("password"))
        except ApiError:
            self.login_by_client.record(request.client)
            self.login_by_name.record((request.client, identifier))
            raise
        return self._start_session(request, user_id)

    @staticmethod
    def not_guest(request, message: str) -> None:
        if request.user["guest"]:
            raise ApiError(403, message)

    def logout(self, request) -> dict:
        if request.token:
            self.accounts.logout(request.token)
        request.set_cookie("", 0, self.secure_cookies)
        return {"ok": True}

    def account(self, request) -> dict:
        return public_user(request.user)

    def change_password(self, request) -> dict:
        key = ("password", request.user["id"])
        self.login_by_name.check(key, "Zu viele Fehlversuche – bitte ein paar Minuten warten.")
        try:
            self.accounts.change_password(request.user["id"], request.body.get("old"), request.body.get("new"),
                                          request.token)
        except ApiError as error:
            if error.status == 403:
                self.login_by_name.record(key)
            raise
        return {"ok": True}

    def delete_account(self, request) -> dict:
        key = ("password", request.user["id"])
        self.login_by_name.check(key, "Zu viele Fehlversuche – bitte ein paar Minuten warten.")
        delete_games = request.body.get("delete_games")
        if type(delete_games) is not bool:
            raise ApiError(400, "invalid setting")
        if request.user["guest"]:   # ein Gast hat kein Passwort: sofort weg
            self.accounts.remove_guest(request.user["id"])
        else:
            if not self.accounts.password_matches(request.user["id"], request.body.get("password")):
                self.login_by_name.record(key)
                raise ApiError(403, "Das Passwort ist falsch.")
            self.accounts.delete(request.user["id"], delete_games)
        self.profiles.delete(request.user["id"])
        request.set_cookie("", 0, self.secure_cookies)
        return {"ok": True}

    # ------------------------------------------------------------ eigene Spiele

    def _ratings_for(self, user) -> dict:
        ratings = self.ratings.for_user(user["id"] if user else None)
        if user and user["guest"]:
            for rating in ratings.values():
                rating.update(can_vote=False, why_not="Zum Bewerten brauchst du ein Konto mit Passwort.")
        return ratings

    def list_variants(self, request) -> dict:
        user_id = request.user["id"] if request.user else None
        games = self.storage.list_variants(user_id, definitions=True)
        ratings = self._ratings_for(request.user)
        for game in games:
            game["rating"] = ratings.get(game["id"])
            definition = game.pop("definition")
            game["training"] = self.variant_engine.training(variants.to_protocol(definition))
        return {"variants": games, "limits": self.storage.variant_limits(user_id)}

    def get_variant(self, request) -> dict:
        user_id = request.user["id"] if request.user else None
        variant = self.storage.get_variant(int(request.groups[0]), user_id)
        if variant is None:
            raise ApiError(404, "Dieses Spiel gibt es nicht (mehr).")
        if not variant["builtin"]:
            variant["rating"] = self._ratings_for(request.user).get(variant["id"])
        variant["training"] = self.variant_engine.training(variants.to_protocol(variant["definition"]))
        return variant

    def variant_insights(self, request) -> dict:
        """Figurenwerte, Heatmaps und Statistik eines trainierten Spiels."""
        variant = self.get_variant(request)
        report = self.variant_engine.insights(variants.to_protocol(variant["definition"]))
        if report is None:
            raise ApiError(404, "Für dieses Spiel gibt es noch keine Einblicke – sie entstehen beim Training.")
        return {"game": {"id": variant["id"], "name": variant["definition"]["name"], "builtin": variant["builtin"],
                         "definition": variant["definition"]}, "training": variant["training"], "report": report}

    # ------------------------------------------------------------ Bewertungen und Bestenliste

    def rate_variant(self, request) -> dict:
        self.not_guest(request, "Zum Bewerten brauchst du ein Konto mit Passwort.")
        self.vote_limit.use(request.user["id"], "Zu viele Bewertungen – bitte kurz warten.")
        return self.ratings.rate(request.user, int(request.groups[0]), request.body.get("stars"))

    def top_list(self, request) -> dict:
        games = self.ratings.standings()
        for game in games:
            definition = json.loads(game.pop("definition"))
            game.update(width=definition["width"], height=definition["height"],
                        pieces=[{"name": p["name"], "image": p["image"]} for p in definition["pieces"]])
        return {"games": games, "rules": {**rules_text(), "vote_age": self.ratings.vote_age}}

    def check_variant(self, request) -> dict:
        """Prueft einen Aufbau, ohne ihn zu speichern (der Editor fragt beim
        Bearbeiten nach)."""
        self.check_limit.use(request.client, "Zu viele Prüfungen – bitte kurz warten.")
        try:
            definition = variants.normalize(request.body, one_king=True)
        except variants.VariantError as error:
            return {"ok": False, "problems": [str(error)], "hints": []}
        report = variants.inspect_start(self.movegen, definition)
        return {"ok": not report["problems"], **report}

    def create_variant(self, request) -> dict:
        self.not_guest(request, "Zum Erstellen eigener Spiele brauchst du ein Konto mit Passwort.")
        self.action_limit.use(("variant", request.user["id"]), "Zu viele Versuche – bitte kurz warten.")
        definition = variants.normalize(request.body, one_king=True)
        variants.check_start(self.movegen, definition)
        number = self.storage.add_variant(definition, request.user["id"])
        self.usage.count("event", "games_created")
        return {"id": number}

    def delete_own_variant(self, request) -> dict:
        if not self.storage.delete_variant(int(request.groups[0]), owner_id=request.user["id"]):
            raise ApiError(404, "Das ist keines deiner Spiele.")
        return {"ok": True}

    def variant_state(self, request) -> dict:
        definition = self.get_variant(request)["definition"]
        # Lokal spielen mit 960: dieselbe Zahl ergibt immer dieselbe gemischte Aufstellung
        seed = request.body.get("chess960")
        mixed = type(seed) is int and 0 <= seed < 2 ** 31
        if mixed:
            definition = variants.chess960(definition, self.movegen, random.Random(seed))
        state = self.movegen.variant_state(variants.to_protocol(definition), request.body.get("moves", []))
        state.pop("ok", None)
        if mixed:
            state["definition"] = definition
        return state

    # ------------------------------------------------------------ Mensch gegen Mensch

    def players(self, request) -> dict:
        wanted = request.query.get("q", "").strip().casefold()[:30]
        found = self.accounts.players(request.user["id"], -1 if wanted else 1000)
        if wanted:
            found = [p for p in found if wanted in p["name"].casefold()]
        return {"players": found[:1000]}

    # ------------------------------------------------------------ Freunde, Nachrichten, Spielsuche

    def _full_profile(self, view: dict) -> dict:
        view["puzzle"] = self.puzzles.player(view["id"])
        view["rush"] = self.rush.stats(view["id"])
        view["stats"] = self.profiles.stats(view["id"])
        return view

    def profile_view(self, request) -> dict:
        return self._full_profile(self.profiles.view(request.user, int(request.groups[0])))

    def profile_update(self, request) -> dict:
        self.action_limit.use(("profile", request.user["id"]), "Zu viele Änderungen – bitte kurz warten.")
        return self._full_profile(self.profiles.update(request.user, request.body))

    def puzzle_games(self, request) -> dict:
        user = request.user
        return {"games": self.puzzles.games(), "player": self.puzzles.player(user["id"]) if user else None,
                "top": self.puzzles.top(20), "levels": self.puzzles.levels(), "level_names": LEVEL_NAMES}

    # ------------------------------------------------------------ Mithelfen (Hilfsprogramm)

    def contrib_pair(self, request) -> dict:
        self.contrib_limit.use(("pair", request.client), "Zu viele Anfragen – bitte kurz warten.")
        return self.contrib.pair_start(request.body.get("name"))

    def contrib_poll(self, request) -> dict:
        self.contrib_limit.use(("poll", request.client), "Zu viele Anfragen – bitte kurz warten.")
        return self.contrib.pair_poll(request.body.get("secret"))

    def contrib_approve(self, request) -> dict:
        self.contrib_limit.use(("approve", request.user["id"]), "Zu viele Versuche – bitte kurz warten.")
        return self.contrib.pair_approve(request.user, request.body.get("code"))

    def contrib_mine(self, request) -> dict:
        return {**self.contrib.mine(request.user), "leaders": self.contrib.leaders()}

    def contrib_revoke(self, request) -> dict:
        self.contrib.revoke(request.user, int(request.groups[0]))
        return {"ok": True}

    def contrib_leaders(self, request) -> dict:
        return {"leaders": self.contrib.leaders()}

    def contrib_games(self, request) -> dict:
        key = self.contrib.key(request.contrib_key)
        self.contrib_limit.use(("key", key["id"]), "Zu viele Anfragen – bitte kurz warten.")
        return self.contrib.games(key)

    def contrib_challenge(self, request) -> dict:
        key = self.contrib.key(request.contrib_key)
        self.contrib_limit.use(("key", key["id"]), "Zu viele Anfragen – bitte kurz warten.")
        return self.contrib.challenge(key)

    def contrib_challenge_answer(self, request) -> dict:
        key = self.contrib.key(request.contrib_key)
        self.contrib_limit.use(("key", key["id"]), "Zu viele Anfragen – bitte kurz warten.")
        return self.contrib.challenge_answer(key, request.body.get("id"), request.body.get("moves"))

    def contrib_puzzles(self, request) -> dict:
        key = self.contrib.key(request.contrib_key)
        self.contrib_limit.use(("key", key["id"]), "Zu viele Anfragen – bitte kurz warten.")
        return self.contrib.submit_puzzles(key, request.body.get("game"), request.body.get("puzzles"))

    def rush_overview(self, request) -> dict:
        return self.rush.overview(request.user)

    def rush_top(self, request) -> dict:
        query = request.query
        return {"rows": self.rush.top(query.get("game") or None, query.get("mode", "rush3"), query.get("period", "all"))}

    def rush_start(self, request) -> dict:
        self.puzzle_limit.use(("puzzle", request.user["id"]), "Zu viele Rätsel – bitte kurz warten.")
        return self.rush.start(request.user, request.body.get("game"), request.body.get("mode"))

    def rush_view(self, request) -> dict:
        return self.rush.view(request.user, int(request.groups[0]))

    def rush_action(self, request) -> dict:
        self.puzzle_limit.use(("puzzle", request.user["id"]), "Zu viele Rätsel – bitte kurz warten.")
        run_id, action = int(request.groups[0]), request.groups[1]
        if action == "move":
            return self.rush.move(request.user, run_id, request.body.get("move"))
        if action == "skip":
            return self.rush.skip(request.user, run_id)
        return self.rush.finish(request.user, run_id)

    def puzzle_at(self, request) -> dict:
        return self.puzzles.at(request.user, int(request.groups[0]), int(request.groups[1]))

    def puzzle_next(self, request) -> dict:
        self.puzzle_limit.use(("puzzle", request.user["id"]), "Zu viele Rätsel – bitte kurz warten.")
        return self.puzzles.next(request.user, request.body.get("game"), request.body.get("level"))

    def puzzle_view(self, request) -> dict:
        return self.puzzles.view(request.user, int(request.groups[0]))

    def puzzle_explore(self, request) -> dict:
        self.analysis_limit.use(request.user["id"], "Zu viele Analysen – bitte kurz warten.")
        spot = self.puzzles.explore(request.user, int(request.groups[0]), request.body.get("step"),
                                    request.body.get("line"))
        return self.analysis.explore(request.user, spot)

    def puzzle_action(self, request) -> dict:
        self.puzzle_limit.use(("puzzle", request.user["id"]), "Zu viele Rätsel – bitte kurz warten.")
        puzzle_id, action = int(request.groups[0]), request.groups[1]
        if action == "move":
            return self.puzzles.move(request.user, puzzle_id, request.body.get("move"))
        if action == "hint":
            return self.puzzles.hint(request.user, puzzle_id)
        return self.puzzles.give_up(request.user, puzzle_id)

    def friends(self, request) -> dict:
        return self.social.friends(request.user)

    def friend_request(self, request) -> dict:
        self.friend_limit.use(("friend", request.user["id"]), "Zu viele Anfragen – bitte kurz warten.")
        return self.social.request_friend(request.user, request.body.get("to"))

    def friend_answer(self, request) -> dict:
        return self.social.answer_friend(request.user, int(request.groups[0]), request.groups[1])

    def messages(self, request) -> dict:
        return {"conversations": self.social.conversations(request.user)}

    def message_thread(self, request) -> dict:
        try:
            after = int(request.query.get("after", "0"))
        except ValueError:
            after = 0
        return self.social.thread(request.user, int(request.groups[0]), after)

    def message_send(self, request) -> dict:
        self.chat_limit.use(("chat", request.user["id"]), "Du schreibst zu schnell – bitte kurz warten.")
        return self.social.send(request.user, int(request.groups[0]), request.body.get("body"))

    def seek(self, request) -> dict:
        self.action_limit.check(("seek", request.user["id"]), "Zu viele Suchen – bitte kurz warten.")
        return self.social.seek(request.user, request.body.get("variant_id"))

    def seek_stop(self, request) -> dict:
        return self.social.stop_seek(request.user)

    def overview(self, request) -> dict:
        return self.matches.overview(request.user)

    def invite(self, request) -> dict:
        self.action_limit.use(("invite", request.user["id"]), "Zu viele Einladungen – bitte kurz warten.")
        body = request.body
        return self.matches.invite(request.user, body.get("to"), body.get("variant_id"), body.get("color", "r"),
                                   body.get("slow", False), body.get("friendly", False),
                                   body.get("chess960", False), body.get("blind", False))

    def answer_invite(self, request) -> dict:
        return self.matches.answer(request.user, int(request.groups[0]), request.groups[1])

    def match_view(self, request) -> dict:
        return self.matches.view(request.user, int(request.groups[0]), request.query.get("v", ""))

    def match_move(self, request) -> dict:
        return self.matches.move(request.user, int(request.groups[0]), request.body.get("move"),
                                 request.body.get("ply"))

    def match_action(self, request) -> dict:
        return self.matches.action(request.user, int(request.groups[0]), request.groups[1],
                                   request.body.get("action"))

    # ------------------------------------------------------------ gegen die Engine

    def engine_current(self, request) -> dict:
        return {"game": self.engine_games.current(request.user), "slots": self.engine_games.slots()}

    def engine_create(self, request) -> dict:
        self.engine_limit.use(request.user["id"], "Zu viele neue Partien – bitte kurz warten.")
        return self.engine_games.create(request.user, request.body.get("color", "w"), request.body.get("level", "l8"),
                                        request.body.get("chess960") is True)

    # ---- Fremde Rechner als Worker (remote_workers.py)

    def worker_register(self, request) -> dict:
        self.worker_limit.use(request.client, "Zu viele Anmeldungen – bitte später noch einmal.")
        body = request.body
        return {**self.workers.register(body.get("name"), body.get("threads")), "code": self.workers.code()}

    def worker_poll(self, request) -> dict:
        body = request.body
        return self.workers.poll(request.worker_token, body.get("slots"), body.get("code"), body.get("kinds"),
                                 body.get("busy", 0))

    def worker_result(self, request) -> dict:
        body = request.body
        return self.workers.result(request.worker_token, body.get("id"), body.get("ok"), body.get("result"), body.get("error"))

    def admin_workers(self, request) -> dict:
        return {"workers": self.workers.listing(), "enabled": self.workers.enabled, "code": self.workers.code()}

    def admin_worker_action(self, request) -> dict:
        worker_id, action = int(request.groups[0]), request.groups[1]
        if action == "delete":
            self.workers.delete(worker_id)
        else:
            self.workers.approve(worker_id, action == "approve")
        return {"workers": self.workers.listing()}

    def engine_levels(self, request) -> dict:
        """Die Stufen der Computergegner mit ihrer aktuellen Elo."""
        return {"chess": self.engine_ratings.table("chess"), "variant": self.engine_ratings.table("variant")}

    def leaderboard(self, request) -> dict:
        """Bestenlisten: Spieler (Elo), Siege je Spiel, Computerstufen, Raetsel."""
        kind = request.query.get("kind", "players")
        game = request.query.get("game", "")[:60]
        if kind == "engines":
            return {"kind": kind, "rows": [{"name": f"{r['name']} (Schach)" if k == "chess" else r["name"], "rating": r["elo"],
                                             "games": r["games"]}
                                            for k in ("variant", "chess") for r in self.engine_ratings.table(k)]}
        if kind == "puzzles":
            return {"kind": kind, "rows": self.puzzles.top(50)}
        with self.storage.db.connect() as db:
            if kind == "wins":
                rows = db.execute(
                    "SELECT u.id, u.name, COUNT(*) AS wins FROM matches m JOIN users u ON u.id = "
                    "CASE m.winner WHEN 'w' THEN m.white_id ELSE m.black_id END "
                    "WHERE m.status = 'finished' AND m.winner IN ('w','b') AND u.deleted = 0 AND u.blocked = 0 "
                    "AND u.guest = 0 AND m.game_name = ? GROUP BY u.id ORDER BY wins DESC, u.id LIMIT 50", (game,)).fetchall()
                names = [r["game_name"] for r in db.execute(
                    "SELECT DISTINCT game_name FROM matches WHERE status = 'finished' ORDER BY game_name")]
                return {"kind": kind, "game": game, "games": names,
                        "rows": [{"id": r["id"], "name": r["name"], "wins": r["wins"]} for r in rows]}
            rows = db.execute(
                "SELECT id, name, rating, wins, losses, draws FROM users WHERE deleted = 0 AND blocked = 0 AND guest = 0 "
                "AND wins + losses + draws > 0 ORDER BY rating DESC, id LIMIT 50").fetchall()
        return {"kind": "players", "rows": [dict(r) for r in rows]}

    def engine_action(self, request) -> dict:
        game_id, action = int(request.groups[0]), request.groups[1]
        body = request.body
        if action == "move":
            return self.engine_games.move(request.user, game_id, body.get("move"), body.get("ply"))
        if action == "think":
            return self.engine_games.think(request.user, game_id, body.get("ply"))
        if action == "undo":
            return self.engine_games.undo(request.user, game_id)
        return self.engine_games.resign(request.user, game_id)

    # ------------------------------------------------------------ eigene Spiele gegen den Computer

    def position_at(self, request) -> dict:
        """Zurueckblaettern in einer eigenen Partie - nur ansehen."""
        self.review_limit.use(request.user["id"], "Zu schnell geblättert – bitte kurz warten.")
        kind, game_id, ply = request.groups[0], int(request.groups[1]), int(request.groups[2])
        games = {"matches": self.matches, "engine-game": self.engine_games, "variant-engine": self.variant_games}
        return games[kind].position_at(request.user, game_id, ply)

    def variant_engine_current(self, request) -> dict:
        return {"game": self.variant_games.current(request.user), "slots": self.variant_games.slots()}

    def variant_engine_info(self, request) -> dict:
        user_id = request.user["id"] if request.user else None
        return self.variant_games.info(user_id, int(request.groups[0]))

    def variant_engine_create(self, request) -> dict:
        self.engine_limit.use(request.user["id"], "Zu viele neue Partien – bitte kurz warten.")
        body = request.body
        return self.variant_games.create(request.user, body.get("variant_id"), body.get("color", "w"),
                                         body.get("level", DEFAULT_LEVEL), body.get("chess960") is True)

    def variant_engine_action(self, request) -> dict:
        game_id, action = int(request.groups[0]), request.groups[1]
        body = request.body
        if action == "move":
            return self.variant_games.move(request.user, game_id, body.get("move"), body.get("ply"))
        if action == "think":
            return self.variant_games.think(request.user, game_id, body.get("ply"))
        if action == "undo":
            return self.variant_games.undo(request.user, game_id)
        return self.variant_games.resign(request.user, game_id)

    # ------------------------------------------------------------ Warteliste

    def _waitlist_request(self, body: dict) -> dict:
        """Was gespielt werden soll - nur, damit die Seite es nach dem Warten
        gleich starten kann; der Server startet nichts von selbst."""
        kind = body.get("kind")
        if kind not in ("chess", "variant"):
            raise ApiError(400, "invalid request")
        variant_id, color, level = body.get("variant_id"), body.get("color", "w"), body.get("level", DEFAULT_LEVEL)
        if kind == "variant" and type(variant_id) is not int:
            raise ApiError(400, "invalid request")
        if color not in ("w", "b", "r") or not isinstance(level, str) or len(level) > 20:
            raise ApiError(400, "invalid request")
        return {"kind": kind, "variant_id": variant_id if kind == "variant" else None, "color": color, "level": level}

    def waitlist_status(self, request) -> dict:
        self.waitlist_limit.use(request.user["id"], "Zu oft gefragt – bitte kurz warten.")
        slots = self.engine_games.slots()
        return self.waitlist.status(request.user, slots["running"], slots["max"])

    def waitlist_join(self, request) -> dict:
        self.waitlist_limit.use(request.user["id"], "Zu oft gefragt – bitte kurz warten.")
        wanted = self._waitlist_request(request.body)
        slots = self.engine_games.slots()
        return self.waitlist.join(request.user, wanted, slots["running"], slots["max"])

    def waitlist_leave(self, request) -> dict:
        return self.waitlist.leave(request.user)

    # ------------------------------------------------------------ Turnier und Info-Seite

    def tournament_for(self, name: str):
        """"" ist das Hauptturnier; weitere liegen als <Laufzeit>/tournament-<name>."""
        if not name:
            return self.tournament
        if not re.fullmatch(r"[a-z0-9]{1,30}", name) or not (self.runtime_folder / f"tournament-{name}").is_dir():
            return None
        return self._more_tournaments.setdefault(name, Tournament(self.runtime_folder / f"tournament-{name}"))

    def tournament_variants(self) -> set:
        """Nummern der Spiele, die gerade in einem Turnier laufen."""
        names = [""] + [p.name[len("tournament-"):] for p in self.runtime_folder.glob("tournament-*")]
        titles = set()
        for name in names:
            tournament = self.tournament_for(name)
            title = tournament.index().get("title") if tournament else None
            if title:
                titles.add(title)
        found = set()
        with self.storage.db.connect() as db:
            for title in titles:
                row = db.execute("SELECT id FROM variants WHERE name = ? AND builtin = 0 "
                                 "ORDER BY original DESC, id LIMIT 1", (title,)).fetchone()
                if row:
                    found.add(row["id"])
        return found

    def is_original(self, name: str) -> bool:
        """Turniere, Raetsel und Co. gibt es nur fuer Original-Spiele: Standardschach und was der Betreiber freigibt."""
        with self.storage.db.connect() as db:
            return db.execute("SELECT 1 FROM variants WHERE name = ? AND (builtin = 1 OR original = 1)", (name,)).fetchone() is not None

    def admin_original(self, request) -> dict:
        variant_id, flag = int(request.groups[0]), request.groups[1] == "set"
        with self.storage.db.transaction() as db:
            changed = db.execute("UPDATE variants SET original = ? WHERE id = ? AND builtin = 0", (1 if flag else 0, variant_id)).rowcount
        if not changed:
            raise ApiError(404, "not found")
        return {"id": variant_id, "original": flag}

    def tournament_index(self, request) -> dict:
        chosen = self.tournament_for(request.query.get("t", ""))
        if chosen is None:
            raise ApiError(404, "not found")
        names = [""] + sorted(p.name[len("tournament-"):] for p in self.runtime_folder.glob("tournament-*"))
        others = []
        for name in names:
            tournament = self.tournament_for(name)
            index = tournament.index() if tournament else {}
            if index.get("ready") and (not name or self.is_original(index.get("title", name))):
                others.append({"id": name, "title": index.get("title", name)})
        index = chosen.index()
        return {**index, "tournaments": others} if index.get("ready") else index

    def about_page(self, request) -> dict:
        return self.about.info()

    # ------------------------------------------------------------ Engine-Duelle und Analyse

    @staticmethod
    def _allowed(request, right: str) -> dict:
        if not request.user.get(right):
            raise ApiError(403, RIGHTS[right])
        return request.user

    def duel_overview(self, request) -> dict:
        return self.duels.overview(self._allowed(request, "can_duel"))

    def duel_create(self, request) -> dict:
        user = self._allowed(request, "can_duel")
        self.action_limit.use(("duel", user["id"]), "Zu viele neue Duelle – bitte kurz warten.")
        return self.duels.create(user, request.body)

    def duel_view(self, request) -> dict:
        return self.duels.view(self._allowed(request, "can_duel"), int(request.groups[0]))

    def duel_position(self, request) -> dict:
        user = self._allowed(request, "can_duel")
        self.review_limit.use(user["id"], "Zu schnell geblättert – bitte kurz warten.")
        return self.duels.position_at(user, int(request.groups[0]), int(request.groups[1]))

    def duel_action(self, request) -> dict:
        user = self._allowed(request, "can_duel")
        duel_id = int(request.groups[0])
        if request.groups[1] == "stop":
            return self.duels.stop(user, duel_id)
        return self.duels.step(user, duel_id, request.body.get("ply"), request.body.get("delay"))

    def analysis_games(self, request) -> dict:
        return self.analysis.games(self._allowed(request, "can_analyse"))

    def analysis_info(self, request) -> dict:
        user = self._allowed(request, "can_analyse")
        self.review_limit.use(user["id"], "Zu schnell geblättert – bitte kurz warten.")
        return self.analysis.info(user, request.groups[0], int(request.groups[1]))

    def analysis_position(self, request) -> dict:
        user = self._allowed(request, "can_analyse")
        self.review_limit.use(user["id"], "Zu schnell geblättert – bitte kurz warten.")
        return self.analysis.position(user, request.groups[0], int(request.groups[1]), int(request.groups[2]))

    def analysis_run(self, request) -> dict:
        user = self._allowed(request, "can_analyse")
        self.analysis_limit.use(user["id"], "Zu viele Analysen – bitte kurz warten.")
        return self.analysis.analyse(user, request.groups[0], int(request.groups[1]), int(request.groups[2]))

    # ------------------------------------------------------------ Admin

    def admin_games(self, request) -> dict:
        return {"games": self.storage.list_games()}

    def admin_users(self, request) -> dict:
        return {"users": self.accounts.all_users()}

    def admin_ratings(self, request) -> dict:
        return {"votes": self.ratings.all_votes()}

    def admin_remove_votes(self, request) -> dict:
        user_id = request.body.get("user_id")
        if type(user_id) is not int:
            raise ApiError(400, "invalid id")
        return {"removed": self.ratings.remove_votes(user_id)}

    def admin_engines(self, request) -> dict:
        return {**self.pool.status(), "engine_games": self.engine_games.slots(), "background": self.brain.status()}

    def admin_activate(self, request) -> dict:
        engine_id = request.body.get("id")
        if not isinstance(engine_id, str) or not ENGINE_ID.fullmatch(engine_id):
            raise ApiError(400, "invalid id")
        ok, message = self.pool.activate_now(engine_id)
        if not ok:
            raise ApiError(409, message)
        return {"ok": True}

    def admin_delete_variant(self, request) -> dict:
        variant_id = request.body.get("id")
        if type(variant_id) is not int or not self.storage.delete_variant(variant_id):
            raise ApiError(404, "Spiel nicht gefunden (eingebaute lassen sich nicht löschen).")
        return {"ok": True}

    def admin_reset_password(self, request) -> dict:
        user_id = request.body.get("id")
        if type(user_id) is not int:
            raise ApiError(400, "invalid id")
        return {"password": self.accounts.reset_password(user_id)}

    @staticmethod
    def _user_id(request) -> int:
        user_id = request.body.get("id")
        if type(user_id) is not int:
            raise ApiError(400, "invalid id")
        return user_id

    def admin_user_features(self, request) -> dict:
        duels, analysis = request.body.get("duels"), request.body.get("analysis")
        many_games = request.body.get("many_games")
        if type(duels) is not bool or type(analysis) is not bool or type(many_games) not in (bool, type(None)):
            raise ApiError(400, "invalid setting")
        self.accounts.set_features(self._user_id(request), duels, analysis, many_games)
        return {"ok": True}

    def admin_block_user(self, request) -> dict:
        blocked = request.body.get("blocked")
        if type(blocked) is not bool:
            raise ApiError(400, "invalid setting")
        self.accounts.set_blocked(self._user_id(request), blocked)
        return {"ok": True}

    def admin_delete_user(self, request) -> dict:
        delete_games = request.body.get("delete_games")
        if type(delete_games) is not bool:
            raise ApiError(400, "invalid setting")
        self.accounts.delete(self._user_id(request), delete_games)
        return {"ok": True}

    def admin_backups(self, request) -> dict:
        return {"backups": self.backups.list(), "keep": self.backups.keep}

    def admin_create_backup(self, request) -> dict:
        return {"name": self.backups.create("hand")}

    def admin_system(self, request) -> dict:
        here = Path(__file__).resolve().parent
        return {**system_info.snapshot(self.runtime),
                "release": here.name if here.parent.name == "releases" else "",
                "previous": releases.read_pointer(self.runtime, "previous"),
                "supervised": bool(deploy_site.running(self.runtime)),
                "load_control": self.load.view(),
                "admin": self.admin_guard.status()}

    def admin_rollback(self, request) -> dict:
        """Zurueck zur Version davor. serve.py schaltet um; wird die alte nicht
        bereit, laeuft die jetzige weiter."""
        previous = releases.read_pointer(self.runtime, "previous")
        supervisor = deploy_site.running(self.runtime)
        if not previous or not supervisor or previous != request.body.get("release"):
            raise ApiError(409, "Zurzeit gibt es keine frühere Version, zu der man zurück kann.")
        current = releases.read_pointer(self.runtime)
        releases.write_pointer(self.runtime, "previous", current)
        releases.write_pointer(self.runtime, "current", previous)
        os.kill(supervisor["pid"], signal.SIGHUP)
        return {"release": previous}

    def admin_settings(self, request) -> dict:
        return {"donate_url": self.donate_url(), "levy_mode": self.levy_enabled(), **self.settings.all(),
                "live_matches": self.matches.slots()["running"],
                "available": {"pondering": self.brain.ponderer is not None,
                              "idle_training": self.brain.trainer is not None}}

    def admin_save_settings(self, request) -> dict:
        # nur was mitgeschickt wird: das eine Speichern loescht nicht das andere
        levy = request.body.get("levy_mode")
        if "levy_mode" in request.body and type(levy) is not bool:
            raise ApiError(400, "invalid setting")
        if request.body.get("idle_training") is True and self.brain.trainer is None:
            raise ApiError(409, "Auf diesem Rechner ist Training gesperrt.")
        donate = normalize_donate_link(request.body.get("donate")) if "donate" in request.body else None
        others = {k: v for k, v in request.body.items() if k not in ("donate", "levy_mode")}
        self.settings.save(others)   # prueft alles, bevor irgendetwas gespeichert wird
        if others:
            self.apply_settings()
            self.load.tick()  # der Regler soll nicht erst in einigen Sekunden wieder greifen
        if donate is not None:
            self.storage.set_setting("donate_url", donate)
        if "levy_mode" in request.body:
            self.storage.set_setting("levy_mode", "1" if levy else "0")
        return self.admin_settings(request)


# (Methode, Pfad, App-Methode, Zugang: public | user | admin)
ROUTES = [(method, re.compile(pattern), name, access) for method, pattern, name, access in [
    ("GET", r"/api/status", "status", "public"),
    ("GET", r"/api/sounds", "sounds", "public"),
    ("POST", r"/api/register", "register", "public"),
    ("POST", r"/api/login", "login", "public"),
    ("POST", r"/api/guest", "guest", "public"),
    ("POST", r"/api/account/upgrade", "upgrade_guest", "user"),
    ("GET", r"/api/tournament", "tournament_index", "public"),
    ("GET", r"/api/about", "about_page", "public"),
    ("GET", r"/api/waitlist", "waitlist_status", "user"),
    ("POST", r"/api/waitlist", "waitlist_join", "user"),
    ("POST", r"/api/waitlist/leave", "waitlist_leave", "user"),
    ("POST", r"/api/logout", "logout", "public"),
    ("GET", r"/api/account", "account", "user"),
    ("POST", r"/api/account/password", "change_password", "user"),
    ("POST", r"/api/account/delete", "delete_account", "user"),
    ("GET", r"/api/legal", "legal", "public"),

    ("GET", r"/api/variants", "list_variants", "public"),
    ("GET", r"/api/variants/(\d{1,9})", "get_variant", "public"),
    ("POST", r"/api/variants/(\d{1,9})/state", "variant_state", "public"),
    ("GET", r"/api/variants/(\d{1,9})/insights", "variant_insights", "public"),
    ("POST", r"/api/variants/check", "check_variant", "public"),
    ("POST", r"/api/variants", "create_variant", "user"),
    ("POST", r"/api/variants/(\d{1,9})/delete", "delete_own_variant", "user"),
    ("POST", r"/api/variants/(\d{1,9})/rate", "rate_variant", "user"),
    ("GET", r"/api/top", "top_list", "public"),

    ("GET", r"/api/players", "players", "user"),
    ("GET", r"/api/overview", "overview", "user"),
    ("GET", r"/api/profile/(\d{1,9})", "profile_view", "public"),
    ("POST", r"/api/profile", "profile_update", "user"),
    ("POST", r"/api/contrib/pair", "contrib_pair", "public"),
    ("POST", r"/api/contrib/pair/poll", "contrib_poll", "public"),
    ("POST", r"/api/contrib/pair/approve", "contrib_approve", "user"),
    ("GET", r"/api/contrib/mine", "contrib_mine", "user"),
    ("POST", r"/api/contrib/keys/(\d{1,9})/revoke", "contrib_revoke", "user"),
    ("GET", r"/api/contrib/leaders", "contrib_leaders", "public"),
    ("GET", r"/api/contrib/games", "contrib_games", "public"),
    ("GET", r"/api/contrib/challenge", "contrib_challenge", "public"),
    ("POST", r"/api/contrib/challenge", "contrib_challenge_answer", "public"),
    ("POST", r"/api/contrib/puzzles", "contrib_puzzles", "public"),
    ("GET", r"/api/rush", "rush_overview", "public"),
    ("GET", r"/api/rush/top", "rush_top", "public"),
    ("POST", r"/api/rush/start", "rush_start", "user"),
    ("GET", r"/api/rush/(\d{1,9})", "rush_view", "user"),
    ("POST", r"/api/rush/(\d{1,9})/(move|skip|finish)", "rush_action", "user"),
    ("GET", r"/api/puzzles", "puzzle_games", "public"),
    ("POST", r"/api/puzzles/next", "puzzle_next", "user"),
    ("GET", r"/api/puzzles/(\d{1,9})/at/(\d{1,3})", "puzzle_at", "user"),
    ("GET", r"/api/puzzles/(\d{1,9})", "puzzle_view", "user"),
    ("POST", r"/api/puzzles/(\d{1,9})/(move|hint|giveup)", "puzzle_action", "user"),
    ("POST", r"/api/puzzles/(\d{1,9})/explore", "puzzle_explore", "user"),
    ("GET", r"/api/friends", "friends", "user"),
    ("POST", r"/api/friends", "friend_request", "user"),
    ("POST", r"/api/friends/(\d{1,9})/(accept|decline|cancel|remove)", "friend_answer", "user"),
    ("GET", r"/api/messages", "messages", "user"),
    ("GET", r"/api/messages/(\d{1,9})", "message_thread", "user"),
    ("POST", r"/api/messages/(\d{1,9})", "message_send", "user"),
    ("POST", r"/api/seek", "seek", "user"),
    ("POST", r"/api/seek/stop", "seek_stop", "user"),
    ("POST", r"/api/invites", "invite", "user"),
    ("POST", r"/api/invites/(\d{1,9})/(accept|decline|cancel)", "answer_invite", "user"),
    ("GET", r"/api/matches/(\d{1,9})", "match_view", "user"),
    ("GET", r"/api/(matches|engine-game|variant-engine)/(\d{1,9})/at/(\d{1,4})", "position_at", "user"),
    ("POST", r"/api/matches/(\d{1,9})/move", "match_move", "user"),
    ("POST", r"/api/matches/(\d{1,9})/(resign|abort|claim|draw)", "match_action", "user"),

    ("GET", r"/api/engine-levels", "engine_levels", "public"),
    ("GET", r"/api/leaderboard", "leaderboard", "public"),
    ("POST", r"/api/worker/register", "worker_register", "public"),
    ("POST", r"/api/worker/poll", "worker_poll", "public"),
    ("POST", r"/api/worker/result", "worker_result", "public"),
    ("POST", r"/api/admin/variants/(\d{1,9})/original/(set|clear)", "admin_original", "admin"),
    ("GET", r"/api/admin/workers", "admin_workers", "admin"),
    ("POST", r"/api/admin/workers/(\d{1,9})/(approve|revoke|delete)", "admin_worker_action", "admin"),
    ("GET", r"/api/engine-game", "engine_current", "user"),
    ("POST", r"/api/engine-game", "engine_create", "user"),
    ("POST", r"/api/engine-game/(\d{1,9})/(move|think|undo|resign)", "engine_action", "user"),

    ("GET", r"/api/variant-engine", "variant_engine_current", "user"),
    ("GET", r"/api/variant-engine/info/(\d{1,9})", "variant_engine_info", "public"),
    ("POST", r"/api/variant-engine", "variant_engine_create", "user"),
    ("POST", r"/api/variant-engine/(\d{1,9})/(move|think|undo|resign)", "variant_engine_action", "user"),

    ("GET", r"/api/duels", "duel_overview", "user"),
    ("POST", r"/api/duels", "duel_create", "user"),
    ("GET", r"/api/duels/(\d{1,9})", "duel_view", "user"),
    ("GET", r"/api/duels/(\d{1,9})/at/(\d{1,4})", "duel_position", "user"),
    ("POST", r"/api/duels/(\d{1,9})/(step|stop)", "duel_action", "user"),
    ("GET", r"/api/analysis", "analysis_games", "user"),
    ("GET", r"/api/analysis/(match|engine|duel)/(\d{1,9})", "analysis_info", "user"),
    ("GET", r"/api/analysis/(match|engine|duel)/(\d{1,9})/at/(\d{1,4})", "analysis_position", "user"),
    ("POST", r"/api/analysis/(match|engine|duel)/(\d{1,9})/at/(\d{1,4})", "analysis_run", "user"),

    ("GET", r"/api/admin/games", "admin_games", "admin"),
    ("GET", r"/api/admin/users", "admin_users", "admin"),
    ("GET", r"/api/admin/ratings", "admin_ratings", "admin"),
    ("POST", r"/api/admin/ratings/remove", "admin_remove_votes", "admin"),
    ("GET", r"/api/admin/engines", "admin_engines", "admin"),
    ("GET", r"/api/admin/settings", "admin_settings", "admin"),
    ("GET", r"/api/admin/stats", "admin_statistics", "admin"),
    ("GET", r"/api/admin/usage", "admin_usage", "admin"),
    ("POST", r"/api/usage", "report_usage", "public"),
    ("POST", r"/api/admin/engines/activate", "admin_activate", "admin"),
    ("POST", r"/api/admin/variants/delete", "admin_delete_variant", "admin"),
    ("POST", r"/api/admin/users/reset-password", "admin_reset_password", "admin"),
    ("POST", r"/api/admin/settings", "admin_save_settings", "admin"),
    ("POST", r"/api/admin/about", "admin_about", "admin"),
    ("POST", r"/api/feedback", "send_feedback", "public"),
    ("GET", r"/api/admin/feedback", "admin_feedback", "admin"),
    ("POST", r"/api/admin/feedback", "admin_feedback", "admin"),
    ("POST", r"/api/admin/users/block", "admin_block_user", "admin"),
    ("POST", r"/api/admin/users/features", "admin_user_features", "admin"),
    ("POST", r"/api/admin/users/delete", "admin_delete_user", "admin"),
    ("GET", r"/api/admin/backups", "admin_backups", "admin"),
    ("POST", r"/api/admin/backups", "admin_create_backup", "admin"),
    ("GET", r"/api/admin/system", "admin_system", "admin"),
    ("POST", r"/api/admin/rollback", "admin_rollback", "admin"),
]]


class Request:
    """Das, was eine App-Methode von einer Anfrage sieht."""

    def __init__(self, client: str, token: str, query: dict, groups: tuple):
        self.client, self.token, self.query, self.groups = client, token, query, groups
        self.user: dict | None = None
        self.body: dict = {}
        self.headers: dict = {}
        self.https = False  # ueber den Tunnel verschluesselt gekommen
        self.worker_token = ""
        self.contrib_key = ""

    def set_cookie(self, token: str, max_age: int, secure: bool) -> None:
        self.headers["Set-Cookie"] = (f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"
                                      + ("; Secure" if secure or self.https else ""))


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ToMateTo"
        sys_version = ""
        protocol_version = "HTTP/1.1"
        timeout = 30  # haengende Verbindungen belegen nicht ewig einen Thread
        # Kopfzeilen und Inhalt gehen als zwei Pakete hinaus: ohne das wartet das
        # zweite auf die Bestaetigung des ersten (rund 40 ms je Antwort)
        disable_nagle_algorithm = True

        def log_message(self, fmt, *args):
            pass

        def _send(self, status: int, content_type: str, body: bytes, extra: dict | None = None) -> None:
            if app.draining:  # diese Version geht: Verbindung nicht behalten
                self.close_connection = True
            self.send_response(status)
            if status != HTTPStatus.NOT_MODIFIED:  # 304 hat keinen Inhalt
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
            if not (extra and "Cache-Control" in extra):
                self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            if self._forwarded_scheme() == "https":
                self.send_header("Strict-Transport-Security", HSTS)
            self.send_header("Referrer-Policy", "no-referrer")
            if app.preview is not None:  # eine Vorschau gehoert in keine Suchmaschine
                self.send_header("X-Robots-Tag", "noindex, nofollow, noarchive")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                             "style-src 'self' 'unsafe-inline'; img-src 'self' data:")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, data, status: int = 200, extra: dict | None = None) -> None:
            self._send(status, "application/json; charset=utf-8",
                       json.dumps(data, ensure_ascii=False).encode("utf-8"), extra)

        def _file(self, name: str) -> None:
            path = config.STATIC_DIR / name  # name stammt immer aus einer festen Liste
            try:
                _, body, packed, mark = static_file(path)
            except OSError:
                self._json({"error": "not found"}, 404)
                return
            if path.suffix == ".html":
                body, packed, mark = versioned_page(body, mark)
            # "no-cache": der Browser behaelt die Datei, fragt aber jedes Mal nach, ob
            # sie noch stimmt. Unveraendert kommt nur "304" zurueck, nach einem Update
            # gibt es nie eine alte Datei.
            zipped = "gzip" in self.headers.get("Accept-Encoding", "")
            etag = f'"{mark}-gz"' if zipped else f'"{mark}"'
            headers = {"Cache-Control": "no-cache", "ETag": etag, "Vary": "Accept-Encoding"}
            if etag in self.headers.get("If-None-Match", ""):
                self._send(HTTPStatus.NOT_MODIFIED, "", b"", headers)
            elif zipped:
                self._send(200, CONTENT_TYPES[path.suffix], packed, {**headers, "Content-Encoding": "gzip"})
            else:
                self._send(200, CONTENT_TYPES[path.suffix], body, headers)

        def _tournament_game(self, text: str) -> None:
            """Eine Turnierpartie: fertig gepackt, der Server rechnet nichts."""
            name, _, text = text.rpartition("/")
            chosen = app.tournament_for(name)
            packed = chosen.game_packed(int(text)) if chosen and text.isdigit() and len(text) <= 3 else None
            if packed is None:
                self._json({"error": "not found"}, 404)
            elif "gzip" in self.headers.get("Accept-Encoding", ""):
                self._send(200, "application/json; charset=utf-8", packed,
                           {"Content-Encoding": "gzip", "Cache-Control": "public, max-age=300", "Vary": "Accept-Encoding"})
            else:
                self._send(200, "application/json; charset=utf-8", gzip.decompress(packed))

        def _admin_ok(self) -> bool:
            header = self.headers.get("Authorization", "")
            if app.admin_configured() and header.startswith("Basic "):
                try:
                    user, _, password = base64.b64decode(header[6:], validate=True).decode("utf-8").partition(":")
                except (ValueError, UnicodeDecodeError):
                    user = password = ""
                client = self._client()
                with app.admin_check_lock:
                    wait = app.admin_guard.wait_seconds(client)
                    if not wait:
                        user_ok = hmac.compare_digest(user.encode(), b"admin")
                        if user_ok and app.admin_password_ok(password):
                            app.admin_guard.success(client)
                            return True
                        app.admin_guard.failure(client, hashlib.sha256(header.encode()).hexdigest())
                if wait:  # gesperrt: auch das richtige Passwort wird jetzt nicht geprueft
                    self._send(HTTPStatus.TOO_MANY_REQUESTS, "text/plain; charset=utf-8",
                               f"Zu viele falsche Admin-Passwoerter. Neuer Versuch in {(wait + 59) // 60} Minuten."
                               .encode(), {"Retry-After": str(wait)})
                    return False
                time.sleep(1.0)  # bremst Passwort-Raten
            self._send(HTTPStatus.UNAUTHORIZED, "text/plain; charset=utf-8", b"Anmeldung erforderlich.",
                       {"WWW-Authenticate": 'Basic realm="ToMateTo Admin", charset="UTF-8"'})
            return False

        def _read_body(self) -> dict:
            # Nur application/json: ein Formular auf einer fremden Seite kann
            # das nicht ohne Erlaubnis (CORS) senden.
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                raise ApiError(415, "expected application/json")
            length = self.headers.get("Content-Length", "")
            if not length.isdigit() or int(length) > MAX_BODY:
                raise ApiError(413, "request too large")
            try:
                data = json.loads(self.rfile.read(int(length)).decode("utf-8"))
            except (ValueError, UnicodeDecodeError, RecursionError):
                raise ApiError(400, "invalid json")
            if not isinstance(data, dict):
                raise ApiError(400, "invalid json")
            return data

        def _foreign_origin(self) -> bool:
            origin = self.headers.get("Origin")
            return bool(origin) and urlsplit(origin).netloc != self.headers.get("Host", "")

        def _from_proxy(self) -> bool:
            """Kommt die Anfrage vom Tunnel auf diesem Rechner?"""
            return app.trust_proxy and self.client_address[0] in ("127.0.0.1", "::1")

        def _forwarded_scheme(self) -> str:
            """"http" oder "https", wie der Besucher den Tunnel erreicht hat; sonst ""."""
            headers = getattr(self, "headers", None)
            return headers.get("X-Forwarded-Proto", "") if headers is not None and self._from_proxy() else ""

        def _redirected_to_https(self) -> bool:
            """Unverschluesselt ueber den Tunnel: auf https schicken, nichts
            weiter tun (so geht kein Passwort offen durchs Netz)."""
            if self._forwarded_scheme() != "http":
                return False
            self.close_connection = True  # ein Rumpf bleibt ungelesen
            host = self.headers.get("Host", "")
            if not HOST.fullmatch(host):
                self._json({"error": "bad request"}, 400)
            else:
                self._send(HTTPStatus.PERMANENT_REDIRECT, "text/plain; charset=utf-8", b"",
                           {"Location": "https://" + host + self.path})
            return True

        def _client(self) -> str:
            if self._from_proxy():
                forwarded = self.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
                if forwarded:
                    return forwarded
            return self.client_address[0]

        def _preview_ok(self) -> bool:
            """Vorschau: ohne Anmeldung gibt es nur das Passwortformular (preview_gate.py)."""
            return app.preview is None or preview_gate.allow(self, app.preview)

        def _token(self) -> str:
            for part in self.headers.get("Cookie", "").split(";"):
                name, _, value = part.strip().partition("=")
                if name == COOKIE:
                    return value
            return ""

        def _api(self, method: str, path: str, query: dict) -> None:
            for route_method, pattern, name, access in ROUTES:
                match = pattern.fullmatch(path)
                if match and route_method == method:
                    break
            else:
                self.close_connection = self.close_connection or method == "POST"
                self._json({"error": "not found"}, 404)
                return
            request = Request(self._client(), self._token(), query, match.groups())
            request.https = self._forwarded_scheme() == "https"
            request.worker_token = self.headers.get("X-Worker-Token", "")[:80]
            request.contrib_key = self.headers.get("X-Contrib-Key", "")[:80]
            if access == "admin":
                if method == "POST":
                    self.close_connection = True  # falls der Rumpf nicht gelesen wird
                if not self._admin_ok():
                    return
                # Der Browser schickt das Admin-Passwort auch bei Anfragen von
                # fremden Seiten mit - diesen Header koennen die nicht setzen.
                if method == "POST" and self.headers.get("X-Requested-With") != "tomateto":
                    self._json({"error": "forbidden"}, 403)
                    return
            try:
                if method == "POST":
                    try:
                        if self._foreign_origin():
                            raise ApiError(403, "forbidden")
                        request.body = self._read_body()
                    except ApiError:
                        self.close_connection = True  # Rumpf evtl. ungelesen
                        raise
                    if access == "admin":
                        self.close_connection = False
                if access != "admin":
                    request.user = app.accounts.user_for_token(request.token)
                    if access == "user" and request.user is None:
                        raise ApiError(401, "Bitte zuerst anmelden.")
                result = getattr(app, name)(request)
                self._json(result, extra=request.headers)
            except ApiError as error:
                self._json({"error": str(error), **({"code": error.code} if error.code else {})}, error.status)
            except (variants.VariantError, MovegenError) as error:
                self._json({"error": str(error)}, 400)
            except EngineError as error:
                # ins Protokoll: ein abgestuerztes Engine-Programm sah man sonst nur im Browser
                if not isinstance(error, (EngineBusy, NoCompute)):
                    print(f"engine error on {method} {path}: {error}", file=sys.stderr, flush=True)
                self._json({"error": str(error), **({"code": "no_compute"} if isinstance(error, NoCompute) else {})}, 503)
            except MovegenUnavailable as error:
                print(f"movegen: {error}", file=sys.stderr, flush=True)
                self._json({"error": "Der Zuggenerator ist nicht verfügbar."}, 500)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            except Exception as error:  # eine Anfrage darf den Server nie mitreissen
                print(f"internal error on {method} {path}: {error!r}", file=sys.stderr, flush=True)
                self._json({"error": "internal error"}, 500)

        def handle_one_request(self):
            super().handle_one_request()

        def do_HEAD(self):
            with app.request_running():
                if not self._redirected_to_https() and self._preview_ok():
                    self._head()

        def do_GET(self):
            with app.request_running():
                if not self._redirected_to_https() and self._preview_ok():
                    self._get()

        def do_POST(self):
            with app.request_running():
                if not self._redirected_to_https() and self._preview_ok():
                    self._api("POST", urlsplit(self.path).path, {})

        def _worker_file(self, relative: str) -> None:
            """Ein trainiertes Netz fuer einen freigegebenen Worker."""
            if not app.workers.known(self.headers.get("X-Worker-Token", "")[:80]):
                self._json({"error": "forbidden"}, 403)
                return
            base = (app.runtime_folder / "variant_nets").resolve()
            target = (base / relative).resolve()
            if not relative or base not in target.parents or not target.is_file() or target.stat().st_size > 400_000_000:
                self._json({"error": "not found"}, 404)
                return
            self._send(200, "application/octet-stream", target.read_bytes())

        def _head(self):
            url = urlsplit(self.path)
            if url.path in PAGES:
                self._file(PAGES[url.path])
            else:
                self._json({}, 404)

        def _get(self):
            url = urlsplit(self.path)
            path = url.path
            if path in PAGES:
                self._file(PAGES[path])
            elif path == "/favicon.ico":
                self._send(200, "image/x-icon", (Path(__file__).resolve().parent / "static" / "favicon.ico").read_bytes(),
                           {"Cache-Control": "public, max-age=86400"})
            elif path == "/static/config.js":
                # Einstellungen, die die Seiten schon beim Laden brauchen
                settings = json.dumps({"levy": app.levy_enabled()})
                self._send(200, CONTENT_TYPES[".js"], f"window.SITE_CONFIG={settings};\n".encode())
            elif path.startswith("/static/") and path[8:] in STATIC_FILES:
                self._file(path[8:])
            elif path.startswith("/api/tournament/game/"):
                self._tournament_game(path[len("/api/tournament/game/"):])
            elif path.startswith("/profile/avatar/") and path[16:].isdigit():
                picture = app.profiles.avatar(int(path[16:]))
                if picture is None:
                    self._json({"error": "not found"}, 404)
                else:  # ?v= aendert sich mit dem Bild
                    self._send(200, picture[0], picture[1], {"Cache-Control": "public, max-age=3600"})
            elif path == "/worker/net":
                self._worker_file(parse_qs(url.query).get("path", [""])[0])
            elif path == "/about/photo":
                photo = app.about.photo()
                if photo is None:
                    self._json({"error": "not found"}, 404)
                else:  # der Name aendert sich mit dem Bild (?v=), darum darf es der Browser behalten
                    self._send(200, photo[0], photo[1], {"Cache-Control": "public, max-age=3600"})
            elif path.startswith("/sounds/"):
                sound = own_sounds(app.sounds_dir).get(path[8:]) if app.levy_enabled() else None  # nur feste Namen
                if sound is None:
                    self._json({"error": "not found"}, 404)
                else:
                    self._send(200, SOUND_TYPES[sound.suffix], sound.read_bytes())
            elif path == "/download/ToMateTo-Helfer.exe":   # das Mithelfen-Programm (liegt bei den Laufzeitdaten)
                program = app.runtime_folder / "downloads" / "ToMateTo-Helfer.exe"
                if not program.is_file():
                    self._json({"error": "not found"}, 404)
                else:
                    self._send(200, "application/octet-stream", program.read_bytes(),
                               {"Content-Disposition": 'attachment; filename="ToMateTo-Helfer.exe"',
                                "Cache-Control": "public, max-age=600"})
            elif path == "/admin":
                if self._admin_ok():
                    self._file("admin.html")
            elif path == "/admin/stats":
                if self._admin_ok():
                    self._file("admin-stats.html")
            elif path.startswith("/admin/backup/"):
                if self._admin_ok():
                    name = path[len("/admin/backup/"):]
                    try:
                        archive = app.backups.archive(name)
                    except (ApiError, OSError):
                        self._json({"error": "not found"}, 404)
                        return
                    self._send(200, "application/zip", archive,
                               {"Content-Disposition": f'attachment; filename="tomateto-{name[:-3]}.zip"'})
            else:
                self._api("GET", path, {key: values[0] for key, values in parse_qs(url.query).items()})

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64


def main() -> None:
    parser = argparse.ArgumentParser(description="ToMateTo website")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--max-searches", type=int, default=env_int("TOMATETO_MAX_SEARCHES", default_searches()),
                        help="gleichzeitige Engine-Suchen (jeder Engine-Prozess braucht 150-300 MB RAM)")
    parser.add_argument("--import-csv", type=Path, default=config.REPO_DIR / "engine_server" / "games.csv",
                        help="Partien der alten Website uebernehmen (Datei wird nur gelesen)")
    parser.add_argument("--listen-fd", type=int, help="offener Port von serve.py (statt --host/--port)")
    parser.add_argument("--ready-fd", type=int, help="hier 'ready' melden, sobald alles laeuft (serve.py)")
    args = parser.parse_args()

    def log(message: str) -> None:
        print(time.strftime("%Y-%m-%d %H:%M:%S ") + message, flush=True)

    runtime = config.runtime_dir()
    if not config.movegen_binary(runtime).exists():
        sys.exit("Der Zuggenerator fehlt. Bitte zuerst:  python3 deploy_engine.py movegen")
    app = App(runtime, args.max_searches, log)
    imported = app.storage.import_legacy_csv(args.import_csv)
    if imported:
        log(f"{imported} Partien aus {args.import_csv} uebernommen")

    if args.listen_fd is None:
        server = Server((args.host, args.port), make_handler(app))
    else:
        server = Server((args.host, args.port), make_handler(app), bind_and_activate=False)
        server.socket.close()
        server.socket = socket.socket(fileno=args.listen_fd)
        server.server_address = server.socket.getsockname()[:2]
        server.server_name, server.server_port = server.server_address
        args.host, args.port = server.server_address
    app.pool.start()
    if app.pool.ready_info() is None:
        log("Noch keine Engine aktiv - z.B.: python3 deploy_engine.py classic --activate "
            "(die Website muss dafuer nicht neu gestartet werden)")
    if not app.admin_configured():
        log("Kein Admin-Passwort - die Admin-Seite bleibt gesperrt (setzen: python3 admin_password.py)")
    if app.preview is not None:
        log("Vorschau mit Passwortschutz" if app.preview.configured else
            "Vorschau OHNE Passwort - alles bleibt gesperrt (setzen: python3 preview_password.py)")
    app.brain.start()
    app.backups.start()
    app.load.start()
    if app.brain.ponderer and app.brain.ponderer.enabled:
        log(f"Vorausrechnen an: bis zu {app.brain.ponderer.threads} Kerne, solange ein Mensch nachdenkt")
    if app.brain.trainer and app.brain.trainer.enabled:
        log(f"Training im Leerlauf an, Ausgabe in {app.brain.trainer.log_file}")
    log(f"ToMateTo laeuft auf http://{args.host}:{args.port}")

    def stop(*_):
        app.draining = True
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if args.ready_fd is not None:
        # Selbstpruefung, bevor serve.py auf diese Version umschaltet
        missing = [name for name in [*PAGES.values(), "admin.html", *STATIC_FILES]
                   if not (config.STATIC_DIR / name).is_file()]
        if missing:
            sys.exit(f"Dateien fehlen: {', '.join(missing)}")
        app.status(Request("", "", {}, ()))
        os.write(args.ready_fd, b"ready\n")
        os.close(args.ready_fd)
    try:
        server.serve_forever()
    finally:
        # Keine neuen Verbindungen mehr; laufende Anfragen zu Ende bringen,
        # bevor die Engines beendet werden.
        app.draining = True
        app.load.stop()
        app.brain.stop()
        app.backups.stop()
        deadline = time.monotonic() + 75
        time.sleep(1.0)
        while app.active_requests() and time.monotonic() < deadline:
            time.sleep(0.1)
        server.server_close()
        app.usage.flush()
        app.variant_engine.close_all()
        app.analyst.close()
        app.pool.stop()
        log("beendet")


if __name__ == "__main__":
    main()
