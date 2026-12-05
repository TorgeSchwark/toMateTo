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
  TOMATETO_IDLE_TRAINING=1   in der uebrigen Zeit eigene Spiele trainieren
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
from storage import Storage
from variant_engine import DEFAULT_LEVEL, VariantEngine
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
         "/lobby": "lobby.html", "/match": "match.html", "/account": "account.html", "/computer": "computer.html",
         "/top": "top.html", "/info": "info.html", "/about": "about.html", "/impressum": "legal.html",
         "/datenschutz": "legal.html", "/duels": "duels.html", "/analyse": "analysis.html"}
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
    return {"pondering": os.environ.get("TOMATETO_PONDER", automatic) == "1",
            "idle_training": os.environ.get("TOMATETO_IDLE_TRAINING", automatic) == "1"}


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
        self.engine_games = EngineGames(
            database, self.movegen, self.pool,
            max_games=env_int("TOMATETO_MAX_ENGINE_GAMES", MAX_ENGINE_GAMES),
            idle_seconds=env_int("TOMATETO_ENGINE_IDLE_SECONDS", IDLE_SECONDS))
        self.variant_engine = VariantEngine(runtime)
        self.variant_engine.max_sessions = env_int("TOMATETO_MAX_ENGINE_GAMES", MAX_ENGINE_GAMES)
        self.variant_games = VariantEngineGames(self.engine_games, self.storage, self.variant_engine)
        self.engine_games.waitlist = self.variant_games.waitlist = self.waitlist
        self.analyst = ChessAnalyst(runtime)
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

        self.register_limit = RateLimiter(env_int("TOMATETO_REGISTER_LIMIT", 10), 3600)
        self.guest_limit = RateLimiter(env_int("TOMATETO_GUEST_LIMIT", 20), 3600)
        self.waitlist_limit = RateLimiter(120, 600)
        self.feedback_limit = RateLimiter(env_int("TOMATETO_FEEDBACK_LIMIT", 5), 600)
        self.login_by_client = RateLimiter(30, 300)  # nur Fehlversuche
        self.login_by_name = RateLimiter(8, 300)
        self.action_limit = RateLimiter(30, 600)     # Einladungen, neue Spiele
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
                  "notice": self.settings.get("notice")}
        self.usage.ping(request.client, bool(user))
        if time.time() - self._guests_cleaned > 600:
            self._guests_cleaned = time.time()
            self.accounts.cleanup_guests()
        result["waiting"] = self.waitlist.count()
        if user:
            result["user"] = public_user(user)
            result["features"] = {"duels": bool(user["can_duel"]), "analysis": bool(user["can_analyse"])}
            result.update(self.matches.counts(user["id"]))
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
        state = self.movegen.variant_state(variants.to_protocol(definition), request.body.get("moves", []))
        state.pop("ok", None)
        return state

    # ------------------------------------------------------------ Mensch gegen Mensch

    def players(self, request) -> dict:
        return {"players": self.accounts.players(request.user["id"])}

    def overview(self, request) -> dict:
        return self.matches.overview(request.user)

    def invite(self, request) -> dict:
        self.action_limit.use(("invite", request.user["id"]), "Zu viele Einladungen – bitte kurz warten.")
        body = request.body
        return self.matches.invite(request.user, body.get("to"), body.get("variant_id"), body.get("color", "r"))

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
        return self.engine_games.create(request.user, request.body.get("color", "w"))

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
                                         body.get("level", DEFAULT_LEVEL))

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

    def tournament_index(self, request) -> dict:
        chosen = self.tournament_for(request.query.get("t", ""))
        if chosen is None:
            raise ApiError(404, "not found")
        names = [""] + sorted(p.name[len("tournament-"):] for p in self.runtime_folder.glob("tournament-*"))
        others = []
        for name in names:
            tournament = self.tournament_for(name)
            index = tournament.index() if tournament else {}
            if index.get("ready"):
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
    ("POST", r"/api/invites", "invite", "user"),
    ("POST", r"/api/invites/(\d{1,9})/(accept|decline|cancel)", "answer_invite", "user"),
    ("GET", r"/api/matches/(\d{1,9})", "match_view", "user"),
    ("GET", r"/api/(matches|engine-game|variant-engine)/(\d{1,9})/at/(\d{1,4})", "position_at", "user"),
    ("POST", r"/api/matches/(\d{1,9})/move", "match_move", "user"),
    ("POST", r"/api/matches/(\d{1,9})/(resign|abort|claim|draw)", "match_action", "user"),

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
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if not (extra and "Cache-Control" in extra):
                self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            if self._forwarded_scheme() == "https":
                self.send_header("Strict-Transport-Security", HSTS)
            self.send_header("Referrer-Policy", "no-referrer")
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
                body = path.read_bytes()
            except OSError:
                self._json({"error": "not found"}, 404)
                return
            self._send(200, CONTENT_TYPES[path.suffix], body)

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
                if not isinstance(error, EngineBusy):
                    print(f"engine error on {method} {path}: {error}", file=sys.stderr, flush=True)
                self._json({"error": str(error)}, 503)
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
                if not self._redirected_to_https():
                    self._head()

        def do_GET(self):
            with app.request_running():
                if not self._redirected_to_https():
                    self._get()

        def do_POST(self):
            with app.request_running():
                if not self._redirected_to_https():
                    self._api("POST", urlsplit(self.path).path, {})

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
