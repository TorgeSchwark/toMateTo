"""Passwortschutz fuer eine Vorschau der Website (nur mit TOMATETO_PREVIEW=1).

Eine Vorschau laeuft neben der echten Seite: eigener Port, eigener Ordner, eigene
Datenbank. Damit ein Tester sie ueber das Netz ansehen kann, ohne dass jeder sie sieht,
braucht jede Anfrage erst das gemeinsame Vorschau-Passwort. Fehlt die Pruefsumme
(TOMATETO_PREVIEW_PASSWORD_HASH), bleibt alles gesperrt: lieber eine Seite zu wenig als
eine offene.

    python3 preview_password.py       Pruefsumme fuer ein neues Passwort ausgeben

Ohne gueltiges Cookie bekommt jede Anfrage nur das Anmeldeformular (Status 401;
Programme bekommen ein kurzes JSON). Das richtige Passwort setzt ein signiertes Cookie
fuer 7 Tage, ein neues Passwort macht alle alten Cookies ungueltig. Falsche Passwoerter
bremst admin_guard.py wie bei der Admin-Seite: nach 5 verschiedenen falschen ist der
Absender 15 Minuten gesperrt.

Der Handler, der allow() aufruft (server.py), liefert: path, command, headers, rfile,
close_connection, _send(status, content_type, body, extra), _client() und
_forwarded_scheme().
"""

from __future__ import annotations

import hashlib
import hmac
import html
import threading
import time
from urllib.parse import parse_qs

from accounts import verify_password
from admin_guard import AdminGuard

COOKIE = "tm_vorschau"
LOGIN_PATH = "/__vorschau"
VALID_SECONDS = 7 * 24 * 3600
MAX_FORM = 4096

_PAGE = """<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>ToMateTo – Vorschau</title>
<style>
  :root { color-scheme: light dark; }
  body { margin: 0; min-height: 100vh; display: grid; place-items: center; font: 16px/1.5 system-ui, sans-serif; }
  main { width: min(22rem, 90vw); padding: 1.5rem; border: 1px solid #8884; border-radius: .75rem; }
  h1 { margin: 0 0 .5rem; font-size: 1.4rem; }
  h1 small { font-weight: 400; opacity: .7; }
  p { margin: .5rem 0; }
  .en { opacity: .7; font-size: .9rem; }
  .err { color: #c0392b; font-weight: 600; }
  input, button { box-sizing: border-box; width: 100%; padding: .6rem .7rem; font: inherit; margin-top: .6rem; }
  button { cursor: pointer; }
</style>
</head>
<body>
<main>
<h1>ToMateTo <small>Vorschau</small></h1>
<p>Diese Vorschau ist nicht öffentlich. Bitte das Passwort eingeben.</p>
<p class="en">This preview is private. Please enter the password.</p>
@NOTE@
<form method="post" action="@ACTION@">
<input type="hidden" name="next" value="@NEXT@">
<input type="password" name="password" autocomplete="current-password" autofocus required maxlength="200" aria-label="Passwort / Password">
<button type="submit">Öffnen / Open</button>
</form>
</main>
</body>
</html>
"""


class PreviewGate:
    def __init__(self, password_hash: str, delay: float = 1.0, clock=time.time):
        self.password_hash = password_hash
        self.delay = delay                  # Pause nach einem falschen Passwort (bremst das Raten)
        self.clock = clock
        self.guard = AdminGuard()
        self._lock = threading.Lock()       # sonst umgingen parallele Anfragen die Sperre
        self._key = hashlib.sha256(b"tomateto-vorschau|" + password_hash.encode()).digest()

    @classmethod
    def from_env(cls, env) -> "PreviewGate | None":
        """None: keine Vorschau, die Seite ist ganz normal."""
        if env.get("TOMATETO_PREVIEW") != "1":
            return None
        return cls(env.get("TOMATETO_PREVIEW_PASSWORD_HASH", "").strip())

    @property
    def configured(self) -> bool:
        return bool(self.password_hash)

    def _mac(self, expires: str) -> str:
        return hmac.new(self._key, expires.encode(), hashlib.sha256).hexdigest()

    def make_cookie(self) -> str:
        expires = str(int(self.clock()) + VALID_SECONDS)
        return f"{expires}.{self._mac(expires)}"

    def cookie_ok(self, value: str) -> bool:
        expires, _, mac = value.partition(".")
        if not self.configured or not (expires.isascii() and expires.isdigit()) or len(expires) > 12 or not mac:
            return False
        # als Bytes vergleichen: ein fremdes Zeichen im Cookie darf keinen Fehler ausloesen
        return int(expires) >= self.clock() and hmac.compare_digest(mac.encode("utf-8", "replace"),
                                                                    self._mac(expires).encode())

    def check(self, client: str, password: str) -> tuple:
        """(stimmt das Passwort, Wartezeit in Sekunden, falls der Absender gesperrt ist)"""
        with self._lock:
            wait = self.guard.wait_seconds(client)
            if wait:
                return False, wait
            if self.configured and verify_password(password, self.password_hash):
                self.guard.success(client)
                return True, 0
            self.guard.failure(client, hashlib.sha256(password.encode("utf-8", "replace")).hexdigest())
        return False, 0


