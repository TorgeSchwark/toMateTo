#!/usr/bin/env python3
"""Ende-zu-Ende-Tests der Website mit einem eigenen Laufzeit-Verzeichnis.

    python3 tests/test_website.py --runtime /tmp/test-runtime [--nnue-nets DIR]

Voraussetzung: deploy_engine.py kann bauen (cmake, g++). Der Test startet
einen echten Server auf einem freien Port. Er versucht, die Regeln zu umgehen
(zweites Konto, viertes Spiel, vierte Engine-Partie, doppelte Wertung - auch
mit gleichzeitigen Anfragen) und tauscht die Engine unter Last aus: dabei
darf keine einzige Anfrage fehlschlagen.
"""

from __future__ import annotations

import argparse
import base64
import http.client
import io
import gzip
import json
import os
import random
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

WEBSITE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(WEBSITE))

import variants  # noqa: E402
from db import Database  # noqa: E402
from accounts import Accounts, hash_password  # noqa: E402
from brain import IdleTrainer, pipeline_command  # noqa: E402
from donate import normalize_donate_link  # noqa: E402
from errors import ApiError  # noqa: E402
from admin_guard import AdminGuard  # noqa: E402
from backups import Backups  # noqa: E402
from movegen import START_FEN, Movegen, MovegenError  # noqa: E402
from puzzles import Puzzles, start_rating  # noqa: E402
from rules import rating_change  # noqa: E402
from storage import Storage  # noqa: E402

ADMIN_PASSWORD = "test-only-password"
PASSWORD = "geheim-passwort-1"
failures = []
checks = 0


def check(condition: bool, what: str) -> None:
    global checks
    checks += 1
    if not condition:
        failures.append(what)
        print(f"FAIL: {what}", flush=True)


def auth(password: str = ADMIN_PASSWORD, user: str = "admin") -> dict:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


ADMIN = {**auth(), "X-Requested-With": "tomateto"}