def _safe_target(target: str) -> str:
    """Wohin es nach der Anmeldung geht: nur Pfade auf dieser Seite."""
    if (not target.startswith("/") or target.startswith("//") or target.startswith(LOGIN_PATH) or "\\" in target
            or len(target) > 2000 or any(ord(char) < 32 or ord(char) == 127 for char in target)):
        return "/"
    return target


def login_page(target: str = "/", message: str = "") -> bytes:
    note = f'<p class="err">{html.escape(message)}</p>' if message else ""
    return (_PAGE.replace("@NOTE@", note).replace("@ACTION@", LOGIN_PATH)
            .replace("@NEXT@", html.escape(target, quote=True))).encode("utf-8")


def _cookie(headers) -> str:
    for part in headers.get("Cookie", "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == COOKIE:
            return value
    return ""


def _login(handler, gate: PreviewGate) -> None:
    length = handler.headers.get("Content-Length", "")
    if not length.isascii() or not length.isdigit() or int(length) > MAX_FORM:
        handler.close_connection = True
        handler._send(413, "text/plain; charset=utf-8", b"Anfrage zu gross.")
        return
    form = parse_qs(handler.rfile.read(int(length)).decode("utf-8", "replace"), keep_blank_values=True)
    if not gate.configured:
        handler._send(503, "text/plain; charset=utf-8", "Die Vorschau ist noch nicht eingerichtet.".encode())
        return
    password = form.get("password", [""])[0][:200]
    target = _safe_target(form.get("next", ["/"])[0])
    correct, wait = gate.check(handler._client(), password)
    if correct:
        secure = "; Secure" if handler._forwarded_scheme() == "https" else ""
        cookie = f"{COOKIE}={gate.make_cookie()}; Path=/; Max-Age={VALID_SECONDS}; HttpOnly; SameSite=Lax{secure}"
        handler._send(303, "text/plain; charset=utf-8", b"", {"Location": target, "Set-Cookie": cookie})
    elif wait:
        text = f"Zu viele falsche Passwörter. Neuer Versuch in {(wait + 59) // 60} Minuten."
        handler._send(429, "text/html; charset=utf-8", login_page(target, text), {"Retry-After": str(wait)})
    else:
        time.sleep(gate.delay)
        handler._send(401, "text/html; charset=utf-8", login_page(target, "Falsches Passwort."))


def allow(handler, gate: PreviewGate) -> bool:
    """True: die Anfrage darf weiter. False: sie ist schon beantwortet."""
    path = handler.path.split("?", 1)[0]
    if handler.command == "POST" and path == LOGIN_PATH:
        _login(handler, gate)
        return False
    if gate.cookie_ok(_cookie(handler.headers)):
        return True
    if handler.command == "POST":
        handler.close_connection = True  # ein Rumpf bleibt ungelesen
    if not gate.configured:
        handler._send(503, "text/plain; charset=utf-8", "Die Vorschau ist noch nicht eingerichtet.".encode())
    elif handler.command in ("GET", "HEAD") and "text/html" in handler.headers.get("Accept", ""):
        handler._send(401, "text/html; charset=utf-8", login_page(_safe_target(handler.path)))
    else:
        handler._send(401, "application/json; charset=utf-8", b'{"error": "login required"}')
    return False