class Client:
    """Ein Besucher mit eigenem Cookie."""

    def __init__(self, base: str, name: str = ""):
        self.base = base
        self.name = name
        self.cookie = ""
        self.id = 0

    def request(self, path: str, body=None, headers=None, raw: bytes | None = None):
        headers = dict(headers or {})
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            headers.setdefault("Content-Type", "application/json")
        if self.cookie:
            headers.setdefault("Cookie", "other=1; tm_session=" + self.cookie)
        request = urllib.request.Request(self.base + path, data=data, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                status, payload, reply = response.status, response.read(), response.headers
        except urllib.error.HTTPError as error:
            status, payload, reply = error.code, error.read(), error.headers
        set_cookie = reply.get("Set-Cookie", "")
        if set_cookie.startswith("tm_session="):
            self.cookie = set_cookie.split(";")[0].split("=", 1)[1]
        return status, payload, dict(reply)

    def json(self, path: str, body=None, headers=None):
        status, payload, _ = self.request(path, body, headers)
        return status, json.loads(payload)

    def ok(self, path: str, body=None, headers=None):
        status, data = self.json(path, body, headers)
        check(status == 200, f"{self.name or 'guest'} {path} should work: {status} {data}")
        return data

    def refused(self, expected: int, path: str, body=None, headers=None, containing: str = ""):
        status, data = self.json(path, body, headers)
        check(status == expected and containing in str(data.get("error", "")),
              f"{self.name or 'guest'} {path} should give {expected} '{containing}': {status} {data}")
        return data


def register(base: str, name: str) -> Client:
    client = Client(base, name)
    client.ok("/api/register", {"name": name, "password": PASSWORD})
    client.id = client.ok("/api/status")["user"]["id"]
    return client


def rating(client: Client) -> int:
    return client.ok("/api/status")["user"]["rating"]


def parallel(calls: list) -> list:
    """Startet alle Aufrufe moeglichst gleichzeitig."""
    barrier = threading.Barrier(len(calls))

    def run(call):
        barrier.wait()
        return call()

    with ThreadPoolExecutor(len(calls)) as pool:
        return list(pool.map(run, calls))


def sql(runtime: Path, statement: str, values: tuple = ()) -> list:
    """Direkter Zugriff auf die Testdatenbank (z.B. um Zeit vergehen zu lassen)."""
    db = sqlite3.connect(str(runtime / "data" / "tomateto.db"), timeout=15)
    try:
        with db:
            return db.execute(statement, values).fetchall()
    finally:
        db.close()


def deploy(env: dict, *args: str, expect_success: bool = True) -> str:
    done = subprocess.run([sys.executable, "-B", str(WEBSITE / "deploy_engine.py"), *args], env=env,
                          capture_output=True, text=True, cwd=str(WEBSITE))
    output = done.stdout + done.stderr
    if expect_success and done.returncode != 0:
        print(output)
        raise SystemExit(f"deploy {args} failed")
    if not expect_success:
        check(done.returncode != 0, f"deploy {' '.join(args)} should have failed")
    return output


def database_bytes(path: Path) -> bytes:
    """Die Datenbankdatei samt Write-Ahead-Log, so wie sie auf der Platte liegt."""
    content = path.read_bytes()
    wal = Path(str(path) + "-wal")
    return content + (wal.read_bytes() if wal.exists() else b"")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def fake_engine(path: Path, body: str) -> Path:
    """Eine winzige kaputte UCI-'Engine' fuer Fehlerfaelle."""
    path.write_text("#!/usr/bin/env python3\nimport sys\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


ILLEGAL_MOVER = """
for line in sys.stdin:
    word = line.split()[0] if line.split() else ''
    if word == 'uci': print('uciok', flush=True)
    elif word == 'isready': print('readyok', flush=True)
    elif word == 'go': print('bestmove a1a8', flush=True)
    elif word == 'quit': break
"""


def tiny_variant(**changes) -> dict:
    """5x5: Koenig + 'Drache' (gleitet max. 2 geradeaus, springt wie ein Springer)."""
    def piece(name, image, start, slides=None, jumps=(), **flags):
        entry = {"name": name, "image": image, "slides": slides or [[0, 0]] * 8,
                 "jumps": [list(j) for j in jumps], "start": [list(s) for s in start]}
        entry.update(flags)
        return entry

    game = {"name": "Testspiel", "width": 5, "height": 5, "castle_step": 2, "pieces": [
        piece("König", 0, [(2, 0)], slides=[[1, 1]] * 8, royal=True),
        piece("Drache", 6, [(0, 0)], slides=[[2, 2]] + [[0, 0]] * 7, jumps=[(1, 2, 1, 1), (-1, 2, 1, 0)]),
    ]}
    game.update(changes)
    return game


# ---------------------------------------------------------------- ohne Server

def test_rules_and_helpers(movegen: Movegen) -> None:
    check(rating_change(1000, 1000, 1) == 16 and rating_change(1000, 1000, 0) == -16
          and rating_change(1000, 1000, 0.5) == 0, "Elo with equal ratings")
    # erwartet = 1/(1+10^(-200/400)) = 0.7597
    check(rating_change(1200, 1000, 1) == 8 and rating_change(1000, 1200, 1) == 24
          and rating_change(1200, 1000, 0) == -24 and rating_change(1000, 1200, 0.5) == 8,
          "Elo with 200 points difference")

    for text, expected in [("TomatenFan", "https://paypal.me/TomatenFan"), ("paypal.me/abc", "https://paypal.me/abc"),
                           ("https://www.paypal.me/abc/5EUR", "https://www.paypal.me/abc/5EUR"),
                           ("https://www.paypal.com/donate/?hosted_button_id=ABC123",
                            "https://www.paypal.com/donate/?hosted_button_id=ABC123"), ("", "")]:
        check(normalize_donate_link(text) == expected, f"donate link {text!r}")
    for bad in ["https://evil.test/paypal.me/x", "https://paypal.me.evil.test/x", "http://paypal.me/x",
                "javascript:alert(1)", "https://user@paypal.me/x", "https://paypal.me:444/x",
                "https://www.paypal.com/signin", "https://paypal.me/x\"onmouseover=", 5]:
        try:
            normalize_donate_link(bad)
            check(False, f"donate link accepted: {bad!r}")
        except ApiError:
            check(True, "")

    standard = variants.normalize(variants.standard_chess())
    protocol = variants.to_protocol(standard)
    check(movegen.perft(protocol, 4) == 197281, "standard chess as JSON variant: perft(4) = 197281")
    for bad in ["x" * 200, "8/8/8/8/8/8/8/8 w - - 0 1 go", "kk6/8/8/8/8/8/8/K7 w - - 0 1", None,
                START_FEN + " perft 7"]:
        try:
            movegen.position(bad)
            check(False, f"bad FEN accepted: {bad!r}")
        except MovegenError:
            check(True, "")
    for bad_history in [[[0, 0, -1, 0]], [[12, 28, -1, 0, 9]], [["12", 28, -1, 1]], "x", [[999, 1, -1, 0]]]:
        try:
            movegen.variant_state(protocol, bad_history)
            check(False, f"bad history accepted: {bad_history!r}")
        except MovegenError:
            check(True, "")


def test_migration(directory: Path) -> None:
    """Eine Datenbank von vor den Konten wird ergaenzt, nichts geht verloren."""
    path = directory / "old.db"
    old = sqlite3.connect(str(path))
    old.executescript(
        "CREATE TABLE games (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, nickname TEXT NOT NULL,"
        " human_color TEXT NOT NULL, result TEXT NOT NULL, reason TEXT NOT NULL, moves TEXT NOT NULL,"
        " final_fen TEXT NOT NULL, engine_id TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'web');"
        "CREATE TABLE variants (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, definition TEXT NOT NULL,"
        " created INTEGER NOT NULL, builtin INTEGER NOT NULL DEFAULT 0);"
        "INSERT INTO games (ts, nickname, human_color, result, reason, moves, final_fen) "
        "VALUES (1, 'alt', 'w', 'win', 'checkmate', 'e2e4', 'x');")
    old.execute("INSERT INTO variants (name, definition, created) VALUES ('Altes Spiel', ?, 1)",
                (json.dumps(variants.normalize(tiny_variant())),))
    old.commit()
    old.close()
    storage = Storage(Database(path))
    Database(path)  # zweimal oeffnen darf nichts aendern
    check([(g["nickname"], g["result"]) for g in storage.list_games()] == [("", "win")],
          "old game log survives the upgrade - without the name")
    listed = storage.list_variants()
    check([v["name"] for v in listed] == ["Altes Spiel"] and listed[0]["owner"] == "",
          "old variant survives the upgrade")


def test_address_removal(directory: Path) -> None:
    """Eine Datenbank, in der noch Fingerabdruecke von Adressen und die Zeit je
    Konto stehen: danach ist davon keine Spur mehr da, die Konten bleiben."""
    path = directory / "mails" / "with-addresses.db"
    path.parent.mkdir()
    old = sqlite3.connect(str(path))
    old.execute("PRAGMA journal_mode=WAL")
    old.executescript(
        "CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,"
        " email_hash TEXT NOT NULL UNIQUE, password TEXT NOT NULL, rating INTEGER NOT NULL DEFAULT 1000,"
        " wins INTEGER NOT NULL DEFAULT 0, losses INTEGER NOT NULL DEFAULT 0, draws INTEGER NOT NULL DEFAULT 0,"
        " created INTEGER NOT NULL, last_seen INTEGER NOT NULL DEFAULT 0);"
        "CREATE TABLE usage_users (day TEXT NOT NULL, user_id INTEGER NOT NULL, seconds INTEGER NOT NULL DEFAULT 0,"
        " PRIMARY KEY (day, user_id));"
        "CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);")
    for number in range(300):  # viele Zeilen, damit auch freie Seiten entstehen
        old.execute("INSERT INTO users (name, name_key, email_hash, password, rating, created) VALUES (?,?,?,?,?,1)",
                    (f"Alt{number}", f"alt{number}", f"abfedcba{number:04d}fingerabdruck",
                     hash_password(PASSWORD) if number == 0 else "x", 1234 if number == 0 else 1000))
        old.execute("INSERT INTO usage_users VALUES ('2026-11-30', ?, 777)", (number + 1,))
    old.execute("INSERT INTO settings VALUES ('mail_key_check', 'schluesselpruefung')")
    old.execute("DELETE FROM users WHERE id > 200")
    old.commit()
    old.close()
    check(b"fingerabdruck" in database_bytes(path), "precondition: fingerprints are in the old file")

    database = Database(path)
    content = database_bytes(path)
    check(b"fingerabdruck" not in content and b"schluesselpruefung" not in content,
          "no trace of any fingerprint after the upgrade, not even in free pages")
    with database.connect() as db:
        columns = [row["name"] for row in db.execute("PRAGMA table_info(users)")]
        tables = [row["name"] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    check("email_hash" not in columns and "guest" in columns, f"the address column is gone: {columns}")
    check("usage_users" not in tables, f"time per account is gone: {tables}")
    accounts = Accounts(database)
    check(len(accounts.all_users()) == 200, "all accounts are still there")
    first = accounts.login("Alt0", PASSWORD)
    check(first == accounts.login("alt0", PASSWORD), "login by name still works")
    check(next(u for u in accounts.all_users() if u["id"] == first)["rating"] == 1234, "rating kept")
    next_id = accounts.register("Nach dem Umbau", PASSWORD)
    check(next_id > 200, f"new accounts continue after the old ones: {next_id}")
    Accounts(Database(path))  # zweiter Start aendert nichts
    check(b"fingerabdruck" not in database_bytes(path), "still clean after a restart")


# ---------------------------------------------------------------- Seiten, Konten

def test_pages(guest: Client, runtime: Path) -> None:
    for path in ["/", "/chess", "/play", "/about", "/variants", "/editor", "/lobby", "/match", "/account", "/computer",
                 "/top", "/duels", "/analyse", "/info", "/static/waitlist.js", "/static/pieces.js",
                 "/static/pieceinfo.js", "/static/site.js", "/static/board.js", "/static/common.css", "/static/site.css",
                 "/static/i18n.js", "/static/lang-en.js", "/static/levy.js"]:
        status, body, headers = guest.request(path)
        check(status == 200 and len(body) > 500 and "Content-Security-Policy" in headers, f"page {path}")
    for path in ["/static/../server.py", "/static/%2e%2e/server.py", "/static/admin.html", "/server.py",
                 "/runtime/active", "/static/..%2fstorage.py", "/runtime/data/tomateto.db",
                 "/runtime/data/mail.key", "/static/..%2fruntime%2fdata%2fmail.key"]:
        status, body, _ = guest.request(path)
        check(status == 404 and b"import " not in body and b"SQLite" not in body, f"not served: {path}")
    # Die offenen Schnittstellen von frueher gibt es nicht mehr: sie wuerden
    # die Platzbegrenzung umgehen und erfundene Ergebnisse erlauben.
    for path in ["/api/engine?fen=" + urllib.parse.quote(START_FEN), "/api/move?fen=x&move=e2e4", "/api/info?fen=x"]:
        check(guest.json(path)[0] == 404, f"removed endpoint {path.split('?')[0]}")
    check(guest.json("/api/log_game", {"nickname": "x", "result": "win"})[0] == 404, "removed endpoint log_game")
    # Den Levy-Modus gibt es erst, wenn er auf der Admin-Seite eingeschaltet ist.
    check(guest.request("/static/config.js")[1] == b'window.SITE_CONFIG={"levy": false};\n', "Levy is off by default")
    check(guest.ok("/api/status")["levy"] is False and guest.ok("/api/sounds") == {"files": {}}, "no Levy by default")
    guest.refused(400, "/api/admin/settings", {"levy_mode": "yes"}, ADMIN)
    guest.ok("/api/admin/settings", {"donate": "https://paypal.me/TestSpende"}, ADMIN)
    switched = guest.ok("/api/admin/settings", {"levy_mode": True}, ADMIN)
    check((switched["donate_url"], switched["levy_mode"]) == ("https://paypal.me/TestSpende", True),
          f"switching Levy on keeps the other settings: {switched}")
    check(guest.request("/static/config.js")[1] == b'window.SITE_CONFIG={"levy": true};\n', "config says Levy is on")
    guest.ok("/api/admin/settings", {"donate": ""}, ADMIN)
    # Eigene Aufnahmen fuer den Levy-Modus: nur feste Namen und Tonformate aus
    # dem Ordner sounds/ im Laufzeit-Verzeichnis, sonst nichts.
    sounds = runtime / "sounds"
    check(guest.ok("/api/sounds") == {"files": {}}, "no own sounds yet")
    check(guest.request("/sounds/rook")[0] == 404, "missing sound")
    sounds.mkdir(exist_ok=True)
    own = {"rook.mp3": b"ID3" + bytes(600), "secret.mp3": b"geheim", "mate.txt": b"geheim",
           "win.wav": bytes(4 * 1024 * 1024 + 1)}
    for name, content in own.items():
        (sounds / name).write_bytes(content)
    listed = guest.ok("/api/sounds")
    check(listed == {"files": {"rook": "/sounds/rook"}}, f"only fixed names, audio types, small files: {listed}")
    status, body, headers = guest.request("/sounds/rook")
    check(status == 200 and body == own["rook.mp3"] and headers.get("Content-Type") == "audio/mpeg",
          "own sound is served")
    for path in ["/sounds/", "/sounds/secret", "/sounds/mate", "/sounds/win", "/sounds/rook.mp3",
                 "/sounds/../data/tomateto.db", "/sounds/..%2fdata%2fmail.key", "/sounds/rook/../secret"]:
        status, body, _ = guest.request(path)
        check(status == 404 and b"geheim" not in body and b"SQLite" not in body, f"not served: {path}")
    guest.ok("/api/admin/settings", {"levy_mode": False}, ADMIN)
    check(guest.request("/sounds/rook")[0] == 404 and guest.ok("/api/sounds") == {"files": {}},
          "no sounds once Levy is off again")
    for name in own:
        (sounds / name).unlink()
    state = guest.ok("/api/status")
    check(state["user"] is None and state["engine_games"] == {"running": 0, "max": 3, "idle_minutes": 5.0},
          f"guest status: {state}")


def test_accounts(base: str, runtime: Path) -> None:
    guest = Client(base)
    anna = Client(base, "Anna")
    status, _, headers = anna.request("/api/register", {"name": "Anna", "password": PASSWORD})
    cookie = headers.get("Set-Cookie", "")
    check(status == 200 and "HttpOnly" in cookie and "SameSite=Lax" in cookie, f"register sets a cookie: {cookie}")
    state = anna.ok("/api/status")
    check(state["user"]["name"] == "Anna" and state["user"]["rating"] == 1000 and not state["user"]["guest"],
          f"new account starts with 1000 Elo: {state['user']}")
    own = anna.ok("/api/account")
    check("email" not in own and "email_hash" not in own and "created" not in own,
          f"the account view knows no address and no times: {own}")
    check(Client(base).json("/api/register", {"name": "Mit Mail", "email": "x@example.test", "password": PASSWORD})[0] == 200,
          "an address in the request is simply ignored")

    guest.refused(409, "/api/register", {"name": "aNNa", "password": PASSWORD}, containing="vergeben")
    for reason, body in {
        "short name": {"name": "ab", "password": PASSWORD},
        "html name": {"name": "<img src=x>", "password": PASSWORD},
        "at sign in name": {"name": "a@b.de", "password": PASSWORD},
        "reserved": {"name": "Admin", "password": PASSWORD},
        "short password": {"name": "Berta", "password": "kurz"},
        "huge password": {"name": "Berta", "password": "x" * 100000},
        "wrong types": {"name": 5, "password": None},
    }.items():
        status, data = guest.json("/api/register", body)
        check(status == 400 and data.get("error"), f"register rejects {reason}: {status} {data}")
    # gleichzeitig derselbe Name: genau ein Konto
    results = parallel([lambda: Client(base).json("/api/register", {"name": "Doppel", "password": PASSWORD})
                        for _ in range(6)])
    check(sorted(r[0] for r in results) == [200] + [409] * 5, f"one account per name under load: {results}")

    secret = database_bytes(runtime / "data" / "tomateto.db")
    check(b"example.test" not in secret, "no mail address in the database")
    check(not (runtime / "data" / "mail.key").exists(), "there is no mail key any more")
    check(PASSWORD.encode() not in secret, "password is never stored in clear text")
    check(anna.cookie.encode() not in secret, "session token is stored only as a hash")

    for identifier in ["Anna", "anna", "  ANNA "]:
        other = Client(base, identifier)
        other.ok("/api/login", {"name": identifier, "password": PASSWORD})
        check(other.ok("/api/status")["user"]["name"] == "Anna", f"login with {identifier}")
    guest.refused(401, "/api/login", {"name": "Anna", "password": "falsch-falsch"}, containing="falsch")
    guest.refused(401, "/api/login", {"name": "niemand", "password": PASSWORD}, containing="falsch")

    guest.refused(401, "/api/account")
    forged = Client(base, "forged")
    forged.cookie = "a" * 43
    forged.refused(401, "/api/account")

    second = Client(base, "Anna 2")
    second.ok("/api/login", {"name": "Anna", "password": PASSWORD})
    anna.refused(403, "/api/account/password", {"old": "falsch-falsch", "new": "neues-passwort-1"})
    anna.ok("/api/account/password", {"old": PASSWORD, "new": "neues-passwort-1"})
    anna.ok("/api/account")
    second.refused(401, "/api/account")
    anna.refused(401, "/api/login", {"name": "Anna", "password": PASSWORD})
    old_cookie = anna.cookie
    anna.ok("/api/logout", {})
    anna.cookie = old_cookie
    anna.refused(401, "/api/account")  # das alte Cookie ist wertlos

    # Raten wird gebremst - auch mit dem richtigen Passwort am Ende
    for _ in range(8):
        guest.json("/api/login", {"name": "Doppelganger", "password": "falsch-falsch"})
    guest.refused(429, "/api/login", {"name": "Doppelganger", "password": PASSWORD})

    cross = Client(base, "cross")
    cross.ok("/api/login", {"name": "Anna", "password": "neues-passwort-1"})
    cross.refused(403, "/api/logout", {}, {"Origin": "https://evil.test"})
    status, _, _ = cross.request("/api/logout", raw=b"a=1",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    check(status == 415, "form posts from other sites are rejected")


def test_guests(base: str, runtime: Path) -> None:
    """Als Gast spielen: nur ein Name. Gaeste spielen ohne Wertung, geben keine
    Stimmen ab, legen keine Spiele an und verschwinden nach einem Tag."""
    nobody = Client(base)
    gast = Client(base, "Gast")
    status, _, headers = gast.request("/api/guest", {"name": "Gastname"})
    check(status == 200 and "HttpOnly" in headers.get("Set-Cookie", ""), f"a guest gets a cookie: {status}")
    me = gast.ok("/api/status")["user"]
    check(me["name"] == "Gastname" and me["guest"] is True, f"the guest is marked: {me}")
    gast.id = me["id"]
    check(gast.ok("/api/account")["guest"] is True, "the account view says guest")
    nobody.refused(409, "/api/guest", {"name": "gastNAME"}, containing="vergeben")
    nobody.refused(409, "/api/register", {"name": "GASTNAME", "password": PASSWORD}, containing="vergeben")
    nobody.refused(400, "/api/guest", {"name": "ab"})
    nobody.refused(400, "/api/guest", {"name": "Admin"})
    nobody.refused(401, "/api/login", {"name": "Gastname", "password": ""}, containing="falsch")
    nobody.refused(401, "/api/login", {"name": "Gastname", "password": PASSWORD}, containing="falsch")
    gast.refused(403, "/api/variants", tiny_variant(), containing="Konto")
    gast.refused(403, "/api/variants/1/rate", {"stars": 5}, containing="Konto")
    gast.refused(409, "/api/account/password", {"old": "x", "new": "neues-passwort-1"}, containing="Gast")

    # Gaeste spielen gegen die Engine und gegen Menschen - aber ohne Wertung
    standard_id = nobody.ok("/api/variants")["variants"][0]["id"]
    ruth = register(base, "Gegnerin")
    listed = {p["name"]: p for p in ruth.ok("/api/players")["players"]}
    check(listed["Gastname"]["guest"] is True and not listed["Gastname"].get("can_duel"), "guests are marked in the list")
    match_id = new_match(ruth, gast, standard_id)
    move_by_squares(ruth, match_id, "e2", "e4")
    move_by_squares(gast, match_id, "e7", "e5")
    gast.ok(f"/api/matches/{match_id}/resign", {})
    check(rating(ruth) == 1000 and rating(gast) == 1000, "a game with a guest is not rated")
    check(ruth.ok("/api/status")["user"]["wins"] == 0, "and does not count as a win")

    # aus dem Gast wird ein Konto
    gast.refused(400, "/api/account/upgrade", {"password": "kurz"})
    nobody.refused(401, "/api/account/upgrade", {"password": PASSWORD})
    gast.ok("/api/account/upgrade", {"password": PASSWORD})
    after = gast.ok("/api/status")["user"]
    check(after["guest"] is False and after["name"] == "Gastname" and after["id"] == gast.id, f"upgraded: {after}")
    gast.refused(409, "/api/account/upgrade", {"password": PASSWORD}, containing="richtiges Konto")
    Client(base).ok("/api/login", {"name": "Gastname", "password": PASSWORD})
    made = gast.ok("/api/variants", tiny_variant(name="Von einem Ex-Gast"))["id"]
    gast.ok(f"/api/variants/{made}/delete", {})

    # ein Gast ohne Besuch verschwindet; wer Partien hatte, bleibt als leere Huelle
    fluechtig = Client(base, "Fluechtig")
    fluechtig.ok("/api/guest", {"name": "Fluechtig"})
    bleibt = Client(base, "Bleibt")
    bleibt.ok("/api/guest", {"name": "Hatte Partie"})
    bleibt.id = bleibt.ok("/api/status")["user"]["id"]
    finished = new_match(ruth, bleibt, standard_id)
    sql(runtime, "UPDATE users SET last_seen = 1 WHERE guest = 1")
    Client(base).ok("/api/guest", {"name": "Neuer Gast"})   # das Anlegen raeumt auf
    check(sql(runtime, "SELECT COUNT(*) FROM users WHERE name = 'Fluechtig'")[0][0] == 0, "the idle guest is removed")
    fluechtig.refused(401, "/api/account")
    row = sql(runtime, "SELECT name, deleted, password FROM users WHERE id = ?", (bleibt.id,))[0]
    check(row == ("Gast", 1, "deleted"), f"a guest with a match stays as an empty shell: {row}")
    view = ruth.ok(f"/api/matches/{finished}")
    check(view["status"] == "aborted" and "Hatte Partie" not in json.dumps(view, ensure_ascii=False),
          "the opponent sees no name any more")
    # sofort loeschen
    sofort = Client(base, "Sofort")
    sofort.ok("/api/guest", {"name": "Sofortweg"})
    sofort.ok("/api/account/delete", {"delete_games": False})
    check(sql(runtime, "SELECT COUNT(*) FROM users WHERE name = 'Sofortweg'")[0][0] == 0, "a guest deletes everything at once")
    sofort.refused(401, "/api/account")


def test_waitlist(base: str, runtime: Path) -> None:
    """Sind alle Plaetze belegt, gibt es eine Warteliste: Der Erste bekommt den
    frei werdenden Platz reserviert, niemand kann sich vordraengeln."""
    nobody = Client(base)
    nobody.refused(401, "/api/waitlist")
    free_all_slots(runtime)
    sql(runtime, "DELETE FROM waitlist")
    a, b, c, d, e, f = (register(base, f"Warter{i}") for i in range(6))
    games = [start_game(u)[1] for u in (a, b, c)]
    check(a.ok("/api/status")["running_game"] == {"url": "/chess", "name": "Standardschach"}
          and "running_game" not in d.ok("/api/status") or d.ok("/api/status")["running_game"] is None,
          "the status tells which game is still running")
    status, data = d.json("/api/engine-game", {"color": "w"})
    check(status == 409 and data.get("code") == "full" and "Warteliste" in data.get("error", ""),
          f"a full house says so with a code: {status} {data}")
    d.refused(400, "/api/waitlist", {"kind": "chess", "color": "x"})
    d.refused(400, "/api/waitlist", {"kind": "mystery"})
    check(not d.ok("/api/waitlist")["waiting"], "not on the list yet")
    first = d.ok("/api/waitlist", {"kind": "chess", "color": "w"})
    check(first["waiting"] and first["position"] == 1 and first["total"] == 1 and not first["ready"],
          f"first in line: {first}")
    second = e.ok("/api/waitlist", {"kind": "chess", "color": "b"})
    check(second["position"] == 2 and second["total"] == 2, f"second in line: {second}")
    check(d.ok("/api/waitlist", {"kind": "chess", "color": "w"})["position"] == 1, "joining twice keeps the place")
    check(nobody.ok("/api/status")["waiting"] == 2, "everyone sees how many wait")
    check(a.ok("/api/status")["engine_games"]["running"] == 3, "still full")

    # ein Platz wird frei: der Erste ist dran, der Zweite nicht
    a.ok(f"/api/engine-game/{games[0]['id']}/resign", {})
    ready = d.ok("/api/waitlist")
    check(ready["ready"] and 0 < ready["ready_in"] <= 90, f"the first one is told: {ready}")
    check(not e.ok("/api/waitlist")["ready"], "the second one still waits")
    for jumper in (f, e):
        jumper.refused(409, "/api/engine-game", {"color": "w"}, containing="Warteliste")
    started = start_game(d)[1]
    check(started.get("status") == "active", f"the first one takes the reserved place: {started}")
    check(not d.ok("/api/waitlist")["waiting"], "and leaves the list")
    check(e.ok("/api/waitlist")["position"] == 1, "the second one moves up")

    # wer wegbleibt, faellt heraus; wer austritt, ist weg
    sql(runtime, "UPDATE waitlist SET seen = 0")
    check(f.ok("/api/waitlist", {"kind": "chess", "color": "w"})["position"] == 1,
          "somebody who stopped asking is dropped, the next one moves up")
    check(not e.ok("/api/waitlist")["waiting"], "and the one who stopped asking is gone")
    check(f.ok("/api/waitlist/leave", {}) == {"waiting": False}, "leaving works")
    check(not f.ok("/api/waitlist")["waiting"], "and is final")
    free_all_slots(runtime)
    sql(runtime, "DELETE FROM waitlist")


def test_load_control(runtime: Path) -> None:
    """Der Lastregler: welche Lage bei welchen Messwerten."""
    from load_control import decide
    calm = {"online": 2, "matches": 0, "waiting": 0, "temperature": 50.0, "cores": 4, "load": 0.5, "throttled": False}
    case = lambda previous="normal", **change: decide({**calm, **change}, previous, 10, 100, 12)
    check(case() == ("quiet", 12, 100, True), f"few visitors: many engine seats {case()}")
    check(case(online=9) == ("normal", 10, 100, True), "normal: the usual limits")
    check(case(online=9, waiting=2)[1] == 12, "a queue gets more seats while the machine is cool")
    check(case(online=20) == ("crowd", 6, 300, False), "many visitors: room for games between players")
    check(case("crowd", online=12)[0] == "crowd" and case(online=12)[0] == "normal", "no flapping")
    check(case(temperature=80.0) == ("hot", 3, 100, False), "hot: the engine steps back")
    check(case("hot", temperature=70.0)[0] == "hot" and case("hot", temperature=60.0)[0] == "quiet", "cool down first")
    check(case(throttled=True)[0] == "hot" and case(load=7.0)[0] == "hot", "throttling and overload count too")
    check(decide(calm, "normal", 4, 100, 4)[1] == 4, "the admin's number stays the ceiling")


def check_rating_by_watching(base: str, runtime: Path, folder: Path) -> None:
    """Wer zuschaut, darf bewerten: ein Spiel, das im Turnier laeuft."""
    watcher = Client(base)
    watcher.ok("/api/register", {"name": "kiebitz77", "password": "kiebitz-pw-1"})
    sql(runtime, "INSERT INTO variants (name, definition, created) "
                 "SELECT 'Nur im Turnier', definition, created FROM variants LIMIT 1")
    game = sql(runtime, "SELECT id FROM variants WHERE name = 'Nur im Turnier'")[0][0]
    path = f"/api/variants/{game}"
    check(not watcher.ok(path)["rating"]["can_vote"], "not played, not in a tournament: no vote")
    index = (folder / "index.json").read_text(encoding="utf-8")
    (folder / "index.json").write_text(json.dumps({"title": "Nur im Turnier", "games": []}), encoding="utf-8")
    check(watcher.ok(path)["rating"]["can_vote"], "a tournament game may be rated by any account")
    check(watcher.ok(path + "/rate", {"stars": 4})["mine"] == 4, "the vote of a spectator is stored")
    (folder / "index.json").write_text(index, encoding="utf-8")
    sql(runtime, f"DELETE FROM variant_ratings WHERE variant_id = {game}")
    sql(runtime, f"DELETE FROM variants WHERE id = {game}")


def test_tournament_and_about(base: str, runtime: Path) -> None:
    """Das Turnier der Startseite kommt aus fertigen Dateien; die Info-Seite
    stellt der Betreiber ein."""
    guest = Client(base)
    folder = runtime / "tournament"
    check(guest.ok("/api/tournament") == {"ready": False}, "no tournament files yet")
    guest.refused(404, "/api/tournament/game/1")
    folder.mkdir(exist_ok=True)
    (folder / "index.json").write_text(json.dumps({"title": "Probe", "games": [{"number": 1}]}))
    (folder / "game-1.json").write_text(json.dumps({"number": 1, "moves": ["x" * 3000]}))
    index = guest.ok("/api/tournament")
    check(index["ready"] is True and index["title"] == "Probe", f"the index is served: {index}")
    status, body, headers = guest.request("/api/tournament/game/1")
    check(status == 200 and json.loads(body)["number"] == 1, "a game without gzip support")
    status, body, headers = guest.request("/api/tournament/game/1", headers={"Accept-Encoding": "gzip"})
    check(status == 200 and headers.get("Content-Encoding") == "gzip" and json.loads(gzip.decompress(body))["number"] == 1
          and len(body) < 600, f"a game packed: {status} {len(body)} bytes")
    for path in ["/api/tournament/game/2", "/api/tournament/game/x", "/api/tournament/game/..%2findex",
                 "/api/tournament/game/0001"]:
        check(guest.request(path)[0] == 404, f"no game at {path}")
    check_rating_by_watching(base, runtime, folder)
    (folder / "index.json").write_text("kaputt")
    check(guest.ok("/api/tournament") == {"ready": False}, "a broken index counts as not ready")
    shutil.rmtree(folder)

    # Info-Seite
    about = guest.ok("/api/about")
    check(about["photo"] is False and "ToMateTo" in about["text"], f"default text: {about['photo']}")
    guest.refused(404, "/about/photo")
    check(guest.request("/api/admin/about", {"text": "x"}, {"X-Requested-With": "tomateto"})[0] == 401, "the admin login is needed")
    guest.refused(400, "/api/admin/about", {"text": "x" * 12001}, ADMIN)
    saved = guest.ok("/api/admin/about", {"text": "Mein Text\n\nZweiter Absatz"}, ADMIN)
    check(saved["text"] == "Mein Text\n\nZweiter Absatz" and guest.ok("/api/about")["text"] == saved["text"], "text saved")
    png = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
    guest.refused(400, "/api/admin/about", {"photo": "data:image/png;base64,Zm9v"}, ADMIN)           # kein Bild
    guest.refused(400, "/api/admin/about", {"photo": "http://example.test/x.png"}, ADMIN)
    guest.refused(400, "/api/admin/about", {"photo": "data:image/png;base64,!!!"}, ADMIN)
    guest.refused(413, "/api/admin/about", {"photo": "data:image/png;base64," +
                                            base64.b64encode(b"\x89PNG\r\n\x1a\n" + bytes(200 * 1024)).decode()}, ADMIN)
    done = guest.ok("/api/admin/about", {"photo": png}, ADMIN)
    check(done["photo"] is True and done["photo_version"], f"photo saved: {done}")
    status, body, headers = guest.request("/about/photo")
    check(status == 200 and headers.get("Content-Type") == "image/png" and body.startswith(b"\x89PNG"), "photo served")
    guest.ok("/api/admin/about", {"photo": ""}, ADMIN)
    check(guest.ok("/api/about")["photo"] is False and guest.request("/about/photo")[0] == 404, "photo removed")
    guest.ok("/api/admin/about", {"text": ""}, ADMIN)
    check("ToMateTo" in guest.ok("/api/about")["text"], "an empty text brings back the default")

    # Feedback: anonym, begrenzt, der Betreiber liest und loescht
    guest.refused(400, "/api/feedback", {"kind": "idea", "text": "   "})
    guest.refused(400, "/api/feedback", {"kind": "nope", "text": "hallo"})
    guest.refused(400, "/api/feedback", {"kind": "idea", "text": "x" * 2001})
    guest.ok("/api/feedback", {"kind": "bug", "text": "Das Brett wackelt", "page": "/play"})
    status, body, _ = guest.request("/api/admin/feedback", headers=ADMIN)
    items = json.loads(body)["items"]
    check(status == 200 and len(items) == 1 and items[0]["text"] == "Das Brett wackelt" and items[0]["page"] == "/play"
          and set(items[0]) == {"id", "ts", "kind", "text", "page"}, f"feedback stored without any person: {items}")
    check(guest.request("/api/admin/feedback")[0] == 401, "the admin login is needed to read feedback")
    for number in range(4):
        guest.ok("/api/feedback", {"kind": "idea", "text": f"Idee {number}"})
    guest.refused(429, "/api/feedback", {"kind": "idea", "text": "zu viel"})
    left = guest.ok("/api/admin/feedback", {"delete": items[0]["id"]}, ADMIN)["items"]
    check(len(left) == 4 and all(i["id"] != items[0]["id"] for i in left), "a message is deleted")
    for item in left:
        guest.ok("/api/admin/feedback", {"delete": item["id"]}, ADMIN)


# ---------------------------------------------------------------- eigene Spiele

def test_variants(base: str) -> None:
    guest = Client(base)
    listing = guest.ok("/api/variants")
    check(listing["variants"][0]["builtin"] and listing["limits"]["total"] == 0, "only the builtin game at first")
    standard_id = listing["variants"][0]["id"]
    guest.refused(401, "/api/variants", tiny_variant())

    maker, other = register(base, "Macher"), register(base, "Andere")
    pieces = tiny_variant()["pieces"]
    rejected = {
        "empty name": tiny_variant(name="  "),
        "board too big": tiny_variant(width=21),   # bis 20x20
        "no pieces": tiny_variant(pieces=[]),
        "same picture": tiny_variant(pieces=[pieces[0], {**pieces[1], "image": 0}]),
        "overlap with mirrored black": tiny_variant(pieces=[pieces[0], {**pieces[1], "start": [[2, 4]]}]),
        "middle row": tiny_variant(pieces=[pieces[0], {**pieces[1], "start": [[0, 2]]}]),
        "king and pawn": tiny_variant(pieces=[{**pieces[0], "pawn": True}, pieces[1]]),
        # Der schwarze "Drache" auf c4 springt 3 vor auf den weissen Koenig.
        "check at start": tiny_variant(pieces=[pieces[0], {**pieces[1], "start": [[2, 1]],
                                                          "jumps": [[0, 3, 1, 1]]}]),
        "float size": tiny_variant(width=5.5),
        "huge jump": tiny_variant(pieces=[pieces[0], {**pieces[1], "jumps": [[99, 0, 1, 1]]}]),
    }
    for reason, definition in rejected.items():
        status, answer = other.json("/api/variants", definition)
        check(status == 400 and answer.get("error"), f"variant rejected ({reason}): {status} {answer}")

    # Acht gleichzeitige Speicherversuche: genau drei kommen durch.
    results = parallel([lambda i=i: maker.json("/api/variants", tiny_variant(name=f"Spiel {i}"))
                        for i in range(8)])
    created = [data["id"] for status, data in results if status == 200]
    check(len(created) == 3 and sorted(s for s, _ in results) == [200] * 3 + [409] * 5,
          f"three games per account, also in parallel: {results}")
    limits = maker.ok("/api/variants")["limits"]
    check(limits == {"mine": 3, "per_user": 3, "total": 3, "max_total": 60}, f"limits: {limits}")

    other.refused(404, f"/api/variants/{created[0]}/delete", {})
    guest.refused(401, f"/api/variants/{created[0]}/delete", {})
    maker.refused(404, f"/api/variants/{standard_id}/delete", {})
    maker.ok(f"/api/variants/{created[0]}/delete", {})
    again = maker.ok("/api/variants", tiny_variant(name="Nachschlag"))["id"]

    # Andere duerfen die Spiele sehen und ausprobieren.
    seen = other.ok(f"/api/variants/{again}")
    check(seen["owner"] == "Macher" and not seen["mine"] and maker.ok(f"/api/variants/{again}")["mine"],
          f"others see who made it: {seen['owner']}")
    state = guest.ok(f"/api/variants/{again}/state", {"moves": []})
    dragon = sorted(m[1] for m in state["legal"] if m[0] == 0)
    # Rot auf a1: Gleiten 2 vor (a2, a3) und der schlagende Sprung nach b3.
    check(sorted(state["attacks"]["0"]) == [5, 10, 11], f"attack squares of the dragon: {state['attacks'].get('0')}")
    check("20" in state["attacks"], "attack squares are given for both colours")
    standard = guest.ok(f"/api/variants/{standard_id}/state", {"moves": []})
    check(sorted(standard["lines"]["3"]) == [0, 1, 2, 4, 5, 6, 7, 10, 11, 12, 17, 19, 21, 24, 27, 30, 35, 39, 43, 51]
          and sorted(standard["attacks"]["3"]) == [2, 4, 10, 11, 12],
          "queen: red lines pass own pieces and stop at the enemy; real attacks do not pass")
    check(dragon == [5, 10, 11], f"dragon moves from a1: {dragon}")
    move = next(m for m in state["legal"] if m[0] == 0 and m[1] == 11)
    after = guest.ok(f"/api/variants/{again}/state", {"moves": [move[:4]]})
    check(after["turn"] == "b" and after["cells"][11] is not None, "variant move applied")
    guest.refused(400, f"/api/variants/{again}/state", {"moves": [[0, 24, -1, 0]]})

    # Zusammen hoechstens 60: auffuellen, bis nichts mehr geht.
    number = 0
    while guest.ok("/api/variants")["limits"]["total"] < 59:
        number += 1
        filler = register(base, f"Voll{number}")
        for i in range(min(3, 59 - guest.ok("/api/variants")["limits"]["total"])):
            filler.ok("/api/variants", tiny_variant(name=f"F{number}-{i}"))
    last = [register(base, f"Letzte{i}") for i in range(5)]
    results = parallel([lambda c=c: c.json("/api/variants", tiny_variant(name="Letztes")) for c in last])
    check(sorted(s for s, _ in results) == [200] + [409] * 4, f"60 games in total, also in parallel: {results}")
    check(any("60" in data.get("error", "") for _, data in results), "the message names the limit")
    check(guest.ok("/api/variants")["limits"]["total"] == 60, "exactly 60 stored")
    other.refused(409, "/api/variants", tiny_variant(), containing="60")


# ---------------------------------------------------------------- Mensch gegen Mensch

def move_by_squares(client: Client, match_id: int, source: str, target: str, expect: int = 200):
    """Zieht in Standardschach, z.B. 'e2' -> 'e4'."""
    view = client.ok(f"/api/matches/{match_id}")
    index = lambda s: (int(s[1]) - 1) * 8 + "abcdefgh".index(s[0])
    move = next((m[:4] for m in view["state"]["legal"] if m[0] == index(source) and m[1] == index(target)),
                [index(source), index(target), -1, 0])
    status, data = client.json(f"/api/matches/{match_id}/move", {"move": move, "ply": view["ply"]})
    check(status == expect, f"{client.name} {source}{target} -> {status} {data.get('error', '')}")
    return data


def new_match(white: Client, black: Client, variant_id: int) -> int:
    invite = white.ok("/api/invites", {"to": black.id, "variant_id": variant_id, "color": "w"})
    return black.ok(f"/api/invites/{invite['id']}/accept", {})["match_id"]


def test_matches(base: str, runtime: Path) -> None:
    guest = Client(base)
    anton, berta, carl = register(base, "Anton"), register(base, "Berta"), register(base, "Carl")
    standard_id = guest.ok("/api/variants")["variants"][0]["id"]
    guest.refused(401, "/api/players")
    players = anton.ok("/api/players")["players"]
    names = [p["name"] for p in players]
    check("Berta" in names and "Anton" not in names, "player list shows everyone else")
    check(not any("email" in p or "password" in p for p in players), "player list never contains mails")
    check(next(p for p in players if p["name"] == "Berta")["online"], "recently active players are online")

    anton.refused(400, "/api/invites", {"to": anton.id, "variant_id": standard_id, "color": "r"})
    anton.refused(404, "/api/invites", {"to": 999999, "variant_id": standard_id, "color": "r"})
    anton.refused(404, "/api/invites", {"to": berta.id, "variant_id": 999999, "color": "r"})
    anton.refused(400, "/api/invites", {"to": berta.id, "variant_id": standard_id, "color": "x"})
    guest.refused(401, "/api/invites", {"to": berta.id, "variant_id": standard_id, "color": "r"})

    invite = anton.ok("/api/invites", {"to": berta.id, "variant_id": standard_id, "color": "w"})["id"]
    anton.refused(409, "/api/invites", {"to": berta.id, "variant_id": standard_id, "color": "w"},
                  containing="offene Anfrage an Berta")
    anton.refused(409, "/api/invites", {"to": carl.id, "variant_id": standard_id, "color": "r"},
                  containing="offene Anfrage")
    incoming = berta.ok("/api/overview")["incoming"]
    check(len(incoming) == 1 and incoming[0]["name"] == "Anton" and incoming[0]["game"] == "Standardschach",
          f"Berta gets the request: {incoming}")
    check(berta.ok("/api/status")["invites"] == 1, "badge counts the invitation")
    check(len(anton.ok("/api/overview")["outgoing"]) == 1, "Anton sees the open request")
    carl.refused(404, f"/api/invites/{invite}/accept", {})
    anton.refused(404, f"/api/invites/{invite}/accept", {})   # nicht die eigene annehmen
    berta.refused(404, f"/api/invites/{invite}/cancel", {})
    berta.ok(f"/api/invites/{invite}/decline", {})
    berta.refused(409, f"/api/invites/{invite}/accept", {})

    invite = anton.ok("/api/invites", {"to": berta.id, "variant_id": standard_id, "color": "w"})["id"]
    anton.ok(f"/api/invites/{invite}/cancel", {})
    berta.refused(409, f"/api/invites/{invite}/accept", {})

    invite = anton.ok("/api/invites", {"to": berta.id, "variant_id": standard_id, "color": "w"})["id"]
    sql(runtime, "UPDATE invites SET created = created - 700000 WHERE id = ?", (invite,))
    check(berta.ok("/api/overview")["incoming"] == [], "old invitations disappear")
    berta.refused(409, f"/api/invites/{invite}/accept", {})

    matches_before = sql(runtime, "SELECT COUNT(*) FROM matches")[0][0]
    invite = anton.ok("/api/invites", {"to": berta.id, "variant_id": standard_id, "color": "w"})["id"]
    results = parallel([lambda: berta.json(f"/api/invites/{invite}/accept", {}) for _ in range(5)])
    accepted = [d for s, d in results if s == 200]
    check(len(accepted) == 1, f"an invitation creates exactly one game: {results}")
    match = accepted[0]["match_id"]
    check(sql(runtime, "SELECT COUNT(*) FROM matches")[0][0] == matches_before + 1, "one match row")

    view = anton.ok(f"/api/matches/{match}")
    check(view["color"] == "w" and view["white"]["name"] == "Anton" and view["black"]["name"] == "Berta"
          and len(view["state"]["legal"]) == 20, "match starts with Anton as white")
    unchanged = anton.ok(f"/api/matches/{match}?v={view['version']}")
    check(unchanged.get("unchanged") is True and "state" not in unchanged, "cheap answer when nothing changed")
    carl.refused(404, f"/api/matches/{match}")
    carl.refused(404, f"/api/matches/{match}/move", {"move": [12, 28, -1, 1], "ply": 0})
    carl.refused(404, f"/api/matches/{match}/resign", {})
    guest.refused(401, f"/api/matches/{match}")
    berta.refused(409, f"/api/matches/{match}/move", {"move": [52, 36, -1, 1], "ply": 0}, containing="nicht am Zug")
    anton.refused(400, f"/api/matches/{match}/move", {"move": [12, 36, -1, 0], "ply": 0}, containing="nicht erlaubt")
    anton.refused(400, f"/api/matches/{match}/move", {"move": "e2e4", "ply": 0})
    anton.refused(409, f"/api/matches/{match}/move", {"move": [12, 28, -1, 1], "ply": 5})
    anton.refused(409, f"/api/matches/{match}/resign", {}, containing="Abbrechen")
    anton.refused(409, f"/api/matches/{match}/draw", {"action": "offer"})

    # Narrenmatt: Berta gewinnt -> 1016 gegen 984
    move_by_squares(anton, match, "f2", "f3")
    check(berta.ok("/api/status")["my_turn"] == 1, "badge: your turn")
    move_by_squares(berta, match, "e7", "e5")
    move_by_squares(anton, match, "g2", "g4")
    final = move_by_squares(berta, match, "d8", "h4")
    check(final["status"] == "finished" and final["winner"] == "b" and final["reason"] == "checkmate"
          and final["state"]["legal"] == [], f"fool's mate ends the game: {final.get('reason')}")
    check(rating(berta) == 1016 and rating(anton) == 984, f"Elo: {rating(berta)} / {rating(anton)}")
    check(final["white_delta"] == -16 and final["white"]["rating"] == 1000, "view shows the change")
    me = anton.ok("/api/status")["user"]
    check((me["wins"], me["losses"], me["draws"]) == (0, 1, 0), "loss counted")
    anton.refused(409, f"/api/matches/{match}/move", {"move": [12, 28, -1, 1], "ply": 4}, containing="Ende")
    anton.refused(409, f"/api/matches/{match}/resign", {})

    # Freundschaftsspiel: gleiche Partie, aber Elo und Bilanz bleiben, wie sie sind
    invite = anton.ok("/api/invites", {"to": berta.id, "variant_id": standard_id, "color": "w", "friendly": True})
    incoming = berta.ok("/api/overview")["incoming"]
    check(incoming[0]["friendly"] is True, "the invitation says it is a friendly game")
    friendly = berta.ok(f"/api/invites/{invite['id']}/accept", {})["match_id"]
    check(anton.ok(f"/api/matches/{friendly}")["friendly"] is True, "the match view says it is friendly")
    move_by_squares(anton, friendly, "f2", "f3")
    move_by_squares(berta, friendly, "e7", "e5")
    move_by_squares(anton, friendly, "g2", "g4")
    final = move_by_squares(berta, friendly, "d8", "h4")
    check(final["status"] == "finished" and final["white_delta"] == 0, "friendly game ends without a change")
    check(rating(berta) == 1016 and rating(anton) == 984, f"friendly game keeps Elo: {rating(berta)} / {rating(anton)}")
    me = anton.ok("/api/status")["user"]
    check((me["wins"], me["losses"], me["draws"]) == (0, 1, 0), "friendly game is not in the record")
    stats = berta.ok(f"/api/profile/{anton.id}")["stats"]
    check([e["unrated"] for e in stats["elo"]] == [False, True] and stats["start"] == 1000
          and stats["elo"][0]["r"] == 984, f"profile history: rated loss, then friendly game: {stats['elo']}")
    check(stats["games"][0]["game"] == "Standardschach" and stats["games"][0]["played"] == 2, "games per variant")

    # Aufgeben mit unterschiedlicher Wertung; beide gleichzeitig -> nur einmal
    match = new_match(anton, berta, standard_id)
    move_by_squares(anton, match, "e2", "e4")
    move_by_squares(berta, match, "e7", "e5")
    results = parallel([lambda: anton.json(f"/api/matches/{match}/resign", {}),
                        lambda: berta.json(f"/api/matches/{match}/resign", {}),
                        lambda: anton.json(f"/api/matches/{match}/resign", {})])
    check(sorted(s for s, _ in results) == [200, 409, 409], f"a game ends only once: {[s for s, _ in results]}")
    winner = anton.ok(f"/api/matches/{match}")["winner"]
    delta = rating_change(984, 1016, 1.0 if winner == "w" else 0.0)
    check(rating(anton) == 984 + delta and rating(berta) == 1016 - delta,
          f"rated exactly once with the standard formula: {rating(anton)} {rating(berta)}, delta {delta}")

    # Abbrechen zaehlt nicht
    before = (rating(anton), rating(berta))
    match = new_match(anton, berta, standard_id)
    move_by_squares(anton, match, "e2", "e4")
    aborted = berta.ok(f"/api/matches/{match}/abort", {})
    check(aborted["status"] == "aborted" and (rating(anton), rating(berta)) == before, "abort is not rated")

    # Remis: Angebot verfaellt durch einen Zug, spaeter angenommen
    match = new_match(anton, carl, standard_id)
    move_by_squares(anton, match, "e2", "e4")
    move_by_squares(carl, match, "e7", "e5")
    anton.refused(409, f"/api/matches/{match}/abort", {})
    carl.refused(409, f"/api/matches/{match}/draw", {"action": "accept"})
    offered = anton.ok(f"/api/matches/{match}/draw", {"action": "offer"})
    check(offered["draw_offer"] == "w", "offer visible")
    anton.refused(409, f"/api/matches/{match}/draw", {"action": "accept"})
    move_by_squares(anton, match, "g1", "f3")           # eigener Zug: Angebot bleibt
    check(carl.ok(f"/api/matches/{match}")["draw_offer"] == "w", "own move keeps the offer")
    move_by_squares(carl, match, "b8", "c6")            # Zug des Gegners: abgelehnt
    check(carl.ok(f"/api/matches/{match}")["draw_offer"] == "", "a move declines the offer")
    carl.refused(409, f"/api/matches/{match}/draw", {"action": "accept"})
    before = (rating(anton), rating(carl))
    carl.ok(f"/api/matches/{match}/draw", {"action": "offer"})
    drawn = anton.ok(f"/api/matches/{match}/draw", {"action": "accept"})
    delta = rating_change(before[0], before[1], 0.5)
    check(drawn["status"] == "finished" and drawn["winner"] == "" and drawn["reason"] == "agreement"
          and (rating(anton), rating(carl)) == (before[0] + delta, before[1] - delta),
          f"agreed draw is rated as 0.5: {before} -> {(rating(anton), rating(carl))}")

    # dreifache Stellungswiederholung
    match = new_match(berta, carl, standard_id)
    for _ in range(2):
        for client, source, target in [(berta, "g1", "f3"), (carl, "g8", "f6"), (berta, "f3", "g1"),
                                       (carl, "f6", "g8")]:
            result = move_by_squares(client, match, source, target)
    check(result["status"] == "finished" and result["reason"] == "repetition", f"repetition: {result.get('reason')}")

    # Zeit: erst nach langer Untaetigkeit, nur wer nicht am Zug ist
    match = new_match(anton, berta, standard_id)
    move_by_squares(anton, match, "e2", "e4")
    move_by_squares(berta, match, "e7", "e5")
    move_by_squares(anton, match, "d2", "d4")
    anton.refused(409, f"/api/matches/{match}/claim", {})
    sql(runtime, "UPDATE matches SET last_move = last_move - 300000 WHERE id = ?", (match,))
    berta.refused(409, f"/api/matches/{match}/claim", {})
    claimed = anton.ok(f"/api/matches/{match}/claim", {})
    check(claimed["winner"] == "w" and claimed["reason"] == "timeout", "claim after three idle days")

    # eigenes Spiel gegeneinander; es bleibt spielbar, auch wenn es geloescht wird
    owner = register(base, "Erfinder")
    sql(runtime, "DELETE FROM variants WHERE id = (SELECT MAX(id) FROM variants WHERE builtin = 0)")
    variant_id = owner.ok("/api/variants", tiny_variant(name="Drachenkampf"))["id"]
    invite = anton.ok("/api/invites", {"to": carl.id, "variant_id": variant_id, "color": "b"})["id"]
    owner.ok(f"/api/variants/{variant_id}/delete", {})
    match = carl.ok(f"/api/invites/{invite}/accept", {})["match_id"]
    view = carl.ok(f"/api/matches/{match}")
    check(view["color"] == "w" and view["game"] == "Drachenkampf" and view["definition"]["width"] == 5,
          "invitee plays the offered game, inviter chose black")
    move = next(m[:4] for m in view["state"]["legal"] if m[0] == 0 and m[1] == 11)
    after = carl.ok(f"/api/matches/{match}/move", {"move": move, "ply": 0})
    check(after["history"] == ["Drache a1–b3"] and after["state"]["turn"] == "b", f"history: {after['history']}")
    overview = anton.ok("/api/overview")
    check(any(m["id"] == match and m["my_turn"] for m in overview["active"]), "running game listed with turn")
    check(len(overview["ended"]) >= 4, "finished games listed")

    total = sql(runtime, "SELECT SUM(rating - 1000) FROM users")[0][0]
    check(total == 0, f"Elo points only move between players: {total}")

    # Immer nur eine Anfrage zur Zeit - auch bei gleichzeitigen Klicks
    targets = [register(base, f"Ziel{i}") for i in range(6)]
    results = parallel([lambda t=t: carl.json("/api/invites", {"to": t.id, "variant_id": standard_id, "color": "r"})
                        for t in targets])
    check(sorted(s for s, _ in results) == [200] + [409] * 5,
          f"one open invitation at a time, also in parallel: {[s for s, _ in results]}")
    check(len(carl.ok("/api/overview")["outgoing"]) == 1, "exactly one open invitation")
    open_id = carl.ok("/api/overview")["outgoing"][0]["id"]
    receiver = next(t for t in targets if t.ok("/api/overview")["incoming"])
    # Eine eingegangene Anfrage hindert nicht daran, selbst eine zu schicken.
    receiver.ok("/api/invites", {"to": carl.id, "variant_id": standard_id, "color": "r"})
    other = next(t for t in targets if t is not receiver)
    free = {"to": other.id, "variant_id": standard_id, "color": "r"}
    carl.refused(409, "/api/invites", free)
    receiver.ok(f"/api/invites/{open_id}/accept", {})        # angenommen -> wieder frei
    second = carl.ok("/api/invites", free)["id"]
    other.ok(f"/api/invites/{second}/decline", {})           # abgelehnt -> wieder frei
    third = carl.ok("/api/invites", free)["id"]
    carl.ok(f"/api/invites/{third}/cancel", {})              # zurueckgezogen -> wieder frei
    fourth = carl.ok("/api/invites", free)["id"]
    sql(runtime, "UPDATE invites SET created = created - 700000 WHERE id = ?", (fourth,))
    carl.ok("/api/invites", free)                            # verfallen -> wieder frei


# ---------------------------------------------------------------- gegen die Engine

def test_social(base: str, runtime: Path) -> None:
    """Freunde, Nachrichten, Fernschach und die Spielsuche."""
    guest = Client(base)
    ada, ben, cy = register(base, "FreundAda"), register(base, "FreundBen"), register(base, "FreundCy")
    standard_id = guest.ok("/api/variants")["variants"][0]["id"]
    for path in ("/api/friends", "/api/messages"):
        guest.refused(401, path)
    check(ada.ok("/api/friends") == {"friends": [], "incoming": [], "outgoing": []}, "no friends at the start")
    found = [p["name"] for p in ada.ok("/api/players?q=freundb")["players"]]
    check(found == ["FreundBen"], f"player search by name: {found}")

    # Schreiben nur mit Freunden oder Gegnern einer Partie
    ada.refused(403, f"/api/messages/{ben.id}", {"body": "Hallo"}, containing="Freunden")
    ada.refused(400, "/api/friends", {"to": ada.id})
    ada.refused(404, "/api/friends", {"to": 999999})
    ada.ok("/api/friends", {"to": ben.id})
    ada.refused(409, "/api/friends", {"to": ben.id}, containing="unterwegs")
    check(ben.ok("/api/status")["friend_requests"] == 1, "badge counts the friend request")
    check([p["name"] for p in ben.ok("/api/friends")["incoming"]] == ["FreundAda"], "Ben sees the request")
    ben.refused(404, f"/api/friends/{cy.id}/accept", {})
    ada.refused(404, f"/api/friends/{ben.id}/accept", {})   # die eigene Anfrage nicht selbst annehmen
    ben.ok(f"/api/friends/{ada.id}/accept", {})
    check([p["name"] for p in ada.ok("/api/friends")["friends"]] == ["FreundBen"], "friends on both sides")
    ada.refused(409, "/api/friends", {"to": ben.id}, containing="befreundet")

    # Nachrichten
    ada.refused(400, f"/api/messages/{ben.id}", {"body": "   "})
    ada.refused(400, f"/api/messages/{ben.id}", {"body": "x" * 501})
    ada.ok(f"/api/messages/{ben.id}", {"body": "Hallo Ben <b>fett</b>"})
    check(ben.ok("/api/status")["unread_messages"] == 1, "unread message is counted")
    thread = ben.ok(f"/api/messages/{ada.id}")
    check([m["body"] for m in thread["messages"]] == ["Hallo Ben <b>fett</b>"], f"thread text kept as text: {thread}")
    check(ben.ok("/api/status")["unread_messages"] == 0, "reading marks messages as seen")
    ben.ok(f"/api/messages/{ada.id}", {"body": "Hi Ada"})
    after = ada.ok(f"/api/messages/{ben.id}?after={thread['messages'][0]['id']}")["messages"]
    check([m["body"] for m in after] == ["Hi Ada"], f"only new messages after id: {after}")
    check(ada.ok("/api/messages")["conversations"][0]["name"] == "FreundBen", "conversation list")
    cy.refused(403, f"/api/messages/{ada.id}", {"body": "Hallo"})
    ada.ok(f"/api/friends/{ben.id}/remove", {})
    check(ada.ok("/api/friends")["friends"] == [], "friend removed")
    ben.ok(f"/api/friends", {"to": ada.id})
    ada.ok("/api/friends", {"to": ben.id})      # er hat zuerst gefragt: das ist eine Zusage
    check(len(ada.ok("/api/friends")["friends"]) == 1, "asking someone who asked you means yes")

    # Fernschach: mehrere Anfragen gleichzeitig, keine Zeitgrenze
    slow = ada.ok("/api/invites", {"to": ben.id, "variant_id": standard_id, "color": "w", "slow": True})["id"]
    ada.refused(409, "/api/invites", {"to": ben.id, "variant_id": standard_id, "color": "w", "slow": True},
                containing="schon geschickt")
    ada.ok("/api/invites", {"to": cy.id, "variant_id": standard_id, "color": "w", "slow": True})
    live = ada.ok("/api/invites", {"to": cy.id, "variant_id": standard_id, "color": "w"})["id"]
    banner = ben.ok("/api/status")["invite"]
    check(banner and banner["id"] == slow and banner["slow"] and banner["from"] == "FreundAda",
          f"the invitation stays in the status: {banner}")
    match_id = ben.ok(f"/api/invites/{slow}/accept", {})["match_id"]
    check(ben.ok("/api/status")["invite"] is None, "no banner after accepting")
    view = ada.ok(f"/api/matches/{match_id}")
    check(view["slow"] is True and view["claim_after"] >= 30 * 24 * 3600, "correspondence games never time out quickly")
    sql(runtime, "UPDATE matches SET last_move = last_move - 10000000 WHERE id = ?", (match_id,))
    move_by_squares(ada, match_id, "e2", "e4")
    sql(runtime, "UPDATE matches SET last_move = last_move - 1000000 WHERE id = ?", (match_id,))
    ada.refused(409, f"/api/matches/{match_id}/claim", {}, containing="noch nicht")
    ada.ok(f"/api/invites/{live}/cancel", {})

    # Spielsuche
    dan, eva = register(base, "SucheDan"), register(base, "SucheEva")
    dan.refused(400, "/api/seek", {"variant_id": "x"})
    dan.refused(404, "/api/seek", {"variant_id": 999999})
    first = dan.ok("/api/seek", {"variant_id": standard_id})
    check(first["state"] == "waiting" and not first["fallback"], f"searching: {first}")
    check(first["rating"] == 1000, "the search knows the rating")
    second = eva.ok("/api/seek", {"variant_id": standard_id})
    check(second["state"] == "matched", f"second searcher is paired at once: {second}")
    again = dan.ok("/api/seek", {"variant_id": standard_id})
    check(again["state"] == "matched" and again["match_id"] == second["match_id"], "first searcher learns the match")
    names = {dan.ok(f"/api/matches/{second['match_id']}")[k]["name"] for k in ("white", "black")}
    check(names == {"SucheDan", "SucheEva"}, f"the paired match has both players: {names}")
    # nach zehn Sekunden: Vorschlag Engine; die Suche der Anderen wird gezeigt
    sql(runtime, "SELECT 1")
    third = dan.ok("/api/seek", {"variant_id": standard_id})
    check(third["state"] == "waiting" and third["others"] == [], f"alone again: {third}")
    dan.ok("/api/seek/stop", {})
    gone = eva.ok("/api/seek", {"variant_id": standard_id})
    check(gone["state"] == "waiting" and gone["searching"] == 1, f"stopped searches vanish: {gone}")
    eva.ok("/api/seek/stop", {})

    # Profile
    png = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
    view = guest.ok(f"/api/profile/{ada.id}")
    check(view["name"] == "FreundAda" and view["avatar"] == 0 and view["relation"] == "none", f"public profile: {view}")
    guest.refused(404, "/api/profile/999999")
    ada.refused(400, "/api/profile", {"bio": "x" * 401})
    ada.refused(400, "/api/profile", {"theme": "neon"})
    ada.refused(400, "/api/profile", {"avatar": "data:image/png;base64,AAAA"})
    ada.refused(400, "/api/profile", {"avatar": "https://example.org/x.png"})
    updated = ada.ok("/api/profile", {"bio": "Ich spiele <i>gern</i> Schach.", "theme": "blau", "avatar": png})
    check(updated["bio"] == "Ich spiele <i>gern</i> Schach." and updated["theme"] == "blau" and updated["avatar"] == 1,
          f"profile saved: {updated}")
    status, picture, headers = guest.request(f"/profile/avatar/{ada.id}")
    check(status == 200 and headers.get("Content-Type") == "image/png" and picture[1:4] == b"PNG", "avatar is served")
    check(ada.ok("/api/status")["theme"] == "blau", "the theme is in the status")
    check(ben.ok(f"/api/profile/{ada.id}")["relation"] == "friends", "relation as seen by a friend")
    check(cy.ok(f"/api/profile/{ada.id}")["relation"] in ("none", "asking", "asked"), "relation as seen by others")
    visitor = Client(base, "Besucher")
    visitor.ok("/api/guest", {"name": "ProfilGast"})
    visitor.refused(403, "/api/profile", {"avatar": png}, containing="Gäste")
    ada.ok("/api/profile", {"avatar": ""})
    check(guest.request(f"/profile/avatar/{ada.id}")[0] == 404, "avatar removed")
    gone = register(base, "ProfilWeg")
    gone.ok(f"/api/friends", {"to": ada.id})
    gone.ok("/api/profile", {"bio": "bald weg", "avatar": png})
    gone.ok("/api/account/delete", {"password": PASSWORD, "delete_games": False})
    check(sql(runtime, "SELECT COUNT(*) FROM friendships WHERE a_id = ? OR b_id = ?", (gone.id, gone.id))[0][0] == 0,
          "deleting an account removes its friendships")
    check(sql(runtime, "SELECT COUNT(*) FROM profiles WHERE user_id = ?", (gone.id,))[0][0] == 0, "... and its profile")
    check(guest.request(f"/profile/avatar/{gone.id}")[0] == 404, "... and its picture")


def test_engine_levels(base: str, runtime: Path) -> None:
    """Acht Stufen mit Elo: gewertet wie Spieler, aber ohne Zug zurueck und nie fuer Gaeste."""
    from engine_levels import EngineRatings, LADDER, pick_line
    guest = Client(base)
    levels = guest.ok("/api/engine-levels")
    for kind in ("chess", "variant"):
        check([l["id"] for l in levels[kind]] == [f"l{n}" for n in range(1, 9)], f"{kind} ladder: {levels[kind]}")
        check([l["elo"] for l in levels[kind]] == sorted(l["elo"] for l in levels[kind]), "the ladder rises")
    player = register(base, "StufenSpieler")
    player.refused(400, "/api/engine-game", {"color": "w", "level": "l9"}, containing="Spielstufe")
    player.refused(400, "/api/engine-game", {"color": "w", "level": 3}, containing="Spielstufe")
    free_all_slots(runtime)
    started = player.ok("/api/engine-game", {"color": "w", "level": "l3"})
    check(started["level"] == "l3" and started["level_name"] == "Einsteiger" and started["engine_elo"] == 1150
          and started["rated"] is True, f"the level shows in the game: {started}")
    player.ok(f"/api/engine-game/{started['id']}/move", {"move": "e2e4", "ply": 0})
    moved = player.ok(f"/api/engine-game/{started['id']}/think", {"ply": 1})
    check(moved["ply"] == 2, f"a weak level still answers: {moved['ply']}")
    undone = player.ok(f"/api/engine-game/{started['id']}/undo", {})
    check(undone["rated"] is False, "taking a move back makes the game unrated")
    player.ok(f"/api/engine-game/{started['id']}/resign", {})
    check(rating(player) == 1000, "an unrated game changes nothing")
    free_all_slots(runtime)

    # die Wertung selbst
    directory = Path(tempfile.mkdtemp(prefix="levels-"))
    database = Database(directory / "levels.db")
    with database.connect() as db:
        for number, (name, rating_now, guest_flag) in enumerate((("a", 1000, 0), ("g", 1000, 1)), start=1):
            db.execute("INSERT INTO users (id, name, name_key, password, rating, created, last_seen, guest) "
                       "VALUES (?, ?, ?, 'x', ?, 0, 0, ?)", (number, name, name, rating_now, guest_flag))
    ratings = EngineRatings(database)
    with database.transaction() as db:
        check(ratings.settle(db, 1, "chess", "l4", 1.0, 3) is None, "too few moves: nothing is rated")
        check(ratings.settle(db, 2, "chess", "l4", 1.0, 20) is None, "guests are never rated")
        check(ratings.settle(db, 1, "chess", "xx", 1.0, 20) is None, "an unknown level is never rated")
        won = ratings.settle(db, 1, "chess", "l4", 1.0, 20)        # Stufe 4 (1350) gegen 1000: ein dicker Gewinn
        check(won is not None and 10 <= won <= 16, f"beating a stronger level: {won}")
    table = {l["id"]: l for l in ratings.table("chess")}
    check(table["l4"]["elo"] < 1350 and table["l4"]["games"] == 1, f"the level lost a little: {table['l4']}")
    check({l["elo"] for l in ratings.table("variant")} == {e for _, _, e in LADDER}, "the other kind is untouched")
    with database.transaction() as db:
        for _ in range(300):      # die Stufe sinkt nie weit unter ihre Eichung
            ratings.settle(db, 1, "chess", "l4", 1.0, 20)
        check(ratings.rating(db, "chess", "mittel") >= 1350 - 250, "a level stays near its calibration")
        check(db.execute("SELECT wins FROM users WHERE id = 1").fetchone()["wins"] == 301, "the player's record counts")
    import random as _random
    lines = [{"mate": False, "score": 50, "moves": ["a"]}, {"mate": False, "score": 40, "moves": ["b"]},
             {"mate": False, "score": -900, "moves": ["c"]}]
    picked = {pick_line(lines, 100, 30.0, _random.Random(n))["moves"][0] for n in range(200)}
    check(picked == {"a", "b"}, f"weak play never picks a blunder beyond the margin: {picked}")
    mate = [{"mate": True, "score": 2, "moves": ["m"]}, {"mate": False, "score": 900, "moves": ["x"]}]
    check(pick_line(mate, 900, 500.0, _random.Random(1))["moves"][0] == "m", "a mate in reach is always played")
    shutil.rmtree(directory, ignore_errors=True)


def test_leaderboards_and_960(base: str, runtime: Path) -> None:
    """Bestenlisten (Spieler, Siege je Spiel, Stufen, Raetsel), Chess960-Start, Blind-Modus und Info-Knopf."""
    from movegen import random_960_fen
    anyone = Client(base)
    players = anyone.ok("/api/leaderboard")
    check(players["kind"] == "players" and isinstance(players["rows"], list), f"players board: {players}")
    check([r["rating"] for r in players["rows"]] == sorted((r["rating"] for r in players["rows"]), reverse=True),
          "the player board is sorted by Elo")
    engines = anyone.ok("/api/leaderboard?kind=engines")
    check(len(engines["rows"]) == 16 and all("rating" in r and "games" in r for r in engines["rows"]),
          f"both ladders are listed: {len(engines['rows'])}")
    puzzles = anyone.ok("/api/leaderboard?kind=puzzles")
    check(puzzles["kind"] == "puzzles" and isinstance(puzzles["rows"], list), "the puzzle board answers")
    wins = anyone.ok("/api/leaderboard?kind=wins&game=" + "x" * 200)
    check(wins["rows"] == [] and isinstance(wins["games"], list), "an unknown game gives an empty list")
    check(anyone.ok("/api/leaderboard?kind=nonsense")["kind"] == "players", "an unknown kind falls back to players")
    page = anyone.request("/top")[1].decode()
    check("boardKind" in page and "boardGame" in page, "the top page has the leaderboard dropdowns")

    # Chess960: gueltige Grundreihe
    for _ in range(200):
        fen = random_960_fen()
        rank = fen.split("/")[0]
        bishops = [i for i, c in enumerate(rank) if c == "b"]
        check(len(rank) == 8 and sorted(rank) == sorted("rnbqkbnr") and bishops[0] % 2 != bishops[1] % 2
              and rank.index("r") < rank.index("k") < rank.rindex("r"), f"a valid 960 row: {rank}")
        check(fen.split()[0].split("/")[7] == rank.upper() and fen.split()[2] == "-", "mirrored, without castling")
    player = register(base, "Chess960Spieler")
    free_all_slots(runtime)
    normal_game = player.ok("/api/engine-game", {"color": "w", "level": "l1"})
    check(normal_game["fen"].startswith("rnbqkbnr/"), "default games start normally")
    free_all_slots(runtime)
    strict = player.ok("/api/engine-game", {"color": "w", "level": "l1", "chess960": "yes"})
    check(strict["fen"].startswith("rnbqkbnr/"), "only a real true switches 960 on")
    free_all_slots(runtime)
    started = None
    for _ in range(12):
        started = player.ok("/api/engine-game", {"color": "w", "level": "l1", "chess960": True})
        if not started["fen"].startswith("rnbqkbnr/"):
            break
        free_all_slots(runtime)
    check(started is not None and not started["fen"].startswith("rnbqkbnr/") and " - - " in started["fen"],
          f"a shuffled start: {started['fen']}")
    check(len(started["legal"]) >= 18 if "legal" in started else True, "the shuffled start has moves")
    player.ok(f"/api/engine-game/{started['id']}/resign", {})
    free_all_slots(runtime)

    # Blind-Modus und Info-Knopf stehen auf den Spielseiten
    for path, needles in (("/chess", ("chess960", "blindBox")), ("/computer", ("blindBox",)),
                          ("/play", ("blindBox", "chess960")), ("/local", ("local960", "LOCAL")),
                          ("/match", ("blindBox", "infoBox")), ("/duels", ("infoBox",)),
                          ("/lobby", ("friendly", "seekStart")), ("/puzzles", ("infoBox",))):
        text = anyone.request(path)[1].decode()
        for needle in needles:
            check(needle in text, f"{path} has {needle}")

    # 960 fuer alle Spiele: Probestellung mit Startwert, gleicher Wert -> gleiche Aufstellung
    standard_id = next(v for v in anyone.ok("/api/variants")["variants"] if v["builtin"])["id"]
    plain = anyone.ok(f"/api/variants/{standard_id}/state", {"moves": []})
    mixed = anyone.ok(f"/api/variants/{standard_id}/state", {"moves": [], "chess960": 4711})
    again = anyone.ok(f"/api/variants/{standard_id}/state", {"moves": [], "chess960": 4711})
    check(mixed["cells"] != plain["cells"] and mixed["cells"] == again["cells"] and "definition" in mixed,
          "a 960 trial start is shuffled and repeatable")
    check(sorted(map(str, mixed["cells"][:8])) == sorted(map(str, plain["cells"][:8])), "960 keeps the same pieces")
    check(mixed["cells"][8:16] == plain["cells"][8:16], "960 leaves the pawns alone")

    # 960 und Blind gegen einen Menschen: beides steht in der Einladung und in der Partie
    white, black = register(base, "Blind960Weiss"), register(base, "Blind960Schwarz")
    invite = white.ok("/api/invites", {"to": black.id, "variant_id": standard_id, "color": "w",
                                       "chess960": True, "blind": True, "friendly": True})
    incoming = black.ok("/api/overview")["incoming"][0]
    check(incoming["chess960"] is True and incoming["blind"] is True, f"the invitation shows 960 and blind: {incoming}")
    match = black.ok(f"/api/invites/{invite['id']}/accept", {})["match_id"]
    view = white.ok(f"/api/matches/{match}")
    check(view["chess960"] is True and view["blind"] is True, "the match knows 960 and blind")
    check("chess960" in view["definition"] and view["state"]["cells"][:8] != plain["cells"][:8],
          "the match starts from a shuffled row")
    check(view["state"]["cells"][56:64] == [[c[0], 1] for c in view["state"]["cells"][:8]],
          "black mirrors the white row")
    first = view["state"]["legal"][0]
    moved = white.ok(f"/api/matches/{match}/move", {"move": first[:4], "ply": 0})
    check(moved["ply"] == 1, "a move in the 960 match works")
    active = black.ok("/api/overview")["active"][0]
    check(active["chess960"] is True and active["blind"] is True, "the running match shows 960 and blind")
    white.ok(f"/api/matches/{match}/resign", {})
    normal = white.ok("/api/invites", {"to": black.id, "variant_id": standard_id, "color": "w", "chess960": "yes"})
    check(black.ok("/api/overview")["incoming"][0]["chess960"] is False, "only a real true switches 960 on")
    white.ok(f"/api/invites/{normal['id']}/cancel", {})


def test_original_games_and_levels(base: str, runtime: Path) -> None:
    """Raetsel und Turniere nur fuer Original-Spiele; Raetsel-Schwierigkeit; die Pipeline fuer neue Spiele."""
    guest = Client(base)
    owner = register(base, "OriginalBauer")
    side_id = owner.ok("/api/variants", tiny_variant(name="Nebenspiel"))["id"]
    definition = json.dumps(tiny_variant(name="Nebenspiel"), ensure_ascii=False)
    standard = json.dumps(variants.standard_chess(), ensure_ascii=False)
    mate1 = [[13, 21, -1, 0], [52, 36, -1, 1], [14, 30, -1, 1]]
    for number, (rating_now, game, text) in enumerate(((300, "Standardschach", standard), (1000, "Standardschach", standard),
                                                       (1300, "Standardschach", standard), (1600, "Standardschach", standard),
                                                       (1000, "Nebenspiel", definition)), start=1):
        sql(runtime, "INSERT INTO puzzles (uid, game, definition, start, solution, mate_in, rating) VALUES (?, ?, ?, ?, ?, 1, ?)",
            (f"lv-{number}", game, text, json.dumps(mate1), json.dumps([[59, 31, -1, 0]]), rating_now))
    names = [g["name"] for g in guest.ok("/api/puzzles")["games"]]
    check("Standardschach" in names and "Nebenspiel" not in names, f"puzzles only for original games: {names}")
    levels = guest.ok("/api/puzzles")["levels"]
    check(levels["easy"] >= 1 and levels["medium"] >= 1 and levels["hard"] >= 1 and levels["expert"] >= 1, f"levels counted: {levels}")
    runner = register(base, "StufenLeser")
    runner.refused(400, "/api/puzzles/next", {"level": "unmoeglich"}, containing="Schwierigkeit")
    seen = {}
    for level in ("easy", "medium", "hard", "expert"):
        view = runner.ok("/api/puzzles/next", {"game": "Standardschach", "level": level})
        seen[level] = view["level"]
        check(view["level"] == level and view["game"] == "Standardschach", f"asked for {level}, got {view['level']}")
        runner.ok(f"/api/puzzles/{view['id']}/giveup", {})
    check(sorted(seen) == sorted(seen.values()), "each level gives a puzzle of that level")
    side_view = runner.request("/api/puzzles/next", {"game": "Nebenspiel"})
    check(side_view[0] == 404, "no puzzles for a game that is not original")

    # der Betreiber macht das Spiel zum Original
    check(guest.request(f"/api/admin/variants/{side_id}/original/set", {})[0] == 401, "only the admin marks originals")
    guest.ok(f"/api/admin/variants/{side_id}/original/set", {}, ADMIN)
    check("Nebenspiel" in [g["name"] for g in guest.ok("/api/puzzles")["games"]], "an original game gets its puzzles")
    check(guest.request("/api/admin/variants/1/original/set", {}, ADMIN)[0] == 404, "the built-in chess needs no mark")
    guest.ok(f"/api/admin/variants/{side_id}/original/clear", {}, ADMIN)
    check("Nebenspiel" not in [g["name"] for g in guest.ok("/api/puzzles")["games"]], "and loses them again")

    # Turniere: weitere nur fuer Original-Spiele
    folder = runtime / "tournament-nebenspiel"
    folder.mkdir(exist_ok=True)
    (folder / "index.json").write_text(json.dumps({"title": "Nebenspiel", "ready": True, "games": [{"number": 1}]}))
    (folder / "game-1.json").write_text(json.dumps({"number": 1, "moves": []}))
    main_folder = runtime / "tournament"
    main_folder.mkdir(exist_ok=True)
    (main_folder / "index.json").write_text(json.dumps({"title": "Standardschach", "ready": True, "games": [{"number": 1}]}))
    (main_folder / "game-1.json").write_text(json.dumps({"number": 1, "moves": []}))
    listed = lambda: [t["title"] for t in guest.ok("/api/tournament").get("tournaments", [])]
    check("Nebenspiel" not in listed(), f"no tournament list entry for a normal game: {listed()}")
    guest.ok(f"/api/admin/variants/{side_id}/original/set", {}, ADMIN)
    check("Nebenspiel" in listed(), f"... but for an original one: {listed()}")
    guest.ok(f"/api/admin/variants/{side_id}/original/clear", {}, ADMIN)
    shutil.rmtree(folder)
    shutil.rmtree(main_folder)

    # die Pipeline: Stand und Trockenlauf
    website = Path(__file__).resolve().parents[1]
    environment = {**os.environ, "TOMATETO_RUNTIME": str(runtime)}
    done = subprocess.run([sys.executable, str(website / "game_pipeline.py"), "status"], capture_output=True, text=True,
                          env=environment, timeout=60)
    check(done.returncode == 0 and "Nebenspiel" in done.stdout and "Standardschach" in done.stdout, f"pipeline status: {done.stdout[:200]} {done.stderr[:200]}")
    dry = subprocess.run([sys.executable, str(website / "game_pipeline.py"), "run", "Nebenspiel", "--dry-run"], capture_output=True,
                         text=True, env=environment, timeout=60)
    check(dry.returncode == 0 and all(step in dry.stdout for step in ("original", "training", "insights", "puzzles", "tournament"))
          and "--site-game Nebenspiel" in dry.stdout, f"dry run lists every step: {dry.stdout[:300]}")
    check(sql(runtime, "SELECT original FROM variants WHERE id = ?", (side_id,))[0][0] == 0, "a dry run changes nothing")
    marked = subprocess.run([sys.executable, str(website / "game_pipeline.py"), "run", "Nebenspiel", "--steps", "original"],
                            capture_output=True, text=True, env=environment, timeout=60)
    check(marked.returncode == 0 and sql(runtime, "SELECT original FROM variants WHERE id = ?", (side_id,))[0][0] == 1, "the first step marks the game")
    blocked = subprocess.run([sys.executable, str(website / "game_pipeline.py"), "run", "Nebenspiel", "--steps", "puzzles"],
                             capture_output=True, text=True, env={**environment, "TOMATETO_TRAINING_ALLOWED": "0"}, timeout=60)
    check(blocked.returncode != 0 and "gesperrt" in (blocked.stdout + blocked.stderr), "heavy steps are refused where training is forbidden")
    unknown = subprocess.run([sys.executable, str(website / "game_pipeline.py"), "run", "Nebenspiel", "--steps", "quatsch"],
                             capture_output=True, text=True, env=environment, timeout=60)
    check(unknown.returncode != 0, "an unknown step is refused")
    sql(runtime, "DELETE FROM variants WHERE id = ?", (side_id,))


def test_puzzles(base: str, runtime: Path) -> None:
    """Raetsel: genau eine Loesung, Tipps, Wertung fuer Spieler und Raetsel."""
    guest = Client(base)
    definition = variants.standard_chess()
    text = json.dumps(definition, ensure_ascii=False)
    mate1 = {"start": [[13, 21, -1, 0], [52, 36, -1, 1], [14, 30, -1, 1]], "solution": [[59, 31, -1, 0]]}
    mate2 = {"start": [[12, 28, -1, 1], [52, 36, -1, 1], [5, 26, -1, 0], [57, 42, -1, 0]],
             "solution": [[3, 39, -1, 0], [62, 45, -1, 0], [39, 53, -1, 0]]}
    for number, (item, mate_in, rating_now) in enumerate(((mate1, 1, 800), (mate2, 2, 1200), (mate1, 1, 900)), start=1):
        start = item["start"] if number != 3 else item["start"][:2] + [[14, 30, -1, 1]]
        sql(runtime, "INSERT INTO puzzles (uid, game, definition, start, solution, mate_in, rating) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (f"test-{number}", "Standardschach", text, json.dumps(start), json.dumps(item["solution"]), mate_in, rating_now))
    overview = guest.ok("/api/puzzles")
    check(overview["games"] == [{"name": "Standardschach", "count": 3}] and overview["player"] is None, f"overview: {overview}")
    guest.refused(401, "/api/puzzles/next", {})
    anna = register(base, "RaetselAnna")
    first = anna.ok("/api/puzzles/next", {"game": "Standardschach"})
    check(first["status"] == "open" and first["step"] == 0 and "solution" not in first, f"a fresh puzzle hides the solution: {sorted(first)}")
    again = anna.ok("/api/puzzles/next", {})
    check(again["id"] == first["id"], "an open puzzle comes back until it is finished")
    anna.refused(400, f"/api/puzzles/{first['id']}/move", {"move": [0, 63, -1, 0]}, containing="nicht erlaubt")
    anna.refused(400, f"/api/puzzles/{first['id']}/move", {"move": "e2e4"}, containing="Ungültig")
    anna.refused(409, f"/api/puzzles/{first['id']}/explore", {"step": 0, "line": []}, containing="beendet")
    # das Raetsel mit dem Matt in 2
    sql(runtime, "DELETE FROM puzzle_runs WHERE user_id = ?", (anna.id,))
    two = next(i for i in range(1, 8) if sql(runtime, "SELECT mate_in FROM puzzles WHERE id = ?", (i,)) and
               sql(runtime, "SELECT uid FROM puzzles WHERE id = ?", (i,))[0][0] == "test-2")
    sql(runtime, "INSERT INTO puzzle_runs (user_id, puzzle_id, started) VALUES (?, ?, 0)", (anna.id, two))
    view = anna.ok(f"/api/puzzles/{two}")
    check(view["color"] == "w" and view["mate_in"] == 2, f"two-move puzzle: {view['color']} {view['mate_in']}")
    hint1 = anna.ok(f"/api/puzzles/{two}/hint", {})
    check(hint1["hints"] == 1 and hint1["piece"] == "Dame" and hint1["from"] == 3 and "to" not in hint1, f"first hint: {hint1}")
    hint2 = anna.ok(f"/api/puzzles/{two}/hint", {})
    check(hint2["to"] == 39 and anna.ok(f"/api/puzzles/{two}/hint", {})["hints"] == 2, f"second hint shows the target: {hint2}")
    step = anna.ok(f"/api/puzzles/{two}/move", {"move": [3, 39, -1, 0]})
    check(step["correct"] and step["step"] == 2 and step["reply"] == [62, 45, -1, 0] and step["status"] == "open",
          f"the defender answers: {step.get('step')} {step.get('reply')}")
    done = anna.ok(f"/api/puzzles/{two}/move", {"move": [39, 53, -1, 0]})
    check(done["status"] == "solved" and done["delta"] == 0 and "solution" in done, f"solved with hints: {done.get('status')} {done.get('delta')}")
    check(anna.ok("/api/puzzles")["player"] == {"rating": 1000, "solved": 1, "failed": 0}, "hints give no Elo")
    check(sql(runtime, "SELECT attempts, rating FROM puzzles WHERE id = ?", (two,))[0] == (1, 1200.0), "... and do not change the puzzle")
    anna.refused(409, f"/api/puzzles/{two}/move", {"move": [3, 39, -1, 0]}, containing="beendet")
    # die Loesung durchklicken
    at0 = anna.ok(f"/api/puzzles/{two}/at/0")
    at1 = anna.ok(f"/api/puzzles/{two}/at/1")
    at3 = anna.ok(f"/api/puzzles/{two}/at/3")
    check(at0["step"] == 0 and at0["total"] == 3 and "move" not in at0, f"step 0 is the start: {at0.get('step')} {at0.get('total')}")
    check(at1["move"] == [3, 39, -1, 0] and at1["piece"] == "Dame" and at1["solver"] is True, f"step 1: {at1.get('move')} {at1.get('piece')}")
    check(at3["solver"] is True and at3["state"]["cells"] != at0["state"]["cells"], "the last step differs from the start")
    anna.refused(404, f"/api/puzzles/{two}/at/9", containing="Züge")
    # ein Raetsel ohne Tipp loesen und eines verfehlen
    view = anna.ok("/api/puzzles/next", {"game": "Standardschach"})
    check(view["mate_in"] == 1, "the next one is a mate in one")
    rating_before = sql(runtime, "SELECT rating FROM puzzles WHERE id = ?", (view["id"],))[0][0]
    solved = anna.ok(f"/api/puzzles/{view['id']}/move", {"move": [59, 31, -1, 0]})
    check(solved["status"] == "solved" and solved["delta"] > 0, f"solved without hints gives Elo: {solved.get('delta')}")
    after = anna.ok("/api/puzzles")["player"]
    check(after["rating"] > 1000 and after["solved"] == 2, f"rating went up: {after}")
    check(sql(runtime, "SELECT rating FROM puzzles WHERE id = ?", (view["id"],))[0][0] < rating_before, "the puzzle became easier")
    last = anna.ok("/api/puzzles/next", {"game": "Standardschach"})
    anna.refused(409, f"/api/puzzles/{last['id']}/at/1", containing="beendet")
    failed = anna.ok(f"/api/puzzles/{last['id']}/move", {"move": [48, 40, -1, 0]})
    check(failed["status"] == "failed" and failed["delta"] < 0 and failed["solution"], f"a wrong move ends the puzzle: {failed.get('status')} {failed.get('delta')}")
    # nach dem Ende darf man ausprobieren: eigene Zuege fuer beide Seiten, die Engine bewertet mit
    explore = f"/api/puzzles/{last['id']}/explore"
    tried = anna.ok(explore, {"step": 0, "line": [[48, 40, -1, 0]]})
    check(tried["state"]["turn"] != last["state"]["turn"] and tried["last"] == [48, 40, -1, 0] and tried["state"]["legal"],
          f"the tried move is on the board and the other side may answer: {tried.get('last')}")
    check(anna.ok(explore, {"step": 0, "line": []})["state"]["cells"] == last["state"]["cells"], "without moves: the puzzle position")
    anna.refused(400, explore, {"step": 0, "line": [[0, 63, -1, 0]]}, containing="nicht erlaubt")
    anna.refused(400, explore, {"step": 0, "line": "e2e4"}, containing="Zugfolge")
    anna.refused(404, explore, {"step": 9, "line": []}, containing="Züge")
    anna.refused(404, "/api/puzzles/next", {"game": "Standardschach"}, containing="Keine neuen")
    # ein anderes Matt als das gespeicherte: gilt und steht dann auch auf dem Brett
    for number, kind, stored in ((4, "mate", [48, 40, -1, 0]), (5, "material", [59, 31, -1, 0])):
        sql(runtime, "INSERT INTO puzzles (uid, game, definition, start, solution, mate_in, rating, kind, themes) "
            "VALUES (?, ?, ?, ?, ?, 1, 900, ?, ?)",
            (f"test-{number}", "Standardschach", text, json.dumps(mate1["start"]), json.dumps([stored]), kind,
             json.dumps(["fork"] if kind == "material" else [])))
    alt_id, material_id = (sql(runtime, "SELECT id FROM puzzles WHERE uid = ?", (f"test-{n}",))[0][0] for n in (4, 5))
    for pid in (alt_id, material_id):
        sql(runtime, "INSERT INTO puzzle_runs (user_id, puzzle_id, started) VALUES (?, ?, 0)", (anna.id, pid))
    alt = anna.ok(f"/api/puzzles/{alt_id}/move", {"move": [59, 31, -1, 0]})
    check(alt["status"] == "solved" and alt["last"] == [59, 31, -1, 0] and alt["state"]["status"] == "checkmate",
          f"another mate counts and is the one on the board: {alt.get('status')} {alt.get('last')}")
    check(anna.ok(f"/api/puzzles/{alt_id}")["last"] == [59, 31, -1, 0], "... also when the page is loaded again")
    mat = anna.ok(f"/api/puzzles/{material_id}")
    check(mat["kind"] == "material", "material puzzles are marked")
    check("themes" not in mat, "the theme is not shown before the end (it would be a hint)")
    wrong = anna.ok(f"/api/puzzles/{material_id}/move", {"move": [48, 40, -1, 0]})
    check(wrong["status"] == "failed", "in a material puzzle only the stored move counts")
    check(wrong["themes"] == ["fork"], f"after the end the theme is shown: {wrong.get('themes')}")
    # zwei gleichwertige Loesungen: beide gelten, der gespielte Zug steht auf dem Brett
    sql(runtime, "INSERT INTO puzzles (uid, game, definition, start, solution, mate_in, rating, alts) VALUES (?, ?, ?, ?, ?, 1, 900, ?)",
        ("test-6", "Standardschach", text, json.dumps(mate1["start"]), json.dumps([[48, 40, -1, 0]]), json.dumps([[[59, 31, -1, 0]]])))
    both_id = sql(runtime, "SELECT id FROM puzzles WHERE uid = 'test-6'")[0][0]
    sql(runtime, "INSERT INTO puzzle_runs (user_id, puzzle_id, started) VALUES (?, ?, 0)", (anna.id, both_id))
    second = anna.ok(f"/api/puzzles/{both_id}/move", {"move": [59, 31, -1, 0]})
    check(second["status"] == "solved" and second["correct"] and second["last"] == [59, 31, -1, 0] and second["solution"] == [[59, 31, -1, 0]],
          f"the second solution is accepted and executed: {second.get('status')} {second.get('last')}")
    check(anna.ok(f"/api/puzzles/{both_id}/at/1")["move"] == [59, 31, -1, 0], "... and stepping through shows that line")
    sql(runtime, "DELETE FROM puzzles WHERE uid IN ('test-4', 'test-5', 'test-6')")
    # Raetsel-Dateien: Motive und Start-Elo kommen mit; was aus den Dateien verschwindet, wird nicht mehr gestellt
    folder = Path(tempfile.mkdtemp(prefix="puzzle-files-"))
    material = {"start": mate1["start"], "solution": [[59, 31, -1, 0]], "mate_in": 1, "kind": "material",
                "themes": ["fork", "quiet"], "rating": 1234, "legal": 30}
    mate = {"start": mate2["start"], "solution": mate2["solution"], "mate_in": 2, "legal": 30}
    files = Database(folder / "files.db")

    def import_file(items: list) -> dict:
        (folder / "Standardschach-t1.json").write_text(json.dumps({"game": definition, "puzzles": items}), encoding="utf-8")
        Puzzles(files, Movegen(runtime / "bin" / "vmg_cli"), folder)
        with files.connect() as db:
            return {row["kind"]: row for row in db.execute("SELECT * FROM puzzles")}

    rows = import_file([material, mate])
    check(json.loads(rows["material"]["themes"]) == ["fork", "quiet"] and rows["material"]["rating"] == 1234,
          f"themes and start rating come from the file: {dict(rows['material'])}")
    check(rows["mate"]["rating"] == start_rating(2, 30) and not rows["mate"]["retired"], "mate puzzles keep the old rating")
    rows = import_file([material, dict(mate, themes=["back_rank"])])
    check(json.loads(rows["mate"]["themes"]) == ["back_rank"], f"themes added to an existing mate puzzle are taken over: {rows['mate']['themes']}")
    rows = import_file([mate])
    check(rows["material"]["retired"] == 1 and rows["mate"]["retired"] == 0, "a puzzle gone from the files is retired")
    rows = import_file([dict(material, solution=[[48, 40, -1, 0]], themes=["pin"]), mate])
    check(rows["material"]["retired"] == 0 and json.loads(rows["material"]["solution"]) == [[48, 40, -1, 0]]
          and json.loads(rows["material"]["themes"]) == ["pin"], "back in a file: active again, with the new solution")
    shutil.rmtree(folder, ignore_errors=True)
    visitor = Client(base, "Besucherin")
    visitor.ok("/api/guest", {"name": "RaetselGast"})
    seen = visitor.ok("/api/puzzles/next", {})
    gave = visitor.ok(f"/api/puzzles/{seen['id']}/giveup", {})
    check(gave["status"] == "failed" and gave["delta"] is None, f"guests practise without Elo: {gave.get('delta')}")


def test_rush(base: str, runtime: Path) -> None:
    """Raetsel-Rush: Zeit, drei Fehler, Punkte, Bestwerte, Profil."""
    text = json.dumps(variants.standard_chess(), ensure_ascii=False)
    start = [[13, 21, -1, 0], [52, 36, -1, 1], [14, 30, -1, 1]]
    sql(runtime, "DELETE FROM puzzles")      # nur die Raetsel dieses Tests
    for number, rating in enumerate((500, 600, 700, 800, 900, 1000, 1100), start=1):
        sql(runtime, "INSERT INTO puzzles (uid, game, definition, start, solution, mate_in, rating) VALUES (?, ?, ?, ?, ?, 1, ?)",
            (f"rush-{number}", "Standardschach", text, json.dumps(start), json.dumps([[59, 31, -1, 0]]), rating))
    guest = Client(base)
    check(guest.ok("/api/rush")["modes"][0]["id"] == "rush3" and guest.ok("/api/rush")["stats"] == [], "rush overview is public")
    guest.refused(401, "/api/rush/start", {"game": "Standardschach", "mode": "rush3"})
    ria = register(base, "RushRia")
    ria.refused(400, "/api/rush/start", {"game": "Standardschach", "mode": "nie"}, containing="Art")
    ria.refused(404, "/api/rush/start", {"game": "Gibtsnicht", "mode": "rush3"}, containing="keine Rätsel")
    run = ria.ok("/api/rush/start", {"game": "Standardschach", "mode": "rush3"})
    check(run["status"] == "open" and 175 <= run["left"] <= 180 and run["score"] == 0 and run["strikes"] == 0, f"a fresh run: {run.get('left')}")
    check("legal" in run["puzzle"]["state"] and "solution" not in run["puzzle"] and "solution" not in run, "the run hides the solution")
    first_rating_ok = run["puzzle"]["level"] in ("easy", "medium")
    check(first_rating_ok, "the first puzzle is an easy one")
    rid = run["id"]
    ria.refused(400, f"/api/rush/{rid}/move", {"move": [0, 63, -1, 0]}, containing="nicht erlaubt")
    ria.refused(400, f"/api/rush/{rid}/move", {"move": "e2e4"}, containing="Ungültig")
    solved = ria.ok(f"/api/rush/{rid}/move", {"move": [59, 31, -1, 0]})
    check(solved["correct"] and solved["solved"] and solved["score"] == 1 and solved["status"] == "open", f"a solved puzzle scores: {solved.get('score')}")
    check(solved["puzzle"]["id"] != run["puzzle"]["id"], "the next puzzle follows at once")
    wrong = ria.ok(f"/api/rush/{rid}/move", {"move": [48, 40, -1, 0]})
    check(not wrong["correct"] and wrong["strikes"] == 1 and wrong["score"] == 1 and wrong["status"] == "open", f"a mistake: {wrong.get('strikes')}")
    skipped = ria.ok(f"/api/rush/{rid}/skip", {})
    check(skipped["strikes"] == 2 and skipped["status"] == "open", "skipping counts as a mistake")
    third = ria.ok(f"/api/rush/{rid}/move", {"move": [48, 40, -1, 0]})
    check(third["status"] == "done" and third["reason"] == "strikes" and third["score"] == 1 and "puzzle" not in third, f"three mistakes end the run: {third.get('reason')}")
    late = ria.ok(f"/api/rush/{rid}/move", {"move": [59, 31, -1, 0]})
    check(late["late"] and late["score"] == 1, "moves after the end change nothing")
    stats = ria.ok("/api/rush")["stats"]
    check(stats == [{"game": "Standardschach", "modes": {"rush3": {"best": 1, "today": 1, "runs": 1}}}], f"stats: {stats}")
    # Zeit: der Server beendet den Lauf
    timed = ria.ok("/api/rush/start", {"game": "Standardschach", "mode": "rush5"})
    check(290 <= timed["left"] <= 300, "five minutes")
    sql(runtime, "UPDATE puzzle_rush SET ends = ? WHERE id = ?", (int(time.time()) - 30, timed["id"]))
    over = ria.ok(f"/api/rush/{timed['id']}/move", {"move": [59, 31, -1, 0]})
    check(over["status"] == "done" and over["reason"] == "time" and over["score"] == 0 and over.get("late"), f"time is up: {over.get('reason')}")
    # Ueberleben: keine Zeitgrenze; ein neuer Lauf beendet den alten; alle Raetsel geloest = Ende
    survive = ria.ok("/api/rush/start", {"game": "Standardschach", "mode": "survival"})
    check(survive["left"] is None and survive["limit"] == 0, "survival has no time limit")
    check(ria.ok("/api/rush")["current"]["id"] == survive["id"], "an open run comes back after reloading")
    again = ria.ok("/api/rush/start", {"game": "Standardschach", "mode": "survival"})
    check(ria.ok(f"/api/rush/{survive['id']}")["status"] == "done" and again["id"] != survive["id"], "a new run ends the old one")
    current, seen_levels = again, []
    for _ in range(7):
        seen_levels.append(current["puzzle"]["level"])
        current = ria.ok(f"/api/rush/{again['id']}/move", {"move": [59, 31, -1, 0]})
        if current["status"] != "open":
            break
    check(current["status"] == "done" and current["reason"] == "empty" and current["score"] == 7, f"all puzzles solved: {current.get('reason')} {current.get('score')}")
    check(seen_levels[0] in ("easy", "medium") and seen_levels[-1] in ("easy", "medium", "hard"), "the puzzles get harder")
    # Bestenlisten und Profil
    top = guest.ok("/api/rush/top?mode=survival&period=all&game=Standardschach")["rows"]
    check(top and top[0]["name"] == "RushRia" and top[0]["best"] == 7, f"leaderboard: {top}")
    check(guest.ok("/api/rush/top?mode=survival&period=day")["rows"][0]["best"] == 7, "today's leaderboard")
    check(guest.ok("/api/rush/top?mode=rush5")["rows"] == [], "a mode nobody finished with points is empty")
    guest.refused(400, "/api/rush/top?mode=nie", containing="Art")
    profile = guest.ok(f"/api/profile/{ria.id}")
    check(profile["rush"][0]["game"] == "Standardschach" and profile["rush"][0]["modes"]["survival"]["best"] == 7, "the profile lists the bests per game")
    other = register(base, "RushOtto")
    other.refused(404, f"/api/rush/{rid}", containing="nicht")
    sql(runtime, "DELETE FROM puzzles")
    sql(runtime, "DELETE FROM puzzle_rush")


class Keyed(Client):
    """Ein Client mit Hilfsprogramm-Schluessel (statt Anmeldung)."""
    def __init__(self, base: str, key: str):
        super().__init__(base)
        self.key = key


def test_contrib(base: str, runtime: Path) -> None:
    """Mithelfen: Kopplung, Pruefaufgabe, eingeschickte Raetsel werden nachgespielt."""
    import urllib.request

    def call(path, body=None, key=None):
        headers = {"Content-Type": "application/json"}
        if key:
            headers["X-Contrib-Key"] = key
        request = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")

    text = json.dumps(variants.standard_chess(), ensure_ascii=False)
    prefix = [[12, 28, -1, 1], [52, 36, -1, 1], [5, 26, -1, 0], [57, 42, -1, 0]]
    mate2 = {"start": prefix, "solution": [[3, 39, -1, 0], [62, 45, -1, 0], [39, 53, -1, 0]]}
    mate1 = {"start": prefix + [[3, 39, -1, 0], [62, 45, -1, 0]], "solution": [[39, 53, -1, 0]]}
    sql(runtime, "DELETE FROM puzzles")
    for number in range(1, 4):
        sql(runtime, "INSERT INTO puzzles (uid, game, definition, start, solution, mate_in, rating) VALUES (?, 'Standardschach', ?, ?, ?, 1, 700)",
            (f"c-{number}", text, json.dumps(mate1["start"]), json.dumps(mate1["solution"])))
    # Kopplung
    status, pair = call("/api/contrib/pair", {"name": "Test-PC"})
    check(status == 200 and len(pair["code"]) == 9 and pair["code"][4] == "-", f"pairing code: {pair.get('code')}")
    check(call("/api/contrib/pair/poll", {"secret": pair["secret"]})[1]["status"] == "waiting", "waiting for approval")
    guest = Client(base)
    guest.ok("/api/guest", {"name": "HelferGast"})
    guest.refused(403, "/api/contrib/pair/approve", {"code": pair["code"]}, containing="Konto")
    helper = register(base, "HelferHeidi")
    helper.refused(404, "/api/contrib/pair/approve", {"code": "AAAA-AAAA"}, containing="Code")
    helper.ok("/api/contrib/pair/approve", {"code": pair["code"].lower()})
    helper.refused(409, "/api/contrib/pair/approve", {"code": pair["code"]}, containing="benutzt")
    status, got = call("/api/contrib/pair/poll", {"secret": pair["secret"]})
    key = got.get("key", "")
    check(got["status"] == "ok" and len(key) > 20 and got["user"] == "HelferHeidi", "the program receives its key")
    check(call("/api/contrib/pair/poll", {"secret": pair["secret"]})[1]["status"] == "expired", "the key is handed out only once")
    check(call("/api/contrib/games")[0] == 401 and call("/api/contrib/games", key="falsch")[0] == 401, "no key, no access")
    status, games = call("/api/contrib/games", key=key)
    names = [g["name"] for g in games["games"]]
    check(status == 200 and names[0] == "Standardschach" and not games["verified"] and games["games"][0]["definition"]["width"] == 8, f"game list: {names}")
    # ohne bestandene Pruefaufgabe wird nichts angenommen
    status, body = call("/api/contrib/puzzles", {"game": "Standardschach", "puzzles": [mate1]}, key)
    check(status == 403 and "Prüfaufgabe" in body["error"], f"unverified machines are refused: {status}")
    status, task = call("/api/contrib/challenge", key=key)
    check(status == 200 and len(task["tasks"]) == 3 and "solution" not in json.dumps(task), "the challenge hides the answers")
    status, bad = call("/api/contrib/challenge", {"id": task["id"], "moves": [[0, 1, -1, 0]] * 3}, key)
    check(bad["verified"] is False, "a wrong answer fails")
    task = call("/api/contrib/challenge", key=key)[1]
    check(call("/api/contrib/challenge", {"id": task["id"], "moves": [[39, 53, -1, 0]] * 3}, key)[1]["verified"] is True, "a right answer verifies")
    check(call("/api/contrib/challenge", {"id": task["id"], "moves": [[39, 53, -1, 0]] * 3}, key)[0] == 404, "a challenge works only once")
    # Raetsel einreichen
    broken = {"start": prefix + [[0, 63, -1, 0]], "solution": [[39, 53, -1, 0]]}
    early = {"start": prefix[:2], "solution": [[3, 39, -1, 0]]}
    no_mate = {"start": prefix + [[3, 39, -1, 0], [62, 45, -1, 0]], "solution": [[39, 38, -1, 0]]}
    status, body = call("/api/contrib/puzzles", {"game": "Standardschach", "puzzles": [mate1, mate2, mate1, broken, early, no_mate, "x"]}, key)
    check(status == 200 and body["accepted"] == 2 and body["rejected"] == 5, f"checked by replaying: {body}")
    reasons = " ".join(body["reasons"])
    check("illegal" in reasons and "früh" in reasons and "im Matt" in reasons and "Gibt es schon" in reasons, f"reasons: {reasons}")
    rows = sql(runtime, "SELECT mate_in, checked, contributor FROM puzzles WHERE contributor IS NOT NULL ORDER BY mate_in")
    check(len(rows) == 2 and rows[0][:2] == (1, 1) and rows[1][:2] == (2, 0) and rows[0][2] == helper.id,
          f"stored with origin and check level: {rows}")
    check(call("/api/contrib/puzzles", {"game": "Gibtsnicht", "puzzles": [mate1]}, key)[0] == 404, "unknown game")
    check(call("/api/contrib/puzzles", {"game": "Standardschach", "puzzles": [mate1] * 11}, key)[0] == 400, "batches are limited")
    mine = helper.ok("/api/contrib/mine")
    check(mine["total"] == 2 and mine["keys"][0]["verified"] and mine["leaders"][0]["name"] == "HelferHeidi", f"thanks data: {mine['total']}")
    # Widerruf
    helper.ok(f"/api/contrib/keys/{mine['keys'][0]['id']}/revoke", {})
    check(call("/api/contrib/games", key=key)[0] == 401, "a revoked key stops working")
    sql(runtime, "DELETE FROM puzzles")
    sql(runtime, "DELETE FROM contrib_items")


def start_game(client: Client, color: str = "w"):
    return client.json("/api/engine-game", {"color": color})


def free_all_slots(runtime: Path) -> None:
    sql(runtime, "UPDATE engine_games SET status = 'aborted' WHERE status = 'active'")


def test_engine_games(base: str, runtime: Path) -> None:
    guest = Client(base)
    guest.refused(401, "/api/engine-game", {"color": "w"})
    guest.refused(401, "/api/engine-game")
    users = [register(base, f"Spieler{i}") for i in range(10)]
    first, second, third, fourth = users[:4]

    games = [start_game(u)[1] for u in (first, second, third)]
    check(all(g.get("status") == "active" for g in games), f"three games start: {games}")
    check(guest.ok("/api/status")["engine_games"]["running"] == 3, "3 running shown to everyone")
    fourth.refused(409, "/api/engine-game", {"color": "w"}, containing="3 von 3")
    replaced = start_game(first, "b")[1]
    check(replaced.get("color") == "b" and guest.ok("/api/status")["engine_games"]["running"] == 3,
          "a new game replaces the own one without taking another slot")
    first.refused(409, f"/api/engine-game/{games[0]['id']}/move", {"move": "e2e4", "ply": 0})

    # Zuege
    game = games[1]
    url = f"/api/engine-game/{game['id']}"
    third.refused(404, url + "/move", {"move": "e2e4", "ply": 0})
    third.refused(404, url + "/resign", {})
    second.refused(409, url + "/think", {"ply": 0, "seconds": 0.1}, containing="Du bist am Zug")
    second.refused(400, url + "/move", {"move": "e2e5", "ply": 0})
    second.refused(409, url + "/undo", {})
    moved = second.ok(url + "/move", {"move": "e2e4", "ply": 0})
    check(moved["turn"] == "b" and moved["ply"] == 1, "own move applied")
    second.refused(409, url + "/move", {"move": "d2d4", "ply": 1}, containing="Engine ist am Zug")
    # parallele Rechenanfragen eines Kontos: nur eine wird ausgefuehrt
    results = parallel([lambda: second.json(url + "/think", {"ply": 1, "seconds": 0.5}) for _ in range(5)])
    check(sum(s == 200 for s, _ in results) == 1 and all(s in (200, 409, 429) for s, _ in results),
          f"one search per account: {[s for s, _ in results]}")
    reply = next(d for s, d in results if s == 200)
    check(reply["ply"] == 2 and reply["turn"] == "w" and reply["moves"][0] == "e2e4", f"engine replied: {reply}")
    seen = second.ok(url + "/at/1")
    check(seen["total"] == 2 and seen["last"] == "e2e4" and seen["turn"] == "b" and "4P3" in seen["fen"],
          f"chess: look back one move: {seen}")
    third.refused(404, url + "/at/0")
    undone = second.ok(url + "/undo", {})
    check(undone["ply"] == 0 and undone["fen"] == START_FEN, "undo goes back to the own turn")

    # eine Partie aufgeben -> Platz frei, im Protokoll als Niederlage
    second.ok(url + "/move", {"move": "d2d4", "ply": 0})
    began = time.monotonic()
    second.ok(url + "/think", {"ply": 1, "seconds": 30})
    check(time.monotonic() - began < 5, "a request cannot ask for a longer thinking time")
    over = second.ok(url + "/resign", {})
    check(over["status"] == "finished" and over["winner"] == "b" and over["legal"] == [], "resigned")
    check(guest.ok("/api/status")["engine_games"]["running"] == 2, "slot is free again")
    second.refused(409, url + "/move", {"move": "e2e4", "ply": 2})
    check(start_game(fourth)[0] == 200, "the waiting player gets the slot")
    logged = guest.ok("/api/admin/games", headers=auth())["games"]
    check(any(g["nickname"] == "" and g["user_id"] is None and g["result"] == "loss" and g["reason"] == "resign"
              and g["moves"].startswith("d2d4;") for g in logged), f"resignation logged: {logged[:2]}")

    # Mattzug der Engine beendet die Partie von selbst: Stellung kurz vor dem Narrenmatt
    free_all_slots(runtime)
    mate = start_game(first)[1]
    fen = "rnbqkbnr/pppp1ppp/8/4p3/6P1/5P2/PPPPP2P/RNBQKBNR b KQkq - 0 2"
    sql(runtime, "UPDATE engine_games SET fens = ?, moves = ?, ply = 3 WHERE id = ?",
        (json.dumps([START_FEN, START_FEN, START_FEN, fen]), json.dumps(["f2f3", "e7e5", "g2g4"]), mate["id"]))
    final = first.ok(f"/api/engine-game/{mate['id']}/think", {"ply": 3, "seconds": 0.3})
    check(final["status"] == "finished" and final["winner"] == "b" and final["mate"]
          and final["moves"][-1] == "d8h4", f"engine mates and the game ends: {final}")

    # Untaetigkeit gibt den Platz frei
    free_all_slots(runtime)
    idle = [start_game(u)[1] for u in (first, second, third)]
    # wann sie verfaellt, steht dabei
    check(all(290 <= g["expires_in"] <= 300 for g in idle), f"time left: {[g['expires_in'] for g in idle]}")
    sql(runtime, "UPDATE engine_games SET updated = updated - 200 WHERE id = ?", (idle[1]["id"],))
    later = second.ok("/api/engine-game")["game"]["expires_in"]
    check(80 <= later <= 100, f"time left counts down: {later}")
    full = guest.ok("/api/status")["engine_games"]
    check(80 <= full.get("next_free_in", -1) <= 100, f"full: when the next slot frees up: {full}")
    sql(runtime, "UPDATE engine_games SET updated = updated - 1000 WHERE id = ?", (idle[0]["id"],))
    status = guest.ok("/api/status")["engine_games"]
    check(status["running"] == 2 and "next_free_in" not in status, f"an idle game frees its slot: {status}")
    first.refused(409, f"/api/engine-game/{idle[0]['id']}/move", {"move": "e2e4", "ply": 0},
                  containing="abgelaufen")
    check(first.ok("/api/engine-game")["game"] is None, "nothing to resume after expiry")
    check(second.ok("/api/engine-game")["game"]["id"] == idle[1]["id"], "running game can be resumed")

    # zehn gleichzeitig: genau drei bekommen einen Platz
    free_all_slots(runtime)
    results = parallel([lambda u=u: start_game(u) for u in users])
    check(sorted(s for s, _ in results) == [200] * 3 + [409] * 7,
          f"never more than 3 engine games: {sorted(s for s, _ in results)}")
    check(guest.ok("/api/status")["engine_games"]["running"] == 3, "exactly 3 running")
    free_all_slots(runtime)


# ---------------------------------------------------------------- Aufbaupruefung, neue Regeln, Zurueckblaettern

def test_new_rules_and_review(base: str, env: dict, runtime: Path) -> None:
    guest = Client(base)
    free_all_slots(runtime)
    sql(runtime, "DELETE FROM variants WHERE builtin = 0")
    owner, rival = register(base, "Pruefer"), register(base, "Zuschauer")

    # ---- Aufbau pruefen, ohne zu speichern
    good = guest.ok("/api/variants/check", tiny_variant())
    check(good["ok"] and good["problems"] == [], f"a normal setup is valid: {good}")
    aimed = tiny_variant(name="Schuss")
    aimed["pieces"][1]["jumps"] = [[2, 3, 1, 1]]              # von a2 direkt auf den Koenig auf c5
    aimed["pieces"][1]["start"] = [[0, 1]]                    # (die gespiegelte Figur steht nicht im Weg)
    report = guest.ok("/api/variants/check", aimed)
    check(not report["ok"] and "Drache auf a2" in report["problems"][0],
          f"a king that can be taken right away is refused, naming the piece: {report}")
    owner.refused(400, "/api/variants", aimed, containing="könnte ihn sofort schlagen")
    two = tiny_variant(name="Zwei Könige")
    two["pieces"][1].update(royal=True)
    report = guest.ok("/api/variants/check", two)
    check(not report["ok"] and "genau einen König" in report["problems"][0], f"two kings: {report}")
    owner.refused(400, "/api/variants", two, containing="genau einen König")
    two_squares = tiny_variant(name="Zwei Felder")
    two_squares["pieces"][0]["start"] = [[2, 0], [4, 0]]
    owner.refused(400, "/api/variants", two_squares, containing="genau einen König")

    # ---- Abwehrfelder und "beliebig"
    new = tiny_variant(name="Abwehr und Wahl")
    new["pieces"][1]["wards"] = [[0, 1], [1, 1]]
    new["pieces"].append({"name": "Chamäleon", "image": 7, "slides": [[1, 1]] * 8, "jumps": [], "start": [[4, 0]],
                          "transform_move": {"to": "any", "forced": False}})
    variant_id = owner.ok("/api/variants", new)["id"]
    state = guest.ok(f"/api/variants/{variant_id}/state", {"moves": []})
    check(bool(state["wards"]), f"defence squares are sent to the board: {state.get('wards')}")
    choices = {m[2] for m in state["legal"] if state["cells"][m[0]][0] == 2}
    check(choices == {-1, 1}, f"the chameleon may stay or become the dragon: {choices}")
    saved = guest.ok(f"/api/variants/{variant_id}")
    check(saved["definition"]["pieces"][2]["transform_move"] == {"to": "any", "forced": False}
          and saved["training"]["trained"] is False, f"saved and shown as untrained: {saved.get('training')}")
    lonely = tiny_variant(name="Nichts zur Wahl")
    lonely["pieces"][1]["transform_move"] = {"to": "any", "forced": False}
    owner.refused(400, "/api/variants", lonely, containing="Figur zur Wahl")
    listed = {v["name"]: v for v in guest.ok("/api/variants")["variants"]}
    check(listed["Abwehr und Wahl"]["training"] == {"trained": False, "rounds": 0, "insights": False}
          and "definition" not in listed["Abwehr und Wahl"], "the list says which games are trained")
    guest.refused(404, f"/api/variants/{variant_id}/insights", containing="noch keine Einblicke")

    # ---- grosse Bretter: Zuege auf Felder ab 256
    straight = [[-1, -1] if d % 2 == 0 else [0, 0] for d in range(8)]
    huge = {"name": "Riesenbrett", "width": 20, "height": 20, "castle_step": 2, "pieces": [
        {"name": "König", "image": 0, "slides": [[1, 1]] * 8, "jumps": [], "start": [[10, 0]], "royal": True},
        {"name": "Turm", "image": 2, "slides": straight, "jumps": [], "start": [[19, 3]]}]}
    big = owner.ok("/api/variants", huge)["id"]
    state = guest.ok(f"/api/variants/{big}/state", {"moves": []})
    first = next(m[:4] for m in state["legal"] if m[0] == 3 * 20 + 19 and m[1] == 3 * 20 + 0)
    after_first = guest.ok(f"/api/variants/{big}/state", {"moves": [first]})
    reply = next(m[:4] for m in after_first["legal"] if m[0] >= 256)
    after = guest.ok(f"/api/variants/{big}/state", {"moves": [first, reply]})
    check(after["turn"] == "w", f"moves from squares beyond 255 work: {reply}")

    # ---- Zurueckblaettern: Computer und Mitspieler
    if not (runtime / "bin" / "vplay").exists():
        deploy(env, "variants")
    game = owner.ok("/api/variant-engine", {"variant_id": variant_id, "color": "w", "level": "anfaenger"})
    url = f"/api/variant-engine/{game['id']}"
    moved = owner.ok(url + "/move", {"move": quiet_move(game["state"]), "ply": 0})
    owner.ok(url + "/think", {"ply": moved["ply"], "seconds": 0.1})
    start = owner.ok(url + "/at/0")
    check(start["ply"] == 0 and start["total"] == 2 and start["state"]["cells"] == game["state"]["cells"]
          and start["state"]["legal"] == [] and start["last"] is None, f"look back to the start: {start['ply']}")
    one = owner.ok(url + "/at/1")
    check(one["last"] == moved["last"] and one["state"]["cells"] == moved["state"]["cells"], "look back one move")
    now = owner.ok("/api/variant-engine")["game"]
    check(now["ply"] == 2 and now["status"] == "active", "looking back changes nothing")
    owner.refused(404, url + "/at/3", containing="So viele Züge")
    rival.refused(404, url + "/at/0")
    guest.refused(401, url + "/at/0")
    free_all_slots(runtime)
    standard_id = next(v for v in guest.ok("/api/variants")["variants"] if v["builtin"])["id"]
    for game_id in (variant_id, standard_id):
        invite = owner.ok("/api/invites", {"to": rival.id, "variant_id": game_id, "color": "w"})["id"]
        match = rival.ok(f"/api/invites/{invite}/accept", {})["match_id"]
        fresh = owner.ok(f"/api/matches/{match}")
        owner.ok(f"/api/matches/{match}/move", {"move": quiet_move(fresh["state"]), "ply": 0})
        past = rival.ok(f"/api/matches/{match}/at/0")
        # Figur und Farbe: "schon gezogen" kennt die Schach-Ansicht nur aus der FEN
        pieces_on = lambda state: [cell and cell[:2] for cell in state["cells"]]
        check(pieces_on(past["state"]) == pieces_on(fresh["state"]) and past["total"] == 1
              and past["state"]["legal"] == [], f"both players can look back in a match (game {game_id})")
        shown = owner.ok(f"/api/matches/{match}/at/1")
        check(pieces_on(shown["state"]) != pieces_on(fresh["state"]) and shown["state"]["turn"] == "b",
              "after one move")
        rival.refused(404, f"/api/matches/{match}/at/2", containing="So viele Züge")
        guest.refused(401, f"/api/matches/{match}/at/0")
        owner.ok(f"/api/matches/{match}/abort", {})


def test_remote_workers(base: str, runtime: Path, env: dict) -> None:
    """Fremde Rechner rechnen mit: Anmeldung, Freigabe, Arbeit, Sperren, Schutz der Netze."""
    import threading
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "worker"))
    import tomateto_worker as tw
    if not (runtime / "bin" / "vplay").exists():
        deploy(env, "variants")
    anyone = Client(base)
    reply = anyone.ok("/api/worker/register", {"name": "Test-Laptop", "threads": 4})
    token = reply["token"]
    check(reply["approved"] is False and len(token) > 30 and len(reply["code"]) == 12, f"registered: {reply.keys()}")
    stranger = {"X-Worker-Token": "falsch"}
    check(anyone.request("/api/worker/poll", {"slots": 1, "kinds": ["vplay"]}, stranger)[0] == 401, "an unknown token is refused")
    check(anyone.request("/worker/net?path=x", None, stranger)[0] == 403, "an unknown token gets no net")
    mine = {"X-Worker-Token": token}
    for path in ("../../etc/passwd", "../server.py", "", "/etc/passwd"):
        check(anyone.request("/worker/net?path=" + path, None, mine)[0] in (403, 404), f"no path trick: {path!r}")
    waiting = anyone.ok("/api/worker/poll", {"slots": 1, "code": reply["code"], "kinds": ["vplay"]}, mine)
    check(waiting["approved"] is False and waiting["jobs"] == [], "unapproved workers get no work")
    listing = anyone.ok("/api/admin/workers", None, ADMIN)
    check(len(listing["workers"]) == 1 and listing["workers"][0]["approved"] is False, "the admin sees it waiting")
    check(anyone.request("/api/admin/workers")[0] == 401, "the admin list needs the admin")
    for _ in range(12):
        anyone.request("/api/worker/register", {"name": "x", "threads": 1})
    check(anyone.request("/api/worker/register", {"name": "x", "threads": 1})[0] == 429, "registering is rate limited")

    worker_id = listing["workers"][0]["id"]
    anyone.ok(f"/api/admin/workers/{worker_id}/approve", {}, ADMIN)
    server = tw.Server(base, token)
    worker = tw.Worker(server, runtime / "bin" / "vplay", 2, 1)
    worker.nets = runtime / "worker_nets"
    check(worker.code == reply["code"], "worker and server run the same code version")
    threading.Thread(target=worker.loop, daemon=True).start()
    deadline = time.time() + 40
    while time.time() < deadline and not any(w["online"] for w in anyone.ok("/api/admin/workers", None, ADMIN)["workers"]):
        time.sleep(0.5)
    check(any(w["online"] and w["code_ok"] for w in anyone.ok("/api/admin/workers", None, ADMIN)["workers"]), "the worker is online")

    row = lambda: next(w for w in anyone.ok("/api/admin/workers", None, ADMIN)["workers"] if w["id"] == worker_id)
    player = register(base, "WorkerSpieler")
    free_all_slots(runtime)
    standard_id = player.ok("/api/variants", tiny_variant(name="Arbeitertest"))["id"]
    check(anyone.ok("/api/admin/settings", None, ADMIN)["compute_mode"] == "local", "by default only this machine calculates")
    anyone.ok("/api/admin/settings", {"compute_mode": "remote_first"}, ADMIN)
    jobs_before = row()["jobs"]
    game = player.ok("/api/variant-engine", {"variant_id": standard_id, "color": "w", "level": "l2"})
    url = f"/api/variant-engine/{game['id']}"
    moved = player.ok(url + "/move", {"move": quiet_move(game["state"]), "ply": 0})
    answered = player.ok(url + "/think", {"ply": moved["ply"], "seconds": 0.2})
    check(answered["ply"] == 2, f"the computer answered: {answered['ply']}")
    time.sleep(1)
    after = row()
    check(after["jobs"] > jobs_before and after["failed"] == 0, f"the move was calculated by the worker: {after}")

    anyone.ok(f"/api/admin/workers/{worker_id}/revoke", {}, ADMIN)
    time.sleep(1)
    move_two = player.ok(url + "/move", {"move": quiet_move(answered["state"]), "ply": 2})
    again = player.ok(url + "/think", {"ply": move_two["ply"], "seconds": 0.2})
    check(again["ply"] == 4, "without the worker the server calculates itself")
    check(row()["jobs"] == after["jobs"], "a blocked worker gets no work")
    # remote_only: faellt die Rechenleistung weg, pausiert die Partie - der Pi rechnet nicht
    anyone.refused(400, "/api/admin/settings", {"compute_mode": "quatsch"}, ADMIN)
    check(anyone.ok("/api/admin/settings", None, ADMIN)["idle_training"] is False, "training never starts by itself")
    check(anyone.ok("/api/admin/settings", {"compute_mode": "remote_only"}, ADMIN)["compute_mode"] == "remote_only", "mode switched")
    anyone.ok(f"/api/admin/workers/{worker_id}/approve", {}, ADMIN)
    deadline = time.time() + 30
    while time.time() < deadline and anyone.ok("/api/status")["compute_paused"]:
        time.sleep(0.5)
    check(anyone.ok("/api/status")["compute_paused"] is False, "with a worker nothing is paused")
    jobs_mid = row()["jobs"]
    third = player.ok(url + "/move", {"move": quiet_move(again["state"]), "ply": 4})
    done_three = player.ok(url + "/think", {"ply": third["ply"], "seconds": 0.2})
    time.sleep(1)
    check(done_three["ply"] == 6 and row()["jobs"] > jobs_mid, "in remote_only the worker calculates")
    anyone.ok(f"/api/admin/workers/{worker_id}/revoke", {}, ADMIN)
    check(anyone.ok("/api/status")["compute_paused"] is True, "everybody is told that computing power is gone")
    four = player.ok(url + "/move", {"move": quiet_move(done_three["state"]), "ply": 6})
    status, data = player.json(url + "/think", {"ply": four["ply"], "seconds": 0.2})
    check(status == 503 and data.get("code") == "no_compute" and "pausiert" in data["error"], f"the game pauses: {status} {data}")
    still = player.ok("/api/variant-engine")["game"]
    check(still["status"] == "active" and still["ply"] == 7, f"the paused game stays alive: {still['status']} {still['ply']}")
    check(anyone.ok("/api/admin/settings", {"compute_mode": "local"}, ADMIN)["compute_mode"] == "local", "mode back to local")
    resumed = player.ok(url + "/think", {"ply": four["ply"], "seconds": 0.2})
    check(resumed["ply"] == 8, "in local mode the server calculates again")
    anyone.ok(f"/api/admin/workers/{worker_id}/delete", {}, ADMIN)
    sql(runtime, "DELETE FROM variants WHERE name = 'Arbeitertest'")   # das Spielelimit ist global
    check(anyone.request("/api/worker/poll", {"slots": 1, "kinds": ["vplay"]}, mine)[0] == 401, "a deleted worker is out")
    free_all_slots(runtime)


# ---------------------------------------------------------------- eigene Spiele gegen den Computer

def nnue_source() -> list | None:
    """deploy_engine-Argumente fuer die Netze einer NNUE-Version, die auf diesem
    Rechner schon installiert ist (fuer Duell und Analyse im Schach)."""
    engines = Path(os.environ.get("TOMATETO_REPO") or WEBSITE.parent) / "website" / "runtime" / "engines"
    for folder in sorted(engines.glob("*"), reverse=True):
        try:
            meta = json.loads((folder / "engine.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if meta.get("type") != "nnue" or "--net-buckets" not in meta.get("command", []):
            continue
        command = meta["command"]
        buckets = [entry.split(":", 1) for entry in command[command.index("--net-buckets") + 1].split(",")]
        result = ["--arch", meta["arch"], "--net-buckets",
                  ",".join(f"{pieces}:{folder / net}" for pieces, net in buckets)]
        if "--tablebase-dir" in command:
            result += ["--tablebases", command[command.index("--tablebase-dir") + 1]]
        return result
    return None


def duel_step(client: Client, duel: dict, delay: int = 1) -> dict:
    """Wartet die Pause ab und holt den naechsten Zug."""
    before = duel["ply"]
    for _ in range(60):
        time.sleep(max(0.05, duel["wait"]) + 0.05)
        duel = client.ok(f"/api/duels/{duel['id']}/step", {"ply": duel["ply"], "delay": delay})
        if duel["ply"] != before or duel["status"] != "active":
            return duel
    check(False, f"the duel does not move: {duel.get('ply')} {duel.get('busy')}")
    return duel


def check_lines(client: Client, url: str, what: str, legal_first: list | None = None) -> dict:
    """Analyse einer Stellung: bis zu 3 verschiedene Zuege mit Folgezuegen."""
    result = client.ok(url, {})
    lines = result.get("lines", [])
    check(len(lines) == min(3, len(legal_first) if legal_first is not None else 3),
          f"{what}: three best moves: {len(lines)} {result.get('over')}")
    firsts = [json.dumps(line["steps"][0]["move"]) for line in lines]
    check(len(set(firsts)) == len(firsts), f"{what}: different first moves: {firsts}")
    if legal_first is not None:
        check(all(line["steps"][0]["move"] in legal_first for line in lines), f"{what}: legal first moves")
    check(all(1 <= len(line["steps"]) <= 3 for line in lines), f"{what}: up to two following moves")
    check(any(len(line["steps"]) == 3 for line in lines), f"{what}: a full variation")
    check(all(set(line["score"]) <= {"cp", "mate"} and len(line["score"]) == 1 for line in lines),
          f"{what}: scores {[line['score'] for line in lines]}")
    turns = [[step["state"]["turn"] for step in line["steps"]] for line in lines]
    check(all(a != b for line in turns for a, b in zip(line, line[1:])), f"{what}: the variation alternates")
    return result


def test_duels_and_analysis(base: str, env: dict, runtime: Path) -> None:
    guest = Client(base)
    guest.refused(401, "/api/duels")
    guest.refused(401, "/api/analysis")
    viewer, other, rival = (register(base, f"Zuschauer{i}") for i in range(3))
    viewer.refused(403, "/api/duels", containing="nicht freigeschaltet")
    viewer.refused(403, "/api/duels", {"kind": "chess"}, containing="nicht freigeschaltet")
    viewer.refused(403, "/api/analysis", containing="nicht freigeschaltet")
    check(viewer.ok("/api/status")["features"] == {"duels": False, "analysis": False}, "no rights at first")
    # nur der Betreiber vergibt die Rechte
    status, _, _ = viewer.request("/api/admin/users/features",
                                  {"id": viewer.id, "duels": True, "analysis": True},
                                  {"X-Requested-With": "tomateto"})
    check(status == 401, f"a player cannot grant rights: {status}")
    admin = Client(base, "admin")
    admin.refused(400, "/api/admin/users/features", {"id": viewer.id, "duels": "ja", "analysis": True}, ADMIN)
    for account in (viewer, other):
        admin.ok("/api/admin/users/features", {"id": account.id, "duels": True, "analysis": True}, ADMIN)
    listed = {u["id"]: u for u in admin.ok("/api/admin/users", headers=auth())["users"]}
    check(listed[viewer.id]["can_duel"] and listed[viewer.id]["can_analyse"]
          and not listed[rival.id]["can_duel"], "the admin page shows who has which right")
    check(viewer.ok("/api/status")["features"] == {"duels": True, "analysis": True}, "rights are visible at once")
    check("can_duel" not in viewer.ok("/api/players")["players"][0], "other players do not see rights")

    if not (runtime / "bin" / "vplay").exists():
        deploy(env, "variants")
    info = json.loads((runtime / "variant_nets" / "start" / "info.json").read_text(encoding="utf-8"))
    check(info.get("analyse") is True, f"the installed program is checked to analyse: {info}")
    nnue = nnue_source()
    if nnue:
        deploy(env, "nnue", "--id", "n1", *nnue)
        deploy(env, "analysis", "--version", "n1")
    else:
        print("  (keine NNUE-Netze auf diesem Rechner: Schach-Analyse wird nicht geprueft)")

    options = viewer.ok("/api/duels")
    check(options["delays"] == [1.0, 2.0] and {"v1"} <= {e["id"] for e in options["engines"]}
          and [s["id"] for s in options["sides"]] == ["anfaenger", "mittel", "stark", "regeln"], f"choices: {options}")

    # ---- Duell in einem eigenen Spiel: das Tempo bestimmt der Server
    game_id = viewer.ok("/api/variants", tiny_variant(name="Duelltest"))["id"]
    body = {"kind": "variant", "variant_id": game_id, "white": "stark", "black": "mittel", "delay": 2}
    viewer.refused(400, "/api/duels", {**body, "white": "genie"}, containing="Spielstufe")
    viewer.refused(400, "/api/duels", {**body, "delay": 0}, containing="Tempo")
    viewer.refused(400, "/api/duels", {**body, "delay": True}, containing="Tempo")
    viewer.refused(404, "/api/duels", {**body, "variant_id": 1}, containing="gibt es nicht")
    duel = viewer.ok("/api/duels", body)
    url = f"/api/duels/{duel['id']}"
    early = viewer.ok(url + "/step", {"ply": 0})
    check(early["ply"] == 0 and early["wait"] > 0.3 and early["status"] == "active", f"no move before time: {early['wait']}")
    duel = duel_step(viewer, early, 2)
    soon = viewer.ok(url + "/step", {"ply": 1, "delay": 2})
    check(duel["ply"] == 1 and soon["ply"] == 1 and soon["wait"] > 1.0, f"the pause holds: {soon['ply']} {soon['wait']}")
    viewer.refused(400, url + "/step", {"ply": 1, "delay": 0.2}, containing="Tempo")
    other.refused(404, url, containing="Duell")
    other.refused(404, url + "/step", {"ply": 1}, containing="Duell")
    time.sleep(2.1)
    answers = parallel([lambda: viewer.json(url + "/step", {"ply": 1, "delay": 1}) for _ in range(6)])
    check(all(status == 200 for status, _ in answers), f"parallel requests: {[s for s, _ in answers]}")
    duel = viewer.ok(url)
    check(duel["ply"] == 2, f"six requests at once make exactly one move: {duel['ply']}")
    stale = viewer.ok(url + "/step", {"ply": 1, "delay": 1})
    check(stale["ply"] == 2, "an outdated request moves nothing")
    while duel["status"] == "active" and duel["ply"] < 4:
        duel = duel_step(viewer, duel)
    check(duel["info"]["depth"] >= 1 and "cp" in duel["info"]["score"], f"engine information: {duel['info']}")
    past = viewer.ok(url + "/at/2")
    check(past["ply"] == 2 and past["total"] == duel["ply"] and past["state"]["legal"] == [], "look back")
    viewer.refused(404, url + "/at/99", containing="So viele Züge")
    variant_duel = viewer.ok(url + "/stop", {}) if duel["status"] == "active" else duel
    check(variant_duel["status"] in ("aborted", "finished"), f"stopped: {variant_duel['status']}")
    check(viewer.ok(url + "/step", {"ply": variant_duel["ply"]})["ply"] == variant_duel["ply"], "stays stopped")

    # ---- Schach: zufaellige Eroeffnung, dann rechnen die Engines
    second = "n1" if nnue else "v1"
    chess = viewer.ok("/api/duels", {"kind": "chess", "white": second, "black": "v1", "delay": 1})
    viewer.refused(400, "/api/duels", {"kind": "chess", "white": "nein", "black": "v1", "delay": 1},
                   containing="zwei Engines")
    check(chess["opening"] != "" and chess["definition"]["name"] == "Standardschach", f"opening: {chess['opening']}")
    for _ in range(6):
        chess = duel_step(viewer, chess)
        check(chess["info"].get("book") is True, f"book move: {chess['info']}")
    chess = duel_step(viewer, chess)          # Weiss (n1 mit Alternativen)
    check(not chess["info"].get("book") and chess["info"].get("depth", 0) >= 1, f"engine move: {chess['info']}")
    if nnue:
        check("score" in chess["info"], f"the NNUE side reports its score: {chess['info']}")
    chess = duel_step(viewer, chess)          # Schwarz (klassisch)
    check(chess["ply"] == 8, f"eight moves: {chess['ply']}")
    viewer.ok(f"/api/duels/{chess['id']}/stop", {})
    check(active_engine(viewer) == "v1", "duels do not switch the website's engine")

    # ---- Analyse der Duelle
    games = viewer.ok("/api/analysis")["games"]
    check({chess["id"], duel["id"]} <= {g["id"] for g in games if g["source"] == "duel"}, f"duels listed: {games}")
    base_url = f"/api/analysis/duel/{duel['id']}"
    shown = viewer.ok(base_url)
    check(shown["total"] == variant_duel["ply"] and len(shown["history"]) == shown["total"], f"info: {shown['total']}")
    state = guest.ok(f"/api/variants/{game_id}/state", {"moves": []})
    result = check_lines(viewer, base_url + "/at/0", "own game", [m[:4] for m in state["legal"]])
    check(result["played"]["ply"] == 1 and result["played"]["rank"] in (None, 1, 2, 3), f"played: {result['played']}")
    check(viewer.ok(base_url + "/at/0", {}) == result, "the same position gives the cached result")
    position = viewer.ok(base_url + "/at/1")
    check(position["state"]["legal"] == [] and position["last"] is not None, "position for the board")
    other.refused(404, base_url, containing="Duell")
    other.refused(404, base_url + "/at/0", {}, containing="Duell")
    viewer.refused(404, base_url + "/at/99", {}, containing="So viele Züge")
    chess_url = f"/api/analysis/duel/{chess['id']}"
    if nnue:
        found = check_lines(viewer, chess_url + "/at/6", "chess")
        check(all(step["text"] for line in found["lines"] for step in line["steps"]), "readable moves")
    else:
        viewer.refused(503, chess_url + "/at/6", {}, containing="noch nicht installiert")

    # ---- laufende Partien: weder sie selbst noch ihre Stellung
    live = new_match(viewer, rival, game_id)
    viewer.refused(409, f"/api/analysis/match/{live}", containing="Laufende Partien")
    viewer.refused(409, f"/api/analysis/match/{live}/at/0", {}, containing="Laufende Partien")
    played = []
    for player in (viewer, rival):
        view = player.ok(f"/api/matches/{live}")
        played.append(quiet_move(view["state"]))
        player.ok(f"/api/matches/{live}/move", {"move": played[-1], "ply": view["ply"]})
    again = new_match(viewer, other, game_id)
    for player, move in ((viewer, played[0]), (other, played[1])):
        player.ok(f"/api/matches/{again}/move", {"move": move, "ply": player.ok(f"/api/matches/{again}")["ply"]})
    other.ok(f"/api/matches/{again}/resign", {})
    viewer.refused(409, f"/api/analysis/match/{again}/at/2", {}, containing="laufenden Partien")
    check_lines(viewer, f"/api/analysis/match/{again}/at/0", "finished match, start")
    rival.refused(403, f"/api/analysis/match/{live}/at/2", {}, containing="nicht freigeschaltet")
    rival.ok(f"/api/matches/{live}/resign", {})
    viewer.ok(f"/api/analysis/match/{again}/at/2", {})
    other.refused(404, f"/api/analysis/match/{live}", containing="Partie gibt es nicht")

    # ---- Partien gegen den Computer: erst beendet
    free_all_slots(runtime)
    own = viewer.ok("/api/variant-engine", {"variant_id": game_id, "color": "w", "level": "anfaenger"})
    viewer.refused(409, f"/api/analysis/engine/{own['id']}", containing="Laufende Partien")
    moved = viewer.ok(f"/api/variant-engine/{own['id']}/move", {"move": quiet_move(own["state"]), "ply": 0})
    viewer.ok(f"/api/variant-engine/{own['id']}/think", {"ply": moved["ply"]})
    viewer.ok(f"/api/variant-engine/{own['id']}/resign", {})
    check(viewer.ok(f"/api/analysis/engine/{own['id']}")["total"] == 2, "finished game against the computer")
    viewer.ok(f"/api/analysis/engine/{own['id']}/at/1", {})
    free_all_slots(runtime)
    game = viewer.ok("/api/engine-game", {"color": "w"})
    viewer.ok(f"/api/engine-game/{game['id']}/move", {"move": "e2e4", "ply": 0})
    viewer.ok(f"/api/engine-game/{game['id']}/think", {"ply": 1})
    viewer.ok(f"/api/engine-game/{game['id']}/resign", {})
    chess_info = viewer.ok(f"/api/analysis/engine/{game['id']}")
    check(chess_info["history"][0] == "Bauer e2–e4" and chess_info["total"] == 2 and chess_info["chess"],
          f"chess game as readable moves: {chess_info['history']}")
    check(viewer.ok(f"/api/analysis/engine/{game['id']}/at/1")["last"] == [12, 28, -1, 1], "last move on the board")
    if nnue:
        found = check_lines(viewer, f"/api/analysis/engine/{game['id']}/at/2", "chess against the engine")

    # ---- Rechte wieder entziehen, Konto loeschen
    running = viewer.ok("/api/duels", {**body, "delay": 1})
    admin.ok("/api/admin/users/features", {"id": viewer.id, "duels": False, "analysis": False}, ADMIN)
    viewer.refused(403, f"/api/duels/{running['id']}", containing="nicht freigeschaltet")
    viewer.refused(403, f"/api/analysis/duel/{running['id']}", containing="nicht freigeschaltet")
    check(sql(runtime, "SELECT status FROM duels WHERE id = ?", (running["id"],))[0][0] == "aborted",
          "without the right the running duel ends")
    other.ok("/api/duels", {"kind": "chess", "white": "v1", "black": "v1", "delay": 1})
    other.ok("/api/account/delete", {"password": PASSWORD, "delete_games": False})
    check(sql(runtime, "SELECT COUNT(*) FROM duels WHERE user_id = ?", (other.id,))[0][0] == 0,
          "a deleted account takes its duels with it")


def test_variant_engine(base: str, env: dict, runtime: Path) -> None:
    guest = Client(base)
    guest.refused(401, "/api/variant-engine")
    guest.refused(401, "/api/variant-engine", {"variant_id": 1, "color": "w"})
    owner, other, first, second = [register(base, f"Variantenfan{i}") for i in range(4)]
    variant_id = owner.ok("/api/variants", tiny_variant(name="Gegnertest"))["id"]
    guest.refused(503, f"/api/variant-engine/info/{variant_id}", containing="noch nicht installiert")
    owner.refused(503, "/api/variant-engine", {"variant_id": variant_id, "color": "w"},
                  containing="noch nicht installiert")

    output = deploy(env, "variants")  # waehrend der Server laeuft
    start_line = next((line for line in output.splitlines() if "Netz veroeffentlicht: Startnetz" in line), "")
    check(start_line != "" and "Fokus-Netz" not in start_line, f"start net with policy published: {output[-300:]}")
    check((runtime / "variant_nets" / "start" / "policy.pol").is_file(), "the start policy is installed")
    start_info = json.loads((runtime / "variant_nets" / "start" / "info.json").read_text(encoding="utf-8"))
    check(start_info.get("hand") is True, f"the installed program is checked to play without a net: {start_info}")
    info = guest.ok(f"/api/variant-engine/info/{variant_id}")
    check(info["name"] == "Gegnertest" and info["engine"]["trained"] is False
          and info["engine"]["label"].startswith("Untrainiert – Bewertung nach den Spielregeln"),
          f"new game: instant opponent with the rule evaluation: {info}")
    check([level["id"] for level in info["levels"]] == [f"l{n}" for n in range(1, 9)]
          and info["levels"][0]["elo"] == 800 and info["levels"][-1]["elo"] == 2000
          and info["default_level"] == "mittel", f"levels offered: {info}")
    owner.refused(400, "/api/variant-engine", {"variant_id": variant_id, "color": "w", "level": "profi"},
                  containing="Spielstufe")
    owner.refused(400, "/api/variant-engine", {"variant_id": variant_id, "color": "w", "level": 3},
                  containing="Spielstufe")
    for level, label in (("anfaenger", "Anfänger"), ("mittel", "Mittel"), ("stark", "Stark"), ("l1", "Neuling"),
                         ("l3", "Einsteiger"), ("l5", "Fortgeschritten"), ("l6", "Stark"), ("l7", "Sehr stark"),
                         ("l8", "Meister")):
        trial = owner.ok("/api/variant-engine", {"variant_id": variant_id, "color": "b", "level": level})
        opened = owner.ok(f"/api/variant-engine/{trial['id']}/think", {"ply": 0, "seconds": 0.3})
        check(opened["ply"] == 1 and opened["level"] == level and opened["level_name"] == label,
              f"the computer opens on level {level}: {opened.get('history')} {opened.get('level')}")
    free_all_slots(runtime)
    builtin = next(v for v in guest.ok("/api/variants")["variants"] if v["builtin"])
    owner.refused(400, "/api/variant-engine", {"variant_id": builtin["id"], "color": "w"},
                  containing="Schach")
    owner.refused(404, "/api/variant-engine", {"variant_id": 999999, "color": "w"})
    owner.refused(400, "/api/variant-engine", {"variant_id": str(variant_id), "color": "w"})
    owner.refused(400, "/api/variant-engine", {"variant_id": variant_id, "color": "x"})

    game = owner.ok("/api/variant-engine", {"variant_id": variant_id, "color": "w"})
    url = f"/api/variant-engine/{game['id']}"
    check(game["status"] == "active" and game["ply"] == 0 and game["state"]["legal"], f"game starts: {game}")
    check(game["level"] == "mittel", f"without a choice the computer plays on level mittel: {game['level']}")
    check(290 <= game["expires_in"] <= 300, f"time left shown: {game['expires_in']}")
    check(guest.ok("/api/status")["engine_games"]["running"] == 1, "it takes one of the computer slots")
    legal = [m[:4] for m in game["state"]["legal"]]
    other.refused(404, url + "/move", {"move": legal[0], "ply": 0})
    other.refused(404, url + "/resign", {})
    owner.refused(409, url + "/think", {"ply": 0, "seconds": 0.1}, containing="Du bist am Zug")
    owner.refused(400, url + "/move", {"move": [0, 0, -1, 0], "ply": 0}, containing="nicht erlaubt")
    owner.refused(400, url + "/move", {"move": "e2e4", "ply": 0})
    owner.refused(409, url + "/move", {"move": legal[0], "ply": 5})
    owner.refused(409, url + "/undo", {})
    # die Schach-Seite darf eine solche Partie weder sehen noch anfassen
    owner.refused(404, f"/api/engine-game/{game['id']}/resign", {})
    check(owner.ok("/api/engine-game")["game"] is None, "the chess page does not show a variant game")
    check(owner.ok("/api/variant-engine")["game"]["id"] == game["id"], "it can be resumed")

    moved = owner.ok(url + "/move", {"move": legal[0], "ply": 0})
    check(moved["ply"] == 1 and moved["state"]["turn"] == "b" and len(moved["history"]) == 1, "own move applied")
    owner.refused(409, url + "/move", {"move": legal[0], "ply": 1}, containing="Computer ist am Zug")
    results = parallel([lambda: owner.json(url + "/think", {"ply": 1, "seconds": 0.5}) for _ in range(5)])
    check(sum(s == 200 for s, _ in results) == 1 and all(s in (200, 409, 429) for s, _ in results),
          f"one search per account: {[s for s, _ in results]}")
    reply = next(d for s, d in results if s == 200)
    check(reply["ply"] == 2 and reply["state"]["turn"] == "w" and reply["depth"] >= 1 and len(reply["history"]) == 2,
          f"computer replied: {reply.get('history')} depth {reply.get('depth')}")
    undone = owner.ok(url + "/undo", {})
    check(undone["ply"] == 0 and undone["history"] == [] and undone["state"]["turn"] == "w", "undo")

    # als Schwarz beginnt der Computer; die neue Partie ersetzt die eigene alte
    black = owner.ok("/api/variant-engine", {"variant_id": variant_id, "color": "b"})
    opened = owner.ok(f"/api/variant-engine/{black['id']}/think", {"ply": 0, "seconds": 0.1})
    check(opened["ply"] == 1 and opened["state"]["turn"] == "b" and not opened["can_undo"], "computer opens")
    owner.refused(409, url + "/move", {"move": legal[0], "ply": 0})

    # aufgeben: Platz frei und im Protokoll
    owner.ok(f"/api/variant-engine/{black['id']}/move", {"move": opened["state"]["legal"][0][:4], "ply": 1})
    over = owner.ok(f"/api/variant-engine/{black['id']}/resign", {})
    check(over["status"] == "finished" and over["winner"] == "w" and over["state"]["legal"] == [], "resigned")
    check(guest.ok("/api/status")["engine_games"]["running"] == 0, "slot free again")
    logged = guest.ok("/api/admin/games", headers=auth())["games"]
    check(any(g["nickname"] == "" and g["engine_id"] == "Custom Game: Gegnertest"
              and g["result"] == "loss" and g["moves"].count(";") == 1 for g in logged), f"logged: {logged[:2]}")

    # gemeinsame Grenze mit den Schachpartien, eine Partie je Konto
    check(start_game(first)[0] == 200 and start_game(second)[0] == 200, "two chess games")
    owner.ok("/api/variant-engine", {"variant_id": variant_id, "color": "w"})
    other.refused(409, "/api/variant-engine", {"variant_id": variant_id, "color": "w"}, containing="3 von 3")
    check(start_game(other)[0] == 409, "no fourth game of either kind")
    replaced = first.ok("/api/variant-engine", {"variant_id": variant_id, "color": "w"})
    check(replaced["status"] == "active" and first.ok("/api/engine-game")["game"] is None
          and guest.ok("/api/status")["engine_games"]["running"] == 3, "one slot per account, still 3")
    check(start_game(first)[0] == 200 and first.ok("/api/variant-engine")["game"] is None,
          "a chess game replaces the own variant game")
    results = parallel([lambda u=u: u.json("/api/variant-engine", {"variant_id": variant_id, "color": "w"})
                        for u in (first, second, owner, other)])
    check(sum(s == 200 for s, _ in results) == 3, f"at most 3 at once: {[s for s, _ in results]}")

    # Untaetigkeit gibt auch diese Plaetze frei
    sql(runtime, "UPDATE engine_games SET updated = updated - 1000 WHERE status = 'active'")
    check(guest.ok("/api/status")["engine_games"]["running"] == 0, "idle variant games expire")
    free_all_slots(runtime)


# ---------------------------------------------------------------- Bewertungen und Bestenliste

def fake_play(runtime: Path, user: Client, variant_id: int, ply: int, color: str = "w", status: str = "aborted",
              reason: str = "new_game") -> None:
    """Eine Partie gegen den Computer, wie sie nach `ply` Halbzuegen dastuende."""
    sql(runtime, "INSERT INTO engine_games (user_id, human_color, fens, ply, variant, status, reason, created, updated) "
                 "VALUES (?, ?, '[]', ?, ?, ?, ?, 0, 0)",
        (user.id, color, ply, json.dumps({"variant_id": variant_id}), status, reason))


def grow_old(runtime: Path, *users: Client) -> None:
    for user in users:
        sql(runtime, "UPDATE users SET created = created - 86400 WHERE id = ?", (user.id,))


def quiet_move(state: dict) -> list:
    return next((m[:4] for m in state["legal"] if state["cells"][m[1]] is None), state["legal"][0][:4])


# ---------------------------------------------------------------- erweiterte Regeln

def lab_game(**changes) -> dict:
    """6x6 mit allen erweiterten Regeln. Weiss: Koenig f1, Fresser a1 (schlaegt
    auch Eigene, wird beim Schlagen zum Riesen), Wandler a2 (darf beim Ziehen
    zum Riesen werden), Waechter d1 (sperrt seine Nachbarfelder)."""
    ring = [[x, y] for x in (-1, 0, 1) for y in (-1, 0, 1) if x or y]
    one = [[1, 1]] * 8
    straight = [[-1, -1] if d % 2 == 0 else [0, 0] for d in range(8)]

    def piece(name, image, start, slides, **extra):
        return {"name": name, "image": image, "slides": slides, "jumps": [], "start": start, **extra}

    game = {"name": "Laborspiel", "width": 6, "height": 6, "castle_step": 2, "pieces": [
        piece("König", 0, [[5, 0]], one, royal=True),
        piece("Fresser", 2, [[0, 0]], straight, capture_own=True, transform_capture={"to": 2, "forced": True}),
        piece("Riese", 1, [], [[-1, -1]] * 8),
        piece("Wandler", 6, [[0, 1]], [[1, 1], [0, 0], [1, 1], [0, 0], [0, 0], [0, 0], [1, 1], [0, 0]],
              transform_move={"to": 2, "forced": False}),
        piece("Wächter", 4, [[3, 0]], one, blocks=ring),
    ]}
    game.update(changes)
    return game


def closed_for(state: dict, mover: int) -> set:
    """Felder, die fuer die Figur auf `mover` gesperrt sind."""
    return {sq for owner, zone in state["zones"].items() if int(owner) != mover for sq in zone}


def test_extended_rules(base: str, runtime: Path) -> None:
    guest = Client(base)
    free_all_slots(runtime)
    sql(runtime, "DELETE FROM variants WHERE builtin = 0")
    owner, rival = register(base, "Regelbauer"), register(base, "Gegenspieler")

    def refused(containing: str, index: int, **piece_changes) -> None:
        game = lab_game()
        game["pieces"][index].update(piece_changes)
        owner.refused(400, "/api/variants", game, containing=containing)

    refused("zurückführen", 2, transform_capture={"to": 1, "forced": False})   # Fresser <-> Riese
    chain = lab_game()
    chain["pieces"][3]["transform_capture"] = {"to": 1, "forced": False}   # Wandler -> Fresser -> Riese
    check(variants.normalize(chain)["pieces"][3]["transform_capture"]["to"] == 1,
          "a chain of transformations without a way back is allowed")
    game = lab_game()
    game["pieces"][1]["transform_capture"] = {"to": 3, "forced": True}
    game["pieces"][3]["transform_move"] = {"to": 1, "forced": False}
    owner.refused(400, "/api/variants", game, containing="zurückführen")
    refused("zurückführen", 1, transform_capture={"to": 1, "forced": True})     # in sich selbst
    refused("König kann sich nicht verwandeln", 0, transform_move={"to": 2, "forced": False})
    refused("in einen König", 1, transform_capture={"to": 0, "forced": True})
    refused("Zielfigur", 1, transform_capture={"to": 9, "forced": True})
    refused("ungültig", 1, transform_capture=[2, True])
    refused("Sperrfeld", 4, blocks=[[0, 0]])
    refused("Sperrfeld", 4, blocks=[[1, 0], [1, 0]])
    refused("Sperrfeld", 4, blocks=[[99, 0]])
    refused("ja oder nein", 1, capture_own="vielleicht")

    # ohne erweiterte Regeln bleibt alles wie vorher: kein neuer Teil im
    # Regeltext (an ihm haengen die trainierten Netze)
    plain = variants.normalize(tiny_variant(name="Schlicht"))
    plain_with_empty = tiny_variant(name="Schlicht")
    plain_with_empty["pieces"][0].update(capture_own=False, blocks=[], transform_move=None)
    check(variants.normalize(plain_with_empty) == plain and "extend" not in variants.to_protocol(plain)
          and "extend" not in variants.to_protocol(variants.standard_chess()), "unused rules leave no trace")
    check(not variants.uses_extended_rules(plain) and variants.uses_extended_rules(variants.normalize(lab_game())),
          "extended games are recognised")

    variant_id = owner.ok("/api/variants", lab_game())["id"]
    saved = guest.ok(f"/api/variants/{variant_id}")["definition"]["pieces"]
    check(saved[1]["capture_own"] and saved[1]["transform_capture"] == {"to": 2, "forced": True}
          and saved[3]["transform_move"] == {"to": 2, "forced": False} and len(saved[4]["blocks"]) == 8,
          f"rules saved: {saved}")

    # ---- zu zweit: die Beispiele aus der Beschreibung ----
    match_id = new_match(owner, rival, variant_id)
    view = owner.ok(f"/api/matches/{match_id}")
    state = view["state"]
    a1, a2, a4, a5, d1 = 0, 6, 18, 24, 3
    check(sorted(state["zones"][str(d1)]) == [2, 4, 8, 9, 10], f"blocked squares around the guard: {state['zones']}")
    check(all(m[1] not in closed_for(state, m[0]) for m in state["legal"]), "no move enters a closed square")
    check([a1, a2, 2, 0] in [m[:4] for m in state["legal"]] and [a1, a2, -1, 0] not in [m[:4] for m in state["legal"]],
          "taking the own piece is offered, and the transformation is forced")
    move = lambda who, source, target, into: who.json(
        f"/api/matches/{match_id}/move", {"move": [source, target, into, 0], "ply": view["ply"]})
    status, data = move(owner, a1, a2, -1)
    check(status == 400, f"capturing without the forced transformation is refused: {status} {data}")
    status, view = move(owner, a1, a2, 2)
    check(status == 200, f"own capture: {view}")
    cells = view["state"]["cells"]
    check(cells[a2][:2] == [2, 0] and cells[a1] is None and sum(1 for c in cells if c and c[1] == 0) == 3,
          f"the own piece is gone and the eater became a giant: {cells[a2]}")
    check(view["history"][-1] == "Fresser a1×a2 (eigene Figur) → Riese", f"move list: {view['history']}")

    black = [m[:4] for m in view["state"]["legal"] if m[0] == a5 and m[1] == a4]
    check(sorted(black) == [[a5, a4, -1, 0], [a5, a4, 2, 0]], f"optional on a quiet move: both offered: {black}")
    status, view = move(rival, a5, a4, 2)
    check(status == 200 and view["state"]["cells"][a4][:2] == [2, 1], f"black transforms while moving: {view}")
    check(view["history"][-1] == "Wandler a5–a4 → Riese", f"move list: {view['history']}")
    check(all(m[1] not in closed_for(view["state"], m[0]) for m in view["state"]["legal"]), "still nobody enters")
    owner.ok(f"/api/matches/{match_id}/resign", {})

    # ---- Evolution: statt zu ziehen; zu zweit, in der Analyse, gegen den Computer ----
    evolving = lab_game(name="Evolutionslabor")
    del evolving["pieces"][3]["transform_move"]
    evolving["pieces"][3]["evolve"] = {"to": 2, "forced": False}   # Wandler -> Riese
    evolve_id = owner.ok("/api/variants", evolving)["id"]
    grow = [a2, a2, 2, 4]
    duel_id = new_match(owner, rival, evolve_id)
    view = owner.ok(f"/api/matches/{duel_id}")
    check(grow in [m[:4] for m in view["state"]["legal"]], f"evolving is offered: {view['state']['legal']}")
    status, view = owner.json(f"/api/matches/{duel_id}/move", {"move": grow, "ply": view["ply"]})
    check(status == 200 and view["state"]["cells"][a2][:2] == [2, 0] and view["state"]["turn"] == "b",
          f"the piece changed on its square and the turn passed: {status} {view}")
    check(view["history"][-1] == "Wandler a2 ⇒ Riese", f"move list: {view['history']}")
    reply = view["state"]["legal"][0][:4]
    status, view = rival.json(f"/api/matches/{duel_id}/move", {"move": reply, "ply": view["ply"]})
    check(status == 200 and view["ply"] == 2, f"the game goes on after an evolution: {status} {view}")
    owner.ok(f"/api/matches/{duel_id}/resign", {})
    free_all_slots(runtime)
    against = owner.ok("/api/variant-engine", {"variant_id": evolve_id, "color": "w"})
    url = f"/api/variant-engine/{against['id']}"
    against = owner.ok(url + "/move", {"move": grow, "ply": against["ply"]})
    against = owner.ok(url + "/think", {"ply": against["ply"], "seconds": 0.2})
    check(against["ply"] == 2, f"the computer answers after an evolution: {against}")
    free_all_slots(runtime)

    # ---- gegen den Computer: jeder Zug (auch seine) wird vom Server geprueft ----
    engine_view = owner.ok("/api/variant-engine", {"variant_id": variant_id, "color": "w"})
    game_url = f"/api/variant-engine/{engine_view['id']}"
    own_captures = transformations = computer_moves = 0
    chooser = random.Random(5)
    for _ in range(14):
        if engine_view["status"] != "active":
            break
        state = engine_view["state"]
        if state["turn"] == engine_view["color"]:
            legal = [m[:4] for m in state["legal"]]
            own = [m for m in legal if state["cells"][m[1]] and state["cells"][m[1]][1] == 0]
            changing = [m for m in legal if m[2] >= 0]
            chosen = own[0] if own and not own_captures else changing[0] if changing else chooser.choice(legal)
            own_captures += chosen in own
            transformations += chosen[2] >= 0
            check(all(m[1] not in closed_for(state, m[0]) for m in legal), "computer game: closed squares hold")
            engine_view = owner.ok(game_url + "/move", {"move": chosen, "ply": engine_view["ply"]})
            if chosen[2] >= 0:
                entries = json.loads(sql(runtime, "SELECT moves FROM engine_games WHERE id = ?",
                                         (engine_view["id"],))[0][0])
                check(entries[-1]["quiet"] == 0, f"a transformation restarts the quiet-move count: {entries[-1]}")
        else:
            engine_view = owner.ok(game_url + "/think", {"ply": engine_view["ply"], "seconds": 0.2})
            computer_moves += 1
    check(computer_moves >= 3 and own_captures >= 1 and transformations >= 1,
          f"played against the computer: {computer_moves} computer moves, {own_captures} own captures, "
          f"{transformations} transformations")
    free_all_slots(runtime)


def test_ratings(base: str, env: dict, runtime: Path) -> None:
    guest = Client(base)
    free_all_slots(runtime)
    sql(runtime, "DELETE FROM variants WHERE builtin = 0 AND name LIKE 'F%-%'")  # Platz fuer neue Spiele
    standard_id = next(v for v in guest.ok("/api/variants")["variants"] if v["builtin"])["id"]
    owner = register(base, "Erfinderin")
    a, b, c = [owner.ok("/api/variants", tiny_variant(name=f"Kandidat {letter}"))["id"] for letter in "ABC"]
    fans = [register(base, f"Wertung{i}") for i in range(9)]
    rate = lambda variant: f"/api/variants/{variant}/rate"

    guest.refused(401, rate(a), {"stars": 5})
    fans[0].refused(403, rate(a), {"stars": 5}, containing="Spiel es zuerst")
    owner.refused(403, rate(a), {"stars": 5}, containing="Custom Games")
    fans[0].refused(403, rate(standard_id), {"stars": 5}, containing="Maßstab")
    for bad in [6, -1, "5", 4.5, True, None]:
        fans[0].refused(400, rate(a), {"stars": bad})
    fans[0].refused(404, rate(999999), {"stars": 5})

    # echte Partie gegen eine Mitspielerin: nach 5 eigenen Zuegen noch nicht, nach 6 schon
    match_id = new_match(fans[0], fans[1], a)
    players = [fans[0], fans[1]]
    for ply in range(12):
        view = players[ply % 2].ok(f"/api/matches/{match_id}")
        if view["status"] != "active":
            break
        players[ply % 2].ok(f"/api/matches/{match_id}/move", {"move": quiet_move(view["state"]), "ply": view["ply"]})
        if ply == 9:
            check(not fans[0].ok(f"/api/variants/{a}")["rating"]["can_vote"], "5 own moves are not enough")
    check(fans[0].ok(f"/api/variants/{a}")["rating"]["can_vote"]
          and fans[1].ok(f"/api/variants/{a}")["rating"]["can_vote"], "6 own moves in a match: may vote")
    check(not fans[0].ok(f"/api/variants/{b}")["rating"]["can_vote"], "but only for the game that was played")

    # Partien gegen den Computer
    fake_play(runtime, fans[2], a, 10)                                          # 5 eigene Zuege
    fake_play(runtime, fans[3], a, 3, status="finished", reason="resign")       # aufgegeben
    fake_play(runtime, fans[4], a, 2, color="b", status="finished", reason="checkmate")  # nur 1 eigener Zug
    for fan in fans[2:5]:
        fan.refused(403, rate(a), {"stars": 5}, containing="Spiel es zuerst")
    fake_play(runtime, fans[2], a, 11)                                          # 6 eigene Zuege
    fake_play(runtime, fans[3], a, 3, status="finished", reason="checkmate")    # zu Ende gespielt
    fake_play(runtime, fans[4], a, 12, color="b")

    # die erste Stimme: abgegeben, aber das Konto ist noch zu neu
    answer = fans[0].ok(rate(a), {"stars": 5})
    check(answer["mine"] == 5 and answer["votes"] == 0 and answer["pending"] == 1, f"young account waits: {answer}")
    grow_old(runtime, *fans)
    answer = fans[0].ok(f"/api/variants/{a}")["rating"]
    check(answer["votes"] == 1 and answer["pending"] == 0 and answer["score"] == 3.33 and answer["rank"] is None,
          f"one 5-star vote is worth only 3.33 and gives no rank: {answer}")
    check(guest.ok("/api/top")["games"][0]["rank"] is None, "nothing is ranked with one vote")
    check(sql(runtime, "SELECT COUNT(*) FROM variant_ratings WHERE variant_id = ?", (a,))[0][0] == 1, "one row")

    # B: drei Stimmen mit 4, C: fuenf mit 4, A: drei mit 5
    for fan in fans[:3]:
        fake_play(runtime, fan, b, 20)
        fan.ok(rate(b), {"stars": 4})
    for fan in fans[:5]:
        fake_play(runtime, fan, c, 20)
        fan.ok(rate(c), {"stars": 4})
    top = guest.ok("/api/top")
    ranked = [(g["name"], g["rank"], g["score"]) for g in top["games"] if g["rank"]]
    check(ranked == [("Kandidat C", 1, 3.5), ("Kandidat B", 2, 3.38)], f"Bayesian ranking: {ranked}")
    fans[1].ok(rate(a), {"stars": 5})
    fans[2].ok(rate(a), {"stars": 5})
    ranked = [(g["name"], g["rank"], g["score"], g["votes"]) for g in guest.ok("/api/top")["games"] if g["rank"]]
    check(ranked == [("Kandidat A", 1, 3.75, 3), ("Kandidat C", 2, 3.5, 5), ("Kandidat B", 3, 3.38, 3)],
          f"three 5-star votes beat five 4-star votes: {ranked}")
    check(top["rules"]["min_votes_top"] == 3 and top["rules"]["vote_age"] == 3600, f"rules shown: {top['rules']}")
    text = json.dumps(guest.ok("/api/top"))
    check("Wertung" not in text, "the ranking never names voters")

    # aendern, zuruecknehmen, gleichzeitig
    fans[0].ok(rate(a), {"stars": 1})
    check(fans[0].ok(f"/api/variants/{a}")["rating"]["average"] == 3.67, "a vote can be changed")
    results = parallel([lambda s=s: fans[0].json(rate(a), {"stars": s}) for s in (2, 3, 4, 5, 2, 3)])
    check(all(status == 200 for status, _ in results)
          and sql(runtime, "SELECT COUNT(*) FROM variant_ratings WHERE variant_id = ? AND user_id = ?",
                  (a, fans[0].id))[0][0] == 1, "still one vote per account, also in parallel")
    removed = fans[0].ok(rate(a), {"stars": 0})
    check(removed["mine"] == 0 and removed["votes"] == 2 and removed["rank"] is None, f"vote taken back: {removed}")
    fans[0].ok(rate(a), {"stars": 5})

    # die Regeln gelten beim Zaehlen, nicht nur beim Abgeben
    sql(runtime, "DELETE FROM engine_games WHERE user_id = ?", (fans[2].id,))
    check(guest.ok(f"/api/variants/{a}")["rating"]["votes"] == 2, "a vote without a game no longer counts")
    fake_play(runtime, fans[2], a, 20)
    fake_play(runtime, fans[2], b, 20)
    fake_play(runtime, fans[2], c, 20)
    listed = {v["id"]: v for v in guest.ok("/api/variants")["variants"]}
    check(listed[a]["rating"]["votes"] == 3 and listed[a]["rating"]["why_not"] == "Zum Bewerten bitte anmelden.",
          f"list shows the ratings: {listed[a]['rating']}")

    # Admin: sieht jede Stimme mit Grund und kann die eines Kontos entfernen
    fresh = register(base, "Ganzneu")
    fake_play(runtime, fresh, b, 20)
    fresh.ok(rate(b), {"stars": 1})
    check(guest.request("/api/admin/ratings")[0] == 401, "votes only for the admin")
    votes = guest.ok("/api/admin/ratings", headers=auth())["votes"]
    mine = next(v for v in votes if v["user_name"] == "Ganzneu")
    check(not mine["counts"] and mine["why"] == "Konto noch zu neu", f"reason shown: {mine}")
    check(fans[0].request("/api/admin/ratings/remove", {"user_id": fresh.id}, {"X-Requested-With": "tomateto"})[0]
          == 401, "a player cannot remove votes")
    guest.refused(403, "/api/admin/ratings/remove", {"user_id": fresh.id}, auth())
    check(guest.ok("/api/admin/ratings/remove", {"user_id": fresh.id}, ADMIN)["removed"] == 1, "admin removes")

    # Export fuers Nachttraining: nur die Spiele, keine Nutzer
    script = [sys.executable, "-B", str(WEBSITE / "export_top.py"), "--runtime", str(runtime)]
    done = subprocess.run(script, capture_output=True, text=True, env=env)
    check(done.returncode == 0, f"export works: {done.stderr[-500:]}")
    exported = json.loads(done.stdout)
    check([g["name"] for g in exported["games"]] == ["Kandidat A", "Kandidat C", "Kandidat B"]
          and all(g["ranked"] for g in exported["games"]), f"top 3 exported: {exported}")
    check(all(set(g) == {"position", "ranked", "name", "pieces", "rules"} for g in exported["games"]),
          "only the game itself is exported")
    check(exported["games"][0]["rules"] == variants.to_protocol(variants.normalize(tiny_variant(name="Kandidat A"))),
          "the rules are the ones of the game")
    for secret in ["Erfinderin", "Wertung", "@example.test", "stars", "score", "votes", "user"]:
        check(secret not in done.stdout, f"export contains no {secret}")
    strict = json.loads(subprocess.run(script + ["--count", "10", "--strict"], capture_output=True, text=True,
                                       env=env).stdout)
    filled = json.loads(subprocess.run(script + ["--count", "10"], capture_output=True, text=True, env=env).stdout)
    expected = min(10, sql(runtime, "SELECT COUNT(*) FROM variants WHERE builtin = 0")[0][0])
    check(expected > 3 and len(strict["games"]) == 3 and len(filled["games"]) == expected
          and [g["ranked"] for g in filled["games"]] == [True] * 3 + [False] * (expected - 3),
          f"missing places can be filled: {len(strict['games'])} strict, {len(filled['games'])} of {expected}")

    # ein geloeschtes Spiel verschwindet samt Stimmen
    owner.ok(f"/api/variants/{b}/delete", {})
    check(sql(runtime, "SELECT COUNT(*) FROM variant_ratings WHERE variant_id = ?", (b,))[0][0] == 0
          and [g["name"] for g in guest.ok("/api/top")["games"] if g["rank"]] == ["Kandidat A", "Kandidat C"],
          "deleting a game removes its votes")


def test_ratings_tiebreak(directory: Path) -> None:
    """Gleicher Wert: mehr Stimmen zuerst, danach das aeltere Spiel."""
    from ratings import Ratings, bayes_score

    database = Database(directory / "tie" / "tie.db")
    storage = Storage(database)
    definition = variants.normalize(tiny_variant())
    with database.transaction() as db:
        for user in range(1, 20):
            db.execute("INSERT INTO users (name, name_key, password, created) VALUES (?, ?, 'x', 0)",
                       (f"u{user}", f"u{user}"))
    ids = [storage.add_variant({**definition, "name": name}, 1) for name in ("alt", "viele", "neu")]
    with database.transaction() as db:
        for variant, stars in ((ids[0], [3, 3, 3]), (ids[1], [3, 3, 3, 3]), (ids[2], [3, 3, 3])):
            for offset, value in enumerate(stars):
                user = 2 + offset
                db.execute("INSERT INTO engine_games (user_id, human_color, fens, ply, variant, created, updated) "
                           "VALUES (?, 'w', '[]', 20, ?, 0, 0)", (user, json.dumps({"variant_id": variant})))
                db.execute("INSERT INTO variant_ratings VALUES (?, ?, ?, 0, 0)", (variant, user, value))
    order = [g["name"] for g in Ratings(database, vote_age=0).top()]
    check(order == ["viele", "alt", "neu"], f"tie break: {order}")
    check(round(bayes_score(5, 1), 2) == 3.33 and round(bayes_score(90, 20), 2) == 4.2, "damped average")


def test_statistics(runtime: Path) -> None:
    """Zeit und Besuche aus den Nachfragen, Zahlen fuer die Admin-Seite."""
    from engine_games import think_seconds
    saved = os.environ.pop("TOMATETO_THINK_SECONDS", None)
    check(think_seconds() == 5.0, "the computer thinks 5 s per move")
    if saved is not None:
        os.environ["TOMATETO_THINK_SECONDS"] = saved
    from stats import Usage, statistics
    database = Database(runtime / "stats-test" / "tomateto.db")
    clock = [1_700_000_000.0]
    usage = Usage(database, clock=lambda: clock[0])
    for _ in range(13):                       # eine Minute lang alle 5 s, ein Gast
        usage.ping("10.0.0.1", None)
        clock[0] += 5
    for _ in range(3):                        # zwei Tabs desselben Kontos zaehlen einfach
        usage.ping("10.0.0.2", 7)
        usage.ping("10.0.0.2", 7)
        clock[0] += 5
    clock[0] += 3600                          # lange Pause: neuer Besuch, die Pause zaehlt nicht
    usage.ping("10.0.0.1", None)
    usage.flush()
    result = statistics(database, now=clock[0])
    times = result["time"]
    check(times["total"] == 70 and times["members_total"] == 10, f"seconds on the site: {times}")
    check(times["visits_total"] == 3, f"visits: {times}")
    check(result["accounts"]["total"] == 0 and result["engine"]["started"] == 0 and len(result["days"]) == 14,
          "an empty site has empty statistics")
    # Partien aller drei Arten, Ergebnis aus Sicht des Spielers
    with database.connect() as db:
        computer = json.dumps({"variant_id": 3, "name": "Mini", "definition": {"name": "Mini"}})
        for colour, variant, status, winner in [("w", "", "finished", "w"), ("b", "", "finished", "w"),
                                                 ("w", "", "active", ""), ("w", computer, "finished", ""),
                                                 ("b", computer, "finished", "b"), ("w", computer, "expired", "")]:
            db.execute("INSERT INTO engine_games (user_id, human_color, fens, variant, status, winner, created, "
                       "updated) VALUES (1, ?, '[]', ?, ?, ?, ?, ?)",
                       (colour, variant, status, winner, int(clock[0]), int(clock[0])))
        for standard, name, status, winner in [(1, "Standardschach", "finished", "b"), (0, "Mini", "active", "")]:
            db.execute("INSERT INTO matches (white_id, black_id, game_name, definition, standard, status, winner, "
                       "created, last_move) VALUES (1, 2, ?, '{}', ?, ?, ?, ?, ?)",
                       (name, standard, status, winner, int(clock[0]), int(clock[0])))
    result = statistics(database, now=clock[0])
    check(result["engine"] == {"started": 3, "active": 1, "won": 1, "lost": 1, "draw": 0, "aborted": 0},
          f"games against the chess engine: {result['engine']}")
    check(result["computer"] == {"started": 3, "active": 0, "won": 1, "lost": 0, "draw": 1, "aborted": 1},
          f"games against the computer: {result['computer']}")
    check((result["matches"]["started"], result["matches"]["black"], result["matches"]["custom"]) == (2, 1, 1),
          f"matches: {result['matches']}")
    check(result["popular"] == [{"name": "Mini", "computer": 3, "players": 1}], f"popular: {result['popular']}")
    check(result["days"][0]["games_played"] == 8, f"games per day: {result['days'][0]}")

    with database.connect() as db:
        stored = " ".join(str(tuple(row)) for row in db.execute("SELECT * FROM usage_daily"))
        tables = [row["name"] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    check("usage_users" not in tables, "time is never stored per account")
    check("10.0.0" not in stored, "no addresses are stored")


def test_zero_downtime(env: dict, runtime: Path) -> None:
    """serve.py schaltet auf eine neue Version um, waehrend Besucher weiter
    bedient werden; eine kaputte Version wird nicht uebernommen."""
    import deploy_site
    import releases
    site = runtime / "ci-test"
    (site / "bin").mkdir(parents=True)
    shutil.copy2(runtime / "bin" / "vmg_cli", site / "bin" / "vmg_cli")
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    log_path = site / "serve.log"
    with open(log_path, "w") as log:
        supervisor = subprocess.Popen([sys.executable, "-B", str(WEBSITE / "serve.py"), "--host", "127.0.0.1",
                                       "--port", str(port), "--import-csv", str(site / "none.csv")],
                                      env={**env, "TOMATETO_RUNTIME": str(site)}, stdout=log, stderr=log)
    stop, errors, served = threading.Event(), [], []

    def visitor():
        while not stop.is_set():
            try:
                with urllib.request.urlopen(base + "/api/status", timeout=20) as reply:
                    reply.read()
                with urllib.request.urlopen(base + "/", timeout=20) as reply:
                    served.append(b"<!-- zweite Version -->" in reply.read())
            except Exception as error:  # jede abgewiesene Anfrage zaehlt
                errors.append(repr(error))

    try:
        check(wait_until(lambda: deploy_site.running(site).get("result") == "ok", 120), "serve.py starts")
        first = releases.read_pointer(site)
        visitors = [threading.Thread(target=visitor) for _ in range(4)]
        for thread in visitors:
            thread.start()
        time.sleep(1.0)
        second = releases.make_release(site)
        page = releases.releases_dir(site) / second / "static" / "home.html"
        page.write_text(page.read_text() + "<!-- zweite Version -->")
        check(deploy_site.activate(site, second), "the new version goes online")
        time.sleep(2.5)
        check(served and served[-1] and not served[0], "visitors saw the old and then the new version")
        broken = releases.make_release(site)
        (releases.releases_dir(site) / broken / "server.py").write_text("raise SystemExit('kaputt')\n")
        check(not deploy_site.activate(site, broken), "a broken version is refused")
        time.sleep(1.0)
        check(deploy_site.running(site).get("release") == second and releases.read_pointer(site) == second,
              "the running version stays")
        releases.write_pointer(site, "previous", first)
        check(deploy_site.activate(site, releases.read_pointer(site, "previous")), "going back works")
        time.sleep(2.0)
        check(served[-1] is False, "the old page is back after the rollback")
        stop.set()
        for thread in visitors:
            thread.join(timeout=30)
        check(len(served) > 20 and not errors,
              f"no request failed while switching: {len(served)} pages, errors {errors[:3]}")
        worker = deploy_site.running(site)["worker_pid"]
        os.kill(worker, signal.SIGKILL)
        check(wait_until(lambda: deploy_site.running(site).get("worker_pid") not in (None, worker), 60),
              "a crashed server is started again")
        check(wait_until(lambda: active_status(base), 60), "and answers again")
    finally:
        stop.set()
        supervisor.terminate()
        try:
            supervisor.wait(timeout=60)
        except subprocess.TimeoutExpired:
            supervisor.kill()
            check(False, "serve.py did not stop")


def active_status(base: str) -> bool:
    try:
        return Client(base).json("/api/status")[0] == 200
    except OSError:
        return False


def test_admin(base: str, runtime: Path) -> None:
    guest = Client(base)
    stored = runtime / "data" / "admin.hash"
    other = "nur-fuer-den-test-2"
    stored.write_text(hash_password(other) + "\n")
    check(guest.request("/api/admin/stats", headers=auth(other))[0] == 200, "the password file works too")
    stored.unlink()
    check(guest.request("/api/admin/stats", headers=auth(other))[0] == 401, "and stops working when removed")
    figures = guest.ok("/api/admin/stats", headers=auth())
    check({"accounts", "time", "engine", "computer", "matches", "games", "popular", "days"}
          <= set(figures) and figures["accounts"]["total"] >= 0 and "players" not in figures,
          "statistics for the admin page, with no figures per person")
    for path in ["/admin", "/api/admin/games", "/api/admin/engines", "/api/admin/users", "/api/admin/settings",
                 "/api/admin/stats"]:
        check(guest.request(path)[0] == 401, f"{path} needs login")
        check(guest.request(path, headers=auth("wrong"))[0] == 401, f"{path} rejects wrong password")
        check(guest.request(path, headers=auth(user="root"))[0] == 401, f"{path} rejects wrong user")
        check(guest.request(path, headers=auth())[0] == 200, f"{path} accepts admin")
    check(guest.request("/admin", headers={"Authorization": "Basic !!!"})[0] == 401, "garbage auth header")
    player = register(base, "Normalnutzer")
    check(player.request("/api/admin/users")[0] == 401, "a normal account is no admin")

    users = guest.ok("/api/admin/users", headers=auth())["users"]
    row = next(u for u in users if u["name"] == "Normalnutzer")
    check(not {"email", "email_hash", "password"} & set(row), f"admin sees no mails and no hashes: {row}")
    check(guest.request("/api/admin/users/reset-password", {"id": row["id"]})[0] == 401,
          "password reset needs the admin login")
    check(player.request("/api/admin/users/reset-password", {"id": row["id"]},
                         {"X-Requested-With": "tomateto"})[0] == 401, "a player cannot reset passwords")
    guest.refused(403, "/api/admin/users/reset-password", {"id": row["id"]}, auth())
    temporary = guest.ok("/api/admin/users/reset-password", {"id": row["id"]}, ADMIN)["password"]
    player.refused(401, "/api/account")
    player.ok("/api/login", {"name": "Normalnutzer", "password": temporary})

    guest.refused(403, "/api/admin/settings", {"donate": "abc"}, auth())
    guest.refused(400, "/api/admin/settings", {"donate": "https://evil.test/spende"}, ADMIN)
    check(guest.ok("/api/status")["donate_url"] == "", "no donate button without a link")
    guest.ok("/api/admin/settings", {"donate": "TestNameNurImTest"}, ADMIN)
    check(guest.ok("/api/status")["donate_url"] == "https://paypal.me/TestNameNurImTest", "button gets the link")
    guest.ok("/api/admin/settings", {"donate": ""}, ADMIN)
    check(guest.ok("/api/status")["donate_url"] == "", "button removed again")

    status, _, _ = guest.request("/api/register", raw=b"{not json", headers={"Content-Type": "application/json"})
    check(status == 400, "broken json rejected")
    connection = http.client.HTTPConnection(urllib.parse.urlsplit(base).netloc, timeout=10)
    connection.putrequest("POST", "/api/register")
    connection.putheader("Content-Type", "application/json")
    connection.putheader("Content-Length", "50000000")
    connection.endheaders()
    check(connection.getresponse().status == 413, "oversized request refused")
    connection.close()


# ---------------------------------------------------------------- Engine-Tausch

class LoadGenerator:
    """Drei Spieler (so viele Plaetze gibt es) ziehen ununterbrochen gegen
    die Engine: ziehen, Antwort rechnen lassen, zuruecknehmen."""

    def __init__(self, players: list):
        self.players = players
        self.results = []  # (ok, engine_id, Meldung)
        self.stop = threading.Event()
        self.threads = [threading.Thread(target=self._play, args=entry) for entry in players]

    def _play(self, client: Client, game_id: int):
        url = f"/api/engine-game/{game_id}"
        while not self.stop.is_set():
            try:
                status, moved = client.json(url + "/move", {"move": "e2e4", "ply": 0})
                if status != 200:
                    self.results.append((False, None, f"move {status} {moved}"))
                    break
                status, reply = client.json(url + "/think", {"ply": 1, "seconds": 0.15})
                ok = status == 200 and reply.get("ply") == 2
                self.results.append((ok, reply.get("engine_id"), str(reply.get("error", ""))))
                if not ok:
                    break
                client.json(url + "/undo", {})
            except Exception as error:  # Verbindungsfehler = Ausfall der Website
                self.results.append((False, None, repr(error)))
                break

    def __enter__(self):
        for thread in self.threads:
            thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        for thread in self.threads:
            thread.join()


def wait_until(predicate, timeout: float = 60.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.2)
    return False


def active_engine(client: Client) -> str:
    engine = client.json("/api/status")[1]["engine"]
    return engine["id"] if engine else ""


def fresh_games(clients: list) -> list:
    return [(client, start_game(client)[1]["id"]) for client in clients]


def engine_of_new_game(client: Client) -> str:
    """Neue Partie, ein Zug, Antwort: welche Version hat gerechnet?"""
    game = client.ok("/api/engine-game", {"color": "w"})
    url = f"/api/engine-game/{game['id']}"
    client.ok(url + "/move", {"move": "e2e4", "ply": 0})
    return client.ok(url + "/think", {"ply": 1, "seconds": 0.1})["engine_id"]


def test_hot_swap(base: str, env: dict, runtime: Path, nnue_args: list | None) -> list:
    guest = Client(base)
    second = "v2-nnue" if nnue_args else "v2-classic"
    clients = [register(base, f"Last{i}") for i in range(3)]
    free_all_slots(runtime)
    players = fresh_games(clients)

    with LoadGenerator(players) as load:
        time.sleep(1.5)
        started = time.monotonic()
        # Bauen, pruefen und aktivieren - waehrend die Spieler weiterspielen.
        if nnue_args:
            deploy(env, "nnue", *nnue_args, "--id", second, "--activate")
        else:
            deploy(env, "classic", "--id", second, "--activate")
        check(wait_until(lambda: active_engine(guest) == second), "server switched to the new version by itself")
        print(f"  new version live {time.monotonic() - started:.1f} s after starting the deployment")
        time.sleep(3.0)
    bad = [r for r in load.results if not r[0]]
    served = {r[1] for r in load.results}
    print(f"  swap under load: {len(load.results)} engine moves, {len(bad)} failed, versions {sorted(served)}")
    check(not bad, f"no request may fail during the swap: {bad[:3]}")
    check(served == {"v1"}, f"running games keep their version: {served}")

    # Laufende Partien bleiben bei v1, neue bekommen die neue Version.
    check(engine_of_new_game(clients[0]) == second, "a new game uses the new version")
    url = f"/api/engine-game/{players[1][1]}"
    clients[1].ok(url + "/move", {"move": "e2e4", "ply": 0})
    check(clients[1].ok(url + "/think", {"ply": 1, "seconds": 0.1})["engine_id"] == "v1",
          "the old game still uses v1")

    # Zurueck und wieder vor ueber die Admin-Seite, unter Last.
    players = fresh_games(clients)
    with LoadGenerator(players) as load:
        for target in ["v1", second, "v1"]:
            guest.ok("/api/admin/engines/activate", {"id": target}, ADMIN)
            check(active_engine(guest) == target, f"{target} active after admin switch")
            time.sleep(0.8)
    bad = [r for r in load.results if not r[0]]
    print(f"  admin switching under load: {len(load.results)} engine moves, {len(bad)} failed")
    check(not bad and load.results, f"no request may fail during admin switching: {bad[:3]}")

    # Kaputte Versionen: deploy_engine lehnt ab, der Server auch.
    scratch = Path(tempfile.mkdtemp(prefix="tomateto-fake-"))
    illegal = fake_engine(scratch / "illegal.py", ILLEGAL_MOVER)
    crashing = fake_engine(scratch / "crash.py", "sys.stderr.write('boom on start\\n'); sys.exit(3)\n")
    for binary in (illegal, crashing):
        output = deploy(env, "uci", "--binary", str(binary), "--id", "broken", "--activate", expect_success=False)
        check("nichts veroeffentlicht" in output, "deployment says nothing was published")
        check(not (runtime / "engines" / "broken").exists(), "broken version is not published")
    check(not list((runtime / "engines").glob(".staging-*")), "no staging leftovers")
    check((runtime / "active").read_text().strip() == "v1", "active file unchanged by failed deployments")
    deploy(env, "classic", "--id", "v1", expect_success=False)  # Versionen werden nie ueberschrieben

    # Am Deploy-Skript vorbei kaputt gemacht (z.B. Netz auf dem Pi fehlerhaft kopiert).
    for name, source in [("broken-illegal", illegal), ("broken-crash", crashing)]:
        directory = runtime / "engines" / name
        directory.mkdir()
        (directory / "engine.json").write_text(json.dumps({"name": name, "command": [str(source)]}))
    players = fresh_games(clients)
    with LoadGenerator(players) as load:
        guest.refused(409, "/api/admin/engines/activate", {"id": "broken-illegal"}, ADMIN, containing="illegal")
        (runtime / "active").write_text("broken-crash\n")
        time.sleep(3.0)
        check(active_engine(guest) == "v1", "a broken active file keeps the old version serving")
    bad = [r for r in load.results if not r[0]]
    print(f"  broken versions under load: {len(load.results)} engine moves, {len(bad)} failed")
    check(not bad and load.results, f"broken versions must not affect players: {bad[:3]}")
    engines = guest.ok("/api/admin/engines", headers=auth())
    crash_row = next(v for v in engines["versions"] if v["id"] == "broken-crash")
    check("boom on start" in crash_row["error"], f"admin sees why it failed: {crash_row['error']}")
    check(engines["processes"] <= 3, f"process limit respected: {engines['processes']}")
    (runtime / "active").write_text("v1\n")
    shutil.rmtree(scratch, ignore_errors=True)  # selbst angelegt
    return clients


def test_crash_recovery(client: Client) -> None:
    """Stirbt ein laufender Engine-Prozess, merkt der Spieler nichts."""
    done = subprocess.run(["pgrep", "-f", "/engines/v1/engine_uci"], capture_output=True, text=True)
    pids = [int(p) for p in done.stdout.split()]
    check(bool(pids), "found the running engine processes")
    for pid in pids:
        os.kill(pid, 9)
    time.sleep(0.5)
    check(engine_of_new_game(client) == "v1", "request after an engine crash succeeds")


# ---------------------------------------------------------------- Nachttraining: Pi <-> Laptop

def test_run_candidate(directory: Path) -> None:
    """Welches Netz wird veroeffentlicht - das eigene oder eins vom anderen
    Rechner (incoming/)?"""
    import deploy_engine

    run = directory / "candidate" / "Spiel-0123456789"
    (run / "nets").mkdir(parents=True)
    (run / "incoming").mkdir()
    for name in ("nets/start.gnn", "nets/start.pol", "nets/round_001.gnn", "nets/round_001.pol",
                 "incoming/best.gnn", "incoming/best.pol"):
        (run / name).write_bytes(b"x")
    state = {"name": "Spiel", "rules": "variant", "round": 0, "best": "nets/start.gnn", "policy": "nets/start.pol",
             "trained_positions": 0}

    def write(base: Path, **changes) -> None:
        (base / "state.json").write_text(json.dumps({**state, **changes}), encoding="utf-8")

    write(run)
    check(deploy_engine.run_candidate(run) is None, "an untrained run is not published")
    write(run, round=1, best="nets/round_001.gnn", policy="nets/round_001.pol", trained_positions=100)
    net, policy, info, _ = deploy_engine.run_candidate(run)
    check(net.name == "round_001.gnn" and policy.name == "round_001.pol" and info["trained_positions"] == 100,
          f"own best nets: {net} {policy}")
    write(run / "incoming", round=3, trained_positions=300)
    net, policy, info, _ = deploy_engine.run_candidate(run)
    check(net == run / "incoming" / "best.gnn" and policy == run / "incoming" / "best.pol" and info["rounds"] == 3,
          f"the state with more training wins: {net}")
    write(run / "incoming", round=9, trained_positions=50)
    check(deploy_engine.run_candidate(run)[0].name == "round_001.gnn", "an older state does not replace it")
    # Wird auch das Bewertungsnetz benutzt? Erst, wenn es deutlich staerker ist als die Regeln.
    check(deploy_engine.run_candidate(run)[2]["use_net"] is False, "not measured yet: rule evaluation")
    for measured, wanted in (([40, 5, 75], False), ([95, 55, 140], True), ([-30, -70, 10], False)):
        write(run, round=1, best="nets/round_001.gnn", policy="nets/round_001.pol", trained_positions=100,
              vs_rules=measured)
        info = deploy_engine.run_candidate(run)[2]
        check(info["use_net"] is wanted, f"net used at {measured[0]:+} Elo against the rules: {info}")
    write(run, round=1, best="nets/start.gnn", policy="nets/round_001.pol", trained_positions=100,
          vs_rules=[95, 55, 140])
    check(deploy_engine.run_candidate(run)[2]["use_net"] is False,
          "only the move selection is trained: the start net is not used")


def test_engine_selection(directory: Path) -> None:
    """Womit spielt der Computergegner? Ohne Netz nur, wenn das installierte
    Programm das nachweislich kann."""
    from variant_engine import RULES_ONLY, VariantEngine, rules_key

    root = directory / "selection"
    engine = VariantEngine(root)
    trained_rules, other_rules = "variant 5 5 trained", "variant 5 5 other"
    start, trained = engine.nets / "start", engine.nets / rules_key(trained_rules)
    for folder in (engine.binary.parent, start, trained):
        folder.mkdir(parents=True)
    for path in (engine.binary, start / "net.gnn", start / "policy.pol", trained / "net.gnn"):
        path.write_bytes(b"x")

    def install(folder: Path, info: dict) -> None:
        (folder / "info.json").write_text(json.dumps(info), encoding="utf-8")

    install(start, {"name": "Startnetz"})  # aelteres Programm: kein "--net hand"
    install(trained, {"name": "Spiel", "rounds": 2, "use_net": False})
    net, info = engine.net_for(other_rules)
    check(net == start / "net.gnn" and info["label"] == "Untrainiert – allgemeines Startnetz",
          f"old program, new game: {net} {info}")
    check(engine.net_for(trained_rules)[0] == trained / "net.gnn", "old program: the trained net is used")

    install(start, {"name": "Startnetz", "hand": True})
    net, info = engine.net_for(other_rules)
    check(net == RULES_ONLY and info == {"trained": False, "rounds": 0, "label": info["label"]}
          and info["label"] == "Untrainiert – Bewertung nach den Spielregeln", f"new game: rule evaluation: {net} {info}")
    net, info = engine.net_for(trained_rules)
    check(net == RULES_ONLY and info["trained"] and info["rounds"] == 2
          and "Zugauswahl trainiert (2 Runden" in info["label"], f"net not strong enough yet: {net} {info}")
    for stored in ({"name": "Spiel", "rounds": 2, "use_net": True}, {"name": "Spiel", "rounds": 2}):
        install(trained, stored)
        check(engine.net_for(trained_rules)[0] == trained / "net.gnn", f"the trained net plays: {stored}")

    check(engine.policy_for(trained_rules) == start / "policy.pol", "without an own policy: the general one")
    (trained / "policy.pol").write_bytes(b"x")
    check(engine.policy_for(trained_rules) == trained / "policy.pol"
          and engine.policy_for(other_rules) == start / "policy.pol", "each game gets its own policy")
    for folder in (start, trained):
        (folder / "policy.pol").unlink()
    check(engine.policy_for(trained_rules) is None, "no policy installed")


def test_transfer(base: str, env: dict, runtime: Path) -> None:
    """Ein Befehl auf dem "Laptop": Top-Liste vom "Pi" holen, trainieren,
    Netze zurueck und veroeffentlichen. Beide sind hier Ordner (local:...),
    der Pi benutzt die Datenbank des laufenden Testservers."""
    guest = Client(base)
    repository = Path(os.environ.get("TOMATETO_REPO") or WEBSITE.parent)
    root = runtime / "transfer-test"
    ignored = shutil.ignore_patterns("__pycache__", "build", "runs", "data", "transfer")
    for machine in ("pi", "laptop"):
        shutil.copytree(WEBSITE, root / machine / "website",   # der geprueft Stand
                        ignore=shutil.ignore_patterns("runtime", "tests", "__pycache__", "static"))
        shutil.copytree(repository / "nnue-chess" / "generalized", root / machine / "nnue-chess" / "generalized",
                        ignore=ignored)
        shutil.copytree(repository / "variant_movegen", root / machine / "variant_movegen", ignore=ignored)
    pi, laptop = root / "pi", root / "laptop"
    first = guest.ok("/api/top")["games"][0]
    small = ["--positions", "1500", "--nodes", "300", "--gate-games", "10", "--gate-nodes", "300",
             "--reference-games", "10", "--epochs", "1", "--moves", "4", "--policy-epochs", "1"]

    def night(target: str, *extra: str) -> subprocess.CompletedProcess:
        command = [sys.executable, "-B", str(laptop / "website" / "deploy" / "train_top3.py"), target, "--dir", ".",
                   "--count", "1", "--threads", "2", "--pi-runtime", str(runtime), *small, *extra]
        # die Testkopien arbeiten in ihrem eigenen Projektordner
        own = {key: value for key, value in env.items() if key != "TOMATETO_REPO"}
        return subprocess.run(command, capture_output=True, text=True, env=own, timeout=900)

    listed = night(f"local:{pi}", "--list")
    check(listed.returncode == 0 and first["name"] in listed.stdout, f"list: {listed.stdout} {listed.stderr}")
    done = night(f"local:{pi}", "--hours", "0.5", "--max-rounds", "1")
    check(done.returncode == 0 and "Netze auf dem Pi veroeffentlicht" in done.stdout,
          f"one night, one round: {done.stdout[-2000:]} {done.stderr[-1000:]}")
    runs = list((laptop / "nnue-chess" / "generalized" / "runs").glob("*"))
    check(len(runs) == 1, f"one game trained on the laptop: {runs}")
    if len(runs) != 1:
        return
    state = json.loads((runs[0] / "state.json").read_text(encoding="utf-8"))
    check(state["round"] == 1 and state["trained_positions"] >= 1500 and (runs[0] / "best.pol").is_file(),
          f"round saved with its policy net: {state}")
    arrived = pi / "nnue-chess" / "generalized" / "runs" / runs[0].name
    files = sorted(str(p.relative_to(arrived)) for p in arrived.rglob("*") if p.is_file())
    check("incoming/state.json" in files and "incoming/best.gnn" in files and "incoming/best.pol" in files
          and not any("data" in f or f.endswith((".bin", ".moves", ".db")) for f in files),
          f"only nets, history and rules arrive on the Pi: {files}")
    published = runtime / "variant_nets" / runs[0].name.rsplit("-", 1)[1]
    info = guest.ok(f"/api/variant-engine/info/{first['id']}")
    check((published / "net.gnn").is_file() and (published / "policy.pol").is_file()
          and info["engine"]["trained"] and info["engine"]["rounds"] == 1,
          f"the running website uses the new nets at once: {info}")
    progress = (laptop / "nnue-chess" / "generalized" / "transfer" / "status.txt").read_text(encoding="utf-8")
    check(f"{first['name']}: 1 Runde, " in progress and "heute Nacht 1 Runde; auf dem Pi seit" in progress,
          f"progress file written: {progress}")
    free_all_slots(runtime)
    player = register(base, "Nachtfan")
    game = player.ok("/api/variant-engine", {"variant_id": first["id"], "color": "b"})
    reply = player.ok(f"/api/variant-engine/{game['id']}/think", {"ply": 0, "seconds": 0.3})
    check(reply["ply"] == 1, "a move with the transferred net")
    player.ok(f"/api/variant-engine/{game['id']}/resign", {}) if reply["status"] == "active" else None

    again = night(f"local:{pi}", "--hours", "0.5", "--max-rounds", "1")
    state = json.loads((runs[0] / "state.json").read_text(encoding="utf-8"))
    check(again.returncode == 0 and state["round"] == 2, f"the same command continues: {state['round']}")

    # Der Pi hat selbst weitertrainiert: davon wird weitergemacht
    own = arrived
    for name in ("state.json", "history.csv", "best.gnn", "best.pol", "game.txt", "game.names"):
        shutil.copy2(runs[0] / name, own / name)
    (own / "nets").mkdir(exist_ok=True)
    for name in ("start.gnn", "start.pol"):
        shutil.copy2(runs[0] / "nets" / name, own / "nets" / name)
    ahead = {**state, "round": 10, "trained_positions": state["trained_positions"] + 1_000_000}
    (own / "state.json").write_text(json.dumps(ahead), encoding="utf-8")
    pulled = night(f"local:{pi}", "--hours", "0.000001")
    state = json.loads((runs[0] / "state.json").read_text(encoding="utf-8"))
    check(pulled.returncode == 0 and "weiter trainierten Stand vom Pi" in pulled.stdout and state["round"] == 10,
          f"continues from the Pi's progress: {pulled.stdout[-1500:]} {pulled.stderr[-500:]} {state['round']}")

    gone = night(f"local:{root / 'weg'}", "--hours", "0.000001")
    check("nicht erreichbar" in gone.stdout, f"without the Pi the saved list is used: {gone.stdout[-800:]}")

    # Was vom anderen Rechner kommt, wird geprueft
    sys.path.insert(0, str(WEBSITE / "deploy"))
    import train_top3

    good = {"position": 1, "ranked": True, "name": "../../x,y", "pieces": ["K,1", "D"],
            "rules": variants.to_protocol(variants.normalize(tiny_variant()))}
    cleaned = train_top3.check_game(good)
    check(cleaned["name"] == "....xy" and cleaned["pieces"][0] == "K1", f"names are cleaned: {cleaned}")
    extended = {**good, "rules": variants.to_protocol(variants.normalize(lab_game()))}
    check(" extend " in extended["rules"] and train_top3.check_game(extended)["rules"] == extended["rules"],
          "games with extended rules can be trained on the laptop too")
    for bad in [{**good, "rules": "variant 8 8; rm -rf /"}, {**good, "rules": "standard"},
                {**good, "pieces": []}, {**good, "pieces": "x"}, "text"]:
        try:
            train_top3.check_game(bad)
            check(False, f"bad list entry accepted: {bad}")
        except train_top3.TransferError:
            check(True, "")
    for target in ["pi@host; ls", "-oProxyCommand=x", "a b"]:
        try:
            train_top3.Remote(target, "toMateTo", root)
            check(False, f"bad target accepted: {target}")
        except train_top3.TransferError:
            check(True, "")


# ---------------------------------------------------------------- dauerhaft rechnen

def test_idle_trainer(directory: Path) -> None:
    """Die Leerlauf-Arbeit laeuft mit niedrigster Prioritaet, haelt an, solange
    jemand wartet, und laesst beim Beenden nichts zurueck."""
    log_file = directory / "trainer.log"
    ticking = "import time\nwhile True:\n    print('tick', flush=True)\n    time.sleep(0.05)\n"
    waiting = [False]
    trainer = IdleTrainer([sys.executable, "-c", ticking], directory, log_file, busy=lambda: waiting[0],
                          log=lambda message: None)
    size = lambda: log_file.stat().st_size if log_file.exists() else 0
    trainer.start()
    check(wait_until(lambda: size() > 20, 20), "idle work starts")
    pid = trainer._process.pid
    check(os.sched_getscheduler(pid) == os.SCHED_IDLE, "it only gets time nobody else wants")
    waiting[0] = True
    time.sleep(0.8)
    paused_at = size()
    time.sleep(0.8)
    check(size() == paused_at and trainer.status()["paused"], "paused while someone waits for an answer")
    waiting[0] = False
    check(wait_until(lambda: size() > paused_at, 20), "continues afterwards")
    check(trainer.status() == {"running": True, "paused": False, "last": "tick"}, f"status: {trainer.status()}")
    trainer.stop()
    check(not Path(f"/proc/{pid}").exists(), "no process left behind")
    command = pipeline_command(Path("p.py"), directory, 0, 30)
    check(command[2:5] == ["p.py", "--watch", "--publish"] and command[command.index("--threads") + 1] == "1",
          f"pipeline call: {command}")


def test_pondering(env: dict, runtime: Path) -> None:
    """Waehrend Menschen nachdenken, rechnet der Server voraus - und keine
    Partie darf dadurch gestoert werden."""
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    log_path = runtime / "server-pondering.log"
    environment = {**env, "TOMATETO_PONDER": "1", "TOMATETO_PONDER_THREADS": "3", "TOMATETO_PONDER_SECONDS": "6"}
    free_all_slots(runtime)                 # Partien aus den Tests davor
    with open(log_path, "w") as log:
        server = subprocess.Popen([sys.executable, "-B", str(WEBSITE / "server.py"), "--host", "127.0.0.1",
                                   "--port", str(port), "--import-csv", str(runtime / "no-such.csv")],
                                  env=environment, stdout=log, stderr=log)
        try:
            guest = Client(base)

            def up():
                try:
                    return bool(active_engine(guest))
                except OSError:
                    return False

            check(wait_until(up), "server with pondering starts")
            background = lambda: guest.ok("/api/admin/engines", headers=auth())["background"]
            check(background()["training"] is None and background()["pondering"]["games"] == [],
                  f"nothing to ponder yet: {background()}")
            users = [register(base, f"Denker{i}") for i in range(3)]
            games = [start_game(u)[1] for u in users]

            def all_pondered():
                rows = background()["pondering"]["games"]
                return len(rows) == 3 and all(r["seconds"] >= 1.5 and r["expected"] for r in rows)

            check(wait_until(all_pondered, 30), f"all three games get pondered: {background()}")
            expected = {r["game"]: r["expected"] for r in background()["pondering"]["games"]}
            check(all(expected[g["id"]] in g["legal"] for g in games), f"the guess is a legal move: {expected}")

            # jede Runde: alle ziehen gleichzeitig, mal erwartet, mal nicht
            failed, slowest = [], 0.0
            for round_number in range(8):
                def turn(user, game):
                    wanted = expected.get(game["id"])
                    move = wanted if wanted in game["legal"] and round_number % 2 == 0 else \
                        game["legal"][(round_number * 7) % len(game["legal"])]
                    status, after = user.json(f"/api/engine-game/{game['id']}/move",
                                              {"move": move, "ply": game["ply"]})
                    if status != 200 or after["status"] != "active":
                        return status, after, 0.0
                    started = time.monotonic()
                    status, answer = user.json(f"/api/engine-game/{game['id']}/think",
                                               {"ply": after["ply"], "seconds": 0.3})
                    return status, answer, time.monotonic() - started

                results = parallel([lambda u=u, g=g: turn(u, g) for u, g in zip(users, games)])
                for index, (status, answer, seconds) in enumerate(results):
                    slowest = max(slowest, seconds)
                    if status != 200:
                        failed.append((status, answer))
                    games[index] = answer if status == 200 and answer["status"] == "active" \
                        else start_game(users[index])[1]
                time.sleep(0.7)
                expected = {r["game"]: r["expected"] for r in background()["pondering"]["games"]}
            check(not failed, f"24 turns while pondering, none failed: {failed[:3]}")
            check(slowest < 8.0, f"answers are not held up by pondering: slowest {slowest:.1f} s")

            games[0] = start_game(users[0])[1]      # eine frische Partie mit einem eigenen Zug
            moved = users[0].ok(f"/api/engine-game/{games[0]['id']}/move", {"move": "e2e4", "ply": 0})
            users[0].ok(f"/api/engine-game/{games[0]['id']}/think", {"ply": moved["ply"], "seconds": 0.2})
            undone = users[0].ok(f"/api/engine-game/{games[0]['id']}/undo", {})
            check(undone.get("status") == "active" and undone.get("ply") == 0, f"undo while pondering: {undone}")
            games[0] = undone
            check(wait_until(lambda: all(r["seconds"] >= 6 for r in background()["pondering"]["games"]), 60),
                  "pondering of one position ends after TOMATETO_PONDER_SECONDS")
            slices = background()["pondering"]["slices"]
            time.sleep(1.5)
            check(background()["pondering"]["slices"] == slices, "then the cores are left alone")

            for user, game in zip(users, games):
                user.ok(f"/api/engine-game/{game['id']}/resign", {})
            check(wait_until(lambda: background()["pondering"]["games"] == [], 20), "finished games are dropped")
            check(wait_until(lambda: guest.ok("/api/admin/engines", headers=auth())["processes"] <= 3, 20),
                  "their engine processes are given back")
            # mitten im Vorausrechnen beenden: es darf nichts zurueckbleiben
            for user in users:
                start_game(user)
            time.sleep(1.0)
        finally:
            server.terminate()
            try:
                server.wait(timeout=20)
            except subprocess.TimeoutExpired:
                server.kill()
                check(False, "server with pondering did not stop on SIGTERM")
    free_all_slots(runtime)
    time.sleep(1.0)
    left = subprocess.run(["pgrep", "-f", str(runtime) + "/engines/"], capture_output=True, text=True).stdout.split()
    check(not left, f"no engine processes left behind after pondering: {left}")
    errors = [line for line in log_path.read_text().splitlines()
              if "internal error" in line or "Traceback" in line or line.rstrip().endswith("Error')")]
    check(not errors, f"no errors in the pondering server's log: {errors[:5]}")


# ---------------------------------------------------------------- Betrieb und Veroeffentlichung

def test_guard_and_backups(directory: Path) -> None:
    """Die Sperre und die Sicherungen mit einer gestellten Uhr."""
    now = [1000.0]
    guard = AdminGuard(failures=3, window=100, lock=200, total_failures=6, total_window=1000,
                       clock=lambda: now[0])
    guard.success("me")
    for _ in range(10):
        guard.failure("a", "same-old-password")
    check(guard.wait_seconds("a") == 0, "repeating one wrong password does not lock")
    guard.failure("a", "second")
    guard.failure("a", "third")
    check(0 < guard.wait_seconds("a") <= 200, "three different wrong passwords lock the sender")
    check(guard.wait_seconds("b") == 0, "others are not locked")
    now[0] += 201
    check(guard.wait_seconds("a") == 0, "the lock ends")
    for sender in "bcd":
        guard.failure(sender, "guess")
    check(guard.wait_seconds("fresh") > 0, "guessing from many addresses locks unknown senders")
    check(guard.wait_seconds("me") == 0, "but never the one who logged in before")
    check(guard.status()["failures_24h"] == 6, f"counted: {guard.status()}")
    now[0] += 1001
    check(guard.wait_seconds("fresh") == 0, "the global lock ends too")

    folder = directory / "backup-check"
    folder.mkdir(parents=True)
    db = sqlite3.connect(str(folder / "tomateto.db"))
    with db:
        db.execute("CREATE TABLE t (x)")
        db.execute("INSERT INTO t VALUES (42)")
    db.close()
    clock = [time.time()]
    backups = Backups(folder / "tomateto.db", keep=3, log=lambda *_: None, clock=lambda: clock[0])
    (folder / "backup").mkdir()
    (folder / "backup" / "von-hand-vorher.db").write_bytes(b"keep me")
    os.utime(folder / "backup" / "von-hand-vorher.db", (clock[0] - 100 * 86400,) * 2)
    manual = backups.create("hand")
    check(backups.run_if_due().startswith("auto-"), "the first daily backup is made at once")
    check(backups.run_if_due() == "", "not twice a day")
    for _ in range(6):
        clock[0] += 86400 + 5
        check(backups.run_if_due().startswith("auto-"), "one backup per day")
    names = [entry["name"] for entry in backups.list()]
    check(sum(name.startswith("auto-") for name in names) == 3, f"only the last 3 automatic ones stay: {names}")
    check(manual in names and "von-hand-vorher.db" in names, f"other files are never deleted: {names}")
    archive = zipfile.ZipFile(io.BytesIO(backups.archive(manual)))
    check("tomateto.db" in archive.namelist() and "mail.key" not in archive.namelist(),
          f"download content: {archive.namelist()}")
    (folder / "restored.db").write_bytes(archive.read("tomateto.db"))
    restored = sqlite3.connect(str(folder / "restored.db"))
    check(restored.execute("SELECT x FROM t").fetchone() == (42,), "the backup holds the data")
    restored.close()
    for bad in ["../tomateto.db", "..%2Ftomateto.db", "mail.key", "gibt-es-nicht.db", ""]:
        try:
            backups.archive(bad)
            check(False, f"archive({bad!r}) must be refused")
        except ApiError as error:
            check(error.status == 404, f"archive({bad!r}) gives 404")


def test_launch(env: dict, runtime: Path) -> None:
    """Was zum Veroeffentlichen noetig ist: Admin-Sperre, Einstellungen,
    Impressum, Konten loeschen und sperren, Sicherungen."""
    test_guard_and_backups(runtime)
    own = runtime / "launch"
    shutil.copytree(runtime / "bin", own / "bin")
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    log_path = runtime / "server-launch.log"
    environment = {**env, "TOMATETO_RUNTIME": str(own), "TOMATETO_TRUST_PROXY": "1",
                   "TOMATETO_MATCHES_PER_PLAYER": "5"}
    with open(log_path, "w") as log:
        server = subprocess.Popen([sys.executable, "-B", str(WEBSITE / "server.py"), "--host", "127.0.0.1",
                                   "--port", str(port), "--import-csv", str(own / "no-such.csv")],
                                  env=environment, stdout=log, stderr=log)
        try:
            guest = Client(base, "Gast")

            def up():
                try:
                    return guest.request("/api/status")[0] == 200
                except OSError:
                    return False

            check(wait_until(up), "server for the launch tests starts")
            admin = lambda path, body=None: guest.ok(path, body, ADMIN if body is not None else auth())

            # ---- Einstellungen
            before = admin("/api/admin/settings")
            check(before["registration_open"] and before["max_engine_games"] == 3 and before["engine_idle_minutes"] == 5
                  and before["claim_hours"] == 72 and before["notice"] == "" and before["pondering"] is False
                  and before["max_matches"] == 100 and before["live_matches"] == 0,
                  f"defaults come from the start: {before}")
            for bad in [{"max_engine_games": 0}, {"max_engine_games": 99}, {"max_engine_games": "3"},
                        {"registration_open": 1}, {"notice": "x" * 301}, {"unknown": 1},
                        {"donate": "TestNameNurImTest", "claim_hours": 0}, {"impressum": 5}]:
                guest.refused(400, "/api/admin/settings", bad, ADMIN)
            check(admin("/api/admin/settings") == before, "a refused request changes nothing at all")
            admin("/api/admin/settings", {"max_engine_games": 1, "engine_idle_minutes": 7, "claim_hours": 1})
            check(guest.ok("/api/status")["engine_games"]["max"] == 1
                  and guest.ok("/api/status")["engine_games"]["idle_minutes"] == 7, "limits apply at once")
            admin("/api/admin/settings", {"notice": "  Wartung um 20 Uhr\r\n<b>kurz</b>\x07  "})
            check(guest.ok("/api/status")["notice"] == "Wartung um 20 Uhr\n<b>kurz</b>", "notice, cleaned")
            admin("/api/admin/settings", {"notice": ""})
            check(guest.ok("/api/status")["notice"] == "", "notice removed")

            check(guest.ok("/api/legal") == {"impressum": "", "privacy": ""}, "no legal texts yet")
            admin("/api/admin/settings", {"impressum": "Zeile 1\nZeile 2", "privacy": "Datenschutz-Text"})
            check(guest.ok("/api/legal") == {"impressum": "Zeile 1\nZeile 2", "privacy": "Datenschutz-Text"},
                  "legal texts are public")
            for page in ("/impressum", "/datenschutz"):
                status, body, headers = guest.request(page)
                check(status == 200 and b"/api/legal" in body, f"{page} is a page")

            engines = lambda: guest.ok("/api/admin/engines", headers=auth())["background"]
            check(engines()["pondering"] is None and engines()["training"] is None, "background work is off")
            admin("/api/admin/settings", {"pondering": True})
            check(engines()["pondering"] is not None, "pondering can be switched on")
            admin("/api/admin/settings", {"pondering": False})
            check(engines()["pondering"] is None, "and off again")

            # ---- Registrierung zu
            anna, ben = register(base, "AnnaLoeschtest"), register(base, "Ben")
            admin("/api/admin/settings", {"registration_open": False})
            check(guest.ok("/api/status")["registration_open"] is False, "pages learn that registration is closed")
            Client(base, "neu").refused(403, "/api/register", {"name": "Neuling", "password": PASSWORD},
                                        containing="Neue Konten")
            Client(base, "neu").refused(403, "/api/guest", {"name": "Neuling"}, containing="Neue Konten")
            admin("/api/admin/settings", {"registration_open": True})

            # ---- Konto selbst loeschen
            mine = anna.ok("/api/variants", tiny_variant(name="Annas Spiel"))["id"]
            standard = next(v["id"] for v in anna.ok("/api/variants")["variants"] if v["builtin"])
            invite = anna.ok("/api/invites", {"to": ben.id, "variant_id": standard, "color": "w"})["id"]
            match_id = ben.ok(f"/api/invites/{invite}/accept", {})["match_id"]
            anna.refused(403, "/api/account/delete", {"password": "falsch-falsch", "delete_games": False},
                         containing="Passwort")
            anna.refused(400, "/api/account/delete", {"password": PASSWORD})
            Client(base).refused(401, "/api/account/delete", {"password": PASSWORD, "delete_games": False})
            old_cookie = anna.cookie
            anna.ok("/api/account/delete", {"password": PASSWORD, "delete_games": False})
            check(anna.cookie == "", "the cookie is removed")
            anna.cookie = old_cookie
            anna.refused(401, "/api/account")
            Client(base).refused(401, "/api/login", {"name": "AnnaLoeschtest", "password": PASSWORD})
            view = ben.ok(f"/api/matches/{match_id}")
            check(view["status"] == "aborted" and view["reason"] == "account_deleted", f"the match ends: {view}")
            check("Gelöschtes Konto" in json.dumps(view, ensure_ascii=False)
                  and "Anna" not in json.dumps(view, ensure_ascii=False), "the opponent sees no name any more")
            check(all("Anna" not in p["name"] and p["name"] != "Gelöschtes Konto"
                      for p in ben.ok("/api/players")["players"]), "gone from the player list")
            check(all(u["id"] != anna.id for u in admin("/api/admin/users")["users"]), "gone from the admin list")
            kept = guest.ok(f"/api/variants/{mine}")
            check(kept["owner"] == "Gelöschtes Konto", f"the game stays without a name: {kept['owner']}")
            row = sql(own, "SELECT name, name_key, password, deleted FROM users WHERE id = ?", (anna.id,))[0]
            check(row == ("Gelöschtes Konto", f"deleted:{anna.id}", "deleted", 1), f"nothing personal left: {row}")
            again = Client(base, "AnnaLoeschtest")
            again.ok("/api/register", {"name": "AnnaLoeschtest", "password": PASSWORD})
            carl = register(base, "Carl")
            carls = carl.ok("/api/variants", tiny_variant(name="Carls Spiel"))["id"]
            carl.ok("/api/account/delete", {"password": PASSWORD, "delete_games": True})
            guest.refused(404, f"/api/variants/{carls}")

            # ---- Grenze fuer Partien zwischen Spielern
            def invite_to(sender, receiver):
                return sender.ok("/api/invites", {"to": receiver.id, "variant_id": standard, "color": "w"})["id"]

            players = [register(base, f"Spieler{i}") for i in range(4)]
            first = players[1].ok(f"/api/invites/{invite_to(players[0], players[1])}/accept", {})["match_id"]
            admin("/api/admin/settings", {"max_matches": admin("/api/admin/settings")["live_matches"]})
            waiting = invite_to(players[2], players[3])
            players[3].refused(409, f"/api/invites/{waiting}/accept", {}, containing="Partien zwischen Spielern")
            check(any(i["id"] == waiting for i in players[3].ok("/api/overview")["incoming"]),
                  "the invitation stays open when all places are taken")
            sql(own, "UPDATE matches SET last_move = last_move - 1900 WHERE id = ?", (first,))
            players[3].ok(f"/api/invites/{waiting}/accept", {})
            check(players[0].ok(f"/api/matches/{first}")["status"] == "active",
                  "a game left alone gives up its place but goes on")
            admin("/api/admin/settings", {"max_matches": 500})
            busy, partner, extra = players[0], players[1], players[2]
            sql(own, "UPDATE matches SET status = 'aborted'")
            for _ in range(5):
                partner.ok(f"/api/invites/{invite_to(busy, partner)}/accept", {})
            sixth = invite_to(extra, busy)
            busy.refused(409, f"/api/invites/{sixth}/accept", {}, containing="Du hast schon 5")
            extra.ok(f"/api/invites/{sixth}/cancel", {})
            seventh = invite_to(busy, extra)
            extra.refused(409, f"/api/invites/{seventh}/accept", {}, containing="Dein Gegenüber hat schon 5")
            busy.ok(f"/api/invites/{seventh}/cancel", {})

            # ---- sperren und loeschen als Admin
            dora = register(base, "Dora")
            guest.refused(403, "/api/admin/users/block", {"id": dora.id, "blocked": True}, auth())
            check(dora.request("/api/admin/users/block", {"id": ben.id, "blocked": True},
                               {"X-Requested-With": "tomateto"})[0] == 401, "players cannot block")
            admin("/api/admin/users/block", {"id": dora.id, "blocked": True})
            dora.refused(401, "/api/account")
            Client(base).refused(403, "/api/login", {"name": "Dora", "password": PASSWORD}, containing="gesperrt")
            Client(base).refused(401, "/api/login", {"name": "Dora", "password": "falsch-falsch"})
            check(all(p["name"] != "Dora" for p in ben.ok("/api/players")["players"]), "blocked: not invitable")
            ben.refused(404, "/api/invites", {"to": dora.id, "variant_id": standard, "color": "w"})
            check(next(u for u in admin("/api/admin/users")["users"] if u["id"] == dora.id)["blocked"],
                  "the admin sees who is blocked")
            admin("/api/admin/users/block", {"id": dora.id, "blocked": False})
            Client(base).ok("/api/login", {"name": "Dora", "password": PASSWORD})
            admin("/api/admin/users/delete", {"id": dora.id, "delete_games": False})
            Client(base).refused(401, "/api/login", {"name": "Dora", "password": PASSWORD})
            guest.refused(404, "/api/admin/users/delete", {"id": dora.id, "delete_games": False}, ADMIN)
            guest.refused(404, "/api/admin/users/block", {"id": 999999, "blocked": True}, ADMIN)

            # ---- Sicherungen, Zustand, Version
            listed = lambda: admin("/api/admin/backups")["backups"]
            check(wait_until(lambda: any(b["automatic"] for b in listed()), 20), "a daily backup is made at start")
            name = admin("/api/admin/backups", {})["name"]
            check(any(b["name"] == name and not b["automatic"] for b in listed()), "backup by hand")
            status, body, headers = guest.request(f"/admin/backup/{name}", headers=auth())
            check(status == 200 and "attachment" in headers.get("Content-Disposition", "")
                  and "tomateto.db" in zipfile.ZipFile(io.BytesIO(body)).namelist(), "backup download")
            check(guest.request(f"/admin/backup/{name}")[0] == 401, "download needs the admin login")
            check(guest.request("/admin/backup/..%2Ftomateto.db", headers=auth())[0] == 404, "no other files")
            check(guest.request("/api/admin/backups", headers=auth("wrong"))[0] == 401, "list needs the login")
            system = admin("/api/admin/system")
            check({"temperature", "load", "memory", "disk", "uptime", "release", "previous", "supervised",
                   "admin", "throttled"} <= set(system) and system["disk"]["free"] > 0, f"system state: {system}")
            check(system["supervised"] is False, "without serve.py there is no switching")
            guest.refused(409, "/api/admin/rollback", {"release": "x"}, ADMIN)

            # ---- hinter dem Tunnel (nur von diesem Rechner aus geglaubt)
            credentials = {"name": "Ben", "password": PASSWORD}
            plain = Client(base).request("/api/login", credentials)[2].get("Set-Cookie", "")
            tunnel = Client(base).request("/api/login", credentials,
                                          {"X-Forwarded-Proto": "https"})[2].get("Set-Cookie", "")
            check("tm_session=" in plain and "Secure" not in plain, f"home network over http: {plain[-60:]}")
            check("; Secure" in tunnel, f"through the https tunnel the cookie is Secure: {tunnel[-60:]}")

            def raw(method: str, path: str, headers: dict, body: bytes | None = None):
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)  # folgt keiner Umleitung
                connection.request(method, path, body=body, headers=headers)
                answer = connection.getresponse()
                answer.read()
                connection.close()
                return answer.status, dict(answer.getheaders())

            for method, path in (("GET", "/account?next=/lobby"), ("HEAD", "/"), ("GET", "/api/status")):
                status, reply = raw(method, path, {"X-Forwarded-Proto": "http", "Host": "tomateto.example"})
                check(status == 308 and reply.get("Location") == "https://tomateto.example" + path,
                      f"{method} {path} over http goes to https: {status} {reply.get('Location')}")
            status, reply = raw("POST", "/api/login", {"X-Forwarded-Proto": "http", "Host": "tomateto.example",
                                "Content-Type": "application/json"}, json.dumps(credentials).encode())
            check(status == 308 and "Set-Cookie" not in reply, f"no login over http: {status}")
            status, reply = raw("GET", "/", {"X-Forwarded-Proto": "http", "Host": "evil.test/@x"})
            check(status == 400 and "Location" not in reply, f"odd host names are not redirected: {status}")
            status, reply = raw("GET", "/", {"X-Forwarded-Proto": "https"})
            check(status == 200 and reply.get("Strict-Transport-Security"), "https gets HSTS")
            status, reply = raw("GET", "/", {})
            check(status == 200 and "Strict-Transport-Security" not in reply, "the home network stays plain http")

            # ---- Sperre der Admin-Anmeldung (Absender ueber X-Forwarded-For)
            from_where = lambda ip, password: guest.request(
                "/api/admin/stats", headers={**auth(password), "X-Forwarded-For": ip})
            for _ in range(7):
                check(from_where("198.51.100.7", "alt-gespeichert")[0] == 401, "one stale password: no lock")
            check(from_where("198.51.100.7", ADMIN_PASSWORD)[0] == 200, "the right one still works")
            for number in range(5):
                check(from_where("198.51.100.9", f"geraten-{number}")[0] == 401, "wrong guess")
            status, body, headers = from_where("198.51.100.9", ADMIN_PASSWORD)
            check(status == 429 and int(headers.get("Retry-After", "0")) > 600, f"locked: {status} {headers}")
            check(guest.request("/admin", headers={**auth(), "X-Forwarded-For": "198.51.100.9"})[0] == 429,
                  "the admin page is locked too")
            check(from_where("198.51.100.10", ADMIN_PASSWORD)[0] == 200, "others are not affected")
            state = guest.ok("/api/admin/system", headers={**auth(), "X-Forwarded-For": "198.51.100.10"})["admin"]
            check(state["locked_now"] == 1 and state["failures_24h"] >= 6, f"the admin sees it: {state}")
        finally:
            server.terminate()
            server.wait(timeout=15)
    errors = [line for line in log_path.read_text().splitlines() if "internal error" in line or "Traceback" in line]
    check(not errors, f"no internal errors in the launch test server log: {errors[:5]}")

    # Einstellungen ueberstehen einen Neustart; auf einem Rechner ohne Training
    # (wie dem Pi) laesst es sich auch ueber die Admin-Seite nicht einschalten
    with open(log_path, "a") as log:
        server = subprocess.Popen([sys.executable, "-B", str(WEBSITE / "server.py"), "--host", "127.0.0.1",
                                   "--port", str(port), "--import-csv", str(own / "no-such.csv")],
                                  env={**environment, "TOMATETO_TRAINING_ALLOWED": "0",
                                       "TOMATETO_IDLE_TRAINING": "1"}, stdout=log, stderr=log)
        try:
            guest = Client(base)

            def up_again():
                try:
                    return guest.request("/api/status")[0] == 200
                except OSError:
                    return False

            check(wait_until(up_again), "restart")
            slots = guest.ok("/api/status")["engine_games"]
            check(slots["max"] == 1 and slots["idle_minutes"] == 7, f"settings survive a restart: {slots}")
            locked = guest.ok("/api/admin/settings", headers=auth())
            check(locked["available"] == {"pondering": True, "idle_training": False}, f"training locked: {locked}")
            guest.refused(409, "/api/admin/settings", {"idle_training": True, "notice": "nein"}, ADMIN,
                          containing="gesperrt")
            check(guest.ok("/api/admin/settings", headers=auth())["notice"] == "", "refused as a whole")
            guest.ok("/api/admin/settings", {"idle_training": False}, ADMIN)
            check(guest.ok("/api/admin/engines", headers=auth())["background"]["training"] is None,
                  "no trainer runs, even if the environment asks for it")
        finally:
            server.terminate()
            server.wait(timeout=15)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", type=Path, help="leeres Verzeichnis (sonst ein temporaeres)")
    parser.add_argument("--nnue-nets", type=Path, help="nnue-chess-Verzeichnis: zweite Version ist die NNUE-Engine")
    parser.add_argument("--legacy-csv", type=Path, help="Kopie einer alten games.csv zum Import-Test")
    parser.add_argument("--only", help="nur diese Teile, mit Komma getrennt (schnelle Pruefung vor dem Ausrollen)")
    args = parser.parse_args()
    only = None if args.only is None else {part.strip() for part in args.only.split(",")}
    wanted = lambda part: only is None or part in only

    runtime = (args.runtime or Path(tempfile.mkdtemp(prefix="tomateto-test-"))).resolve()
    env = {**os.environ, "TOMATETO_RUNTIME": str(runtime), "TOMATETO_ADMIN_PASSWORD": ADMIN_PASSWORD,
           "TOMATETO_PUZZLES_DIR": str(runtime / "no_puzzles"), "TOMATETO_REGISTER_LIMIT": "500", "PYTHONDONTWRITEBYTECODE": "1", "TOMATETO_VOTE_AGE_SECONDS": "3600",
           # schnelle Zuege, kein Rechnen im Hintergrund (eigene Tests schalten es ein)
           "TOMATETO_THINK_SECONDS": "0.3", "TOMATETO_MATCHES_PER_PLAYER": "100", "TOMATETO_PONDER": "0", "TOMATETO_IDLE_TRAINING": "0",
           "TOMATETO_MAX_SEARCHES": "2",
           # kurze Pausen und Rechenzeiten fuer Engine-Duelle und Analyse
           "TOMATETO_DUEL_DELAYS": "1,2", "TOMATETO_DUEL_THINK_SECONDS": "0.3", "TOMATETO_ANALYSIS_SECONDS": "0.8"}
    print(f"runtime: {runtime}")

    deploy(env, "movegen", "--quick")
    deploy(env, "classic", "--id", "v1", "--activate")
    test_rules_and_helpers(Movegen(runtime / "bin" / "vmg_cli"))
    test_migration(runtime)
    test_address_removal(runtime)

    nnue_args = None
    if args.nnue_nets:
        nets = args.nnue_nets.resolve()
        spec = (f"2-14:{nets}/run.nnue,15-20:{nets}/ToMateTo5_15_20_4.nnue,"
                f"21-26:{nets}/ToMateTo5_21_26_2.nnue,27-32:{nets}/ToMateTo5_27_32_2.nnue")
        nnue_args = ["--arch", "512,64,32,32", "--net-buckets", spec, "--tablebases", f"{nets}/tablebases/3-4-5"]

    csv = args.legacy_csv or runtime / "no-such.csv"
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    log_path = runtime / "server.log"
    with open(log_path, "w") as log:
        server = subprocess.Popen([sys.executable, "-B", str(WEBSITE / "server.py"), "--host", "127.0.0.1",
                                   "--port", str(port), "--import-csv", str(csv)], env=env, stdout=log, stderr=log)
        try:
            def up():
                try:
                    return active_engine(Client(base)) == "v1"
                except OSError:
                    return False

            check(wait_until(up), "server starts with v1")
            if args.legacy_csv:
                games = Client(base).ok("/api/admin/games", headers=auth())["games"]
                expected = max(0, len(args.legacy_csv.read_text().splitlines()) - 1)
                check(len(games) == expected, f"legacy games imported: {len(games)}/{expected}")
            for name, test in [("pages", lambda: test_pages(Client(base), runtime)),
                               ("accounts", lambda: test_accounts(base, runtime)),
                               ("guests", lambda: test_guests(base, runtime)),
                               ("tournament and about", lambda: test_tournament_and_about(base, runtime)),
                               ("own games", lambda: test_variants(base)),
                               ("player vs player", lambda: test_matches(base, runtime)),
                               ("friends and chat", lambda: test_social(base, runtime)),
                               ("engine levels", lambda: test_engine_levels(base, runtime)),
                               ("puzzles", lambda: test_puzzles(base, runtime)),
                               ("puzzle rush", lambda: test_rush(base, runtime)),
                               ("contributing", lambda: test_contrib(base, runtime)),
                               ("original games and levels", lambda: test_original_games_and_levels(base, runtime)),
                               ("leaderboards and 960", lambda: test_leaderboards_and_960(base, runtime)),
                               ("remote workers", lambda: test_remote_workers(base, runtime, env)),
                               ("engine games", lambda: test_engine_games(base, runtime)),
                               ("waiting list", lambda: test_waitlist(base, runtime)),
                               ("own games vs computer", lambda: test_variant_engine(base, env, runtime)),
                               ("extended rules", lambda: test_extended_rules(base, runtime)),
                               ("new rules and review", lambda: test_new_rules_and_review(base, env, runtime)),
                               ("ratings and top list", lambda: test_ratings(base, env, runtime)),
                               ("night training transfer", lambda: test_transfer(base, env, runtime)),
                               ("admin", lambda: test_admin(base, runtime))]:
                if not wanted(name):
                    continue
                before = (checks, len(failures))
                test()
                print(f"  {name}: {checks - before[0]} checks, {len(failures) - before[1]} failed", flush=True)
            if only is None:
                clients = test_hot_swap(base, env, runtime, nnue_args)
                test_crash_recovery(clients[0])
            if wanted("duels and analysis"):
                before = (checks, len(failures))
                test_duels_and_analysis(base, env, runtime)
                print(f"  duels and analysis: {checks - before[0]} checks, {len(failures) - before[1]} failed",
                      flush=True)
            check(server.poll() is None, "the server process was never restarted")
        finally:
            server.terminate()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()
                check(False, "server did not stop on SIGTERM")
    time.sleep(1.0)
    left = subprocess.run(["pgrep", "-f", str(runtime) + "/engines/"], capture_output=True, text=True).stdout.split()
    check(not left, f"no engine processes left behind: {left}")
    errors = [line for line in log_path.read_text().splitlines() if "internal error" in line or "Traceback" in line]
    check(not errors, f"no internal errors in the server log: {errors[:5]}")

    for name, test in [("tie break", lambda: test_ratings_tiebreak(runtime)),
                               ("load control", lambda: test_load_control(runtime)),
                       ("which net is published", lambda: test_run_candidate(runtime)),
                       ("which engine plays", lambda: test_engine_selection(runtime)),
                       ("idle training", lambda: test_idle_trainer(runtime)),
                       ("pondering", lambda: test_pondering(env, runtime)),
                       ("statistics", lambda: test_statistics(runtime)),
                       ("launch", lambda: test_launch(env, runtime)),
                       ("deploy without downtime", lambda: test_zero_downtime(env, runtime))]:
        if not wanted(name):
            continue
        before = (checks, len(failures))
        test()
        print(f"  {name}: {checks - before[0]} checks, {len(failures) - before[1]} failed", flush=True)

    print(f"{checks} checks, {len(failures)} failed   (server log: {log_path})")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
