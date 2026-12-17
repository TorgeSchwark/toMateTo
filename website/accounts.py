"""Konten, Gaeste und Anmeldung.

Es gibt zwei Wege hinein: ein Konto mit Name und Passwort, oder als Gast mit
nur einem Namen. E-Mail-Adressen gibt es nirgends - weder gespeichert noch als
Fingerabdruck. Passwoerter werden nur als scrypt-Hash mit eigenem Salt
gespeichert. Wer angemeldet ist, hat ein Cookie mit einem Zufallswert; in der
Datenbank steht nur dessen Hash.

Gaeste haben kein Passwort und gehen nach einem Tag ohne Besuch spurlos
verloren (cleanup_guests). Sie spielen ohne Wertung, geben keine Stimmen ab
und legen keine eigenen Spiele an - aus einem Gast laesst sich jederzeit ein
Konto machen (upgrade_guest), Name und Partien bleiben.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time

from db import Database
from errors import ApiError

SESSION_SECONDS = 30 * 24 * 3600
GUEST_SESSION_SECONDS = 3 * 24 * 3600
GUEST_IDLE_SECONDS = 24 * 3600  # so lange ohne Besuch, dann ist der Gast weg
MAX_GUESTS = 300
DELETED_NAME = "Gelöschtes Konto"
GUEST_NAME = "Gast"
ONLINE_SECONDS = 120
MIN_PASSWORD, MAX_PASSWORD = 8, 200
_NAME = re.compile(r"[\w .\-]+")  # \w: Buchstaben (auch Umlaute), Ziffern, _
_RESERVED_NAMES = {"admin", "administrator", "tomateto", "engine"}
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}


def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, dklen=32, maxmem=64 * 1024 * 1024, **_SCRYPT)


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    return f"scrypt${salt.hex()}${_scrypt(password, salt).hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt, digest = stored.split("$")
        return scheme == "scrypt" and hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)),
                                                          bytes.fromhex(digest))
    except ValueError:
        return False


# Wird geprueft, wenn es das Konto nicht gibt: so dauert die Antwort gleich lang.
_DUMMY_HASH = hash_password(secrets.token_hex(16))


def clean_name(value: object) -> str:
    if not isinstance(value, str):
        raise ApiError(400, "Bitte einen Namen angeben.")
    name = " ".join(value.split())
    if not 3 <= len(name) <= 20 or not _NAME.fullmatch(name) or not any(c.isalnum() for c in name):
        raise ApiError(400, "Name: 3 bis 20 Zeichen (Buchstaben, Ziffern, Leerzeichen, . - _).")
    if name.casefold() in _RESERVED_NAMES:
        raise ApiError(400, "Dieser Name ist reserviert.")
    return name


def check_new_password(value: object) -> str:
    if not isinstance(value, str) or not MIN_PASSWORD <= len(value) <= MAX_PASSWORD:
        raise ApiError(400, f"Das Passwort braucht {MIN_PASSWORD} bis {MAX_PASSWORD} Zeichen.")
    return value


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def public_user(row) -> dict:
    """Was andere von einem Konto sehen duerfen."""
    return {"id": row["id"], "name": row["name"], "rating": row["rating"], "wins": row["wins"],
            "losses": row["losses"], "draws": row["draws"], "guest": bool(row["guest"])}


class Accounts:
    def __init__(self, database: Database):
        self.db = database
        self.cleanup_guests()

    def register(self, name: object, password: object) -> int:
        name, password = clean_name(name), check_new_password(password)
        hashed = hash_password(password)
        now = int(time.time())
        try:
            with self.db.connect() as db:
                cursor = db.execute(
                    "INSERT INTO users (name, name_key, password, created, last_seen) VALUES (?, ?, ?, ?, ?)",
                    (name, name.casefold(), hashed, now, now))
                return cursor.lastrowid
        except sqlite3.IntegrityError:
            raise ApiError(409, "Dieser Name ist schon vergeben.")

    def create_guest(self, name: object) -> int:
        """Ein Gast: nur ein Name, kein Passwort."""
        name = clean_name(name)
        now = int(time.time())
        self.cleanup_guests()
        with self.db.transaction() as db:
            if db.execute("SELECT COUNT(*) FROM users WHERE guest = 1 AND deleted = 0").fetchone()[0] >= MAX_GUESTS:
                raise ApiError(503, "Gerade sind sehr viele Gäste da – bitte später noch einmal versuchen "
                                    "oder ein Konto anlegen.")
            try:
                return db.execute(
                    "INSERT INTO users (name, name_key, password, created, last_seen, guest) "
                    "VALUES (?, ?, '', ?, ?, 1)", (name, name.casefold(), now, now)).lastrowid
            except sqlite3.IntegrityError:
                raise ApiError(409, "Dieser Name ist schon vergeben.")

    def upgrade_guest(self, user_id: int, password: object) -> None:
        """Aus einem Gast wird ein Konto: gleicher Name, gleiche Partien."""
        password = check_new_password(password)
        hashed = hash_password(password)
        with self.db.transaction() as db:
            if db.execute("UPDATE users SET password = ?, guest = 0 WHERE id = ? AND guest = 1 AND deleted = 0",
                          (hashed, user_id)).rowcount != 1:
                raise ApiError(409, "Dieses Konto ist schon ein richtiges Konto.")

    def login(self, name: object, password: object) -> int:
        wrong = ApiError(401, "Name oder Passwort ist falsch.")
        if not isinstance(name, str) or not isinstance(password, str) or len(password) > MAX_PASSWORD:
            raise wrong
        key = " ".join(name.split()).casefold()
        with self.db.connect() as db:
            row = db.execute("SELECT id, password, blocked FROM users WHERE name_key = ? AND deleted = 0 AND guest = 0",
                             (key,)).fetchone()
        if not verify_password(password, row["password"] if row else _DUMMY_HASH) or not row:
            raise wrong
        if row["blocked"]:  # erst nach richtigem Passwort verraten
            raise ApiError(403, "Dieses Konto ist gesperrt. Bitte wende dich an den Betreiber der Seite.")
        return row["id"]

    def cleanup_guests(self, idle_seconds: int = GUEST_IDLE_SECONDS) -> int:
        """Loescht Gaeste, die lange nicht da waren, mit allem, was zu ihnen
        gehoert. Wer Partien gegen andere hatte, bleibt als leere Huelle
        ("Gast"), damit deren Verlauf lesbar bleibt."""
        limit = int(time.time()) - idle_seconds
        with self.db.connect() as db:
            old = [row["id"] for row in db.execute(
                "SELECT id FROM users WHERE guest = 1 AND deleted = 0 AND last_seen < ?", (limit,))]
        for user_id in old:
            self.remove_guest(user_id)
        return len(old)

    def remove_guest(self, user_id: int) -> None:
        """Ein Gast und alles, was zu ihm gehoert, ist weg."""
        with self.db.connect() as db:
            db.execute("PRAGMA secure_delete = ON")
        with self.db.transaction() as db:
            if db.execute("SELECT 1 FROM users WHERE id = ? AND guest = 1 AND deleted = 0", (user_id,)).fetchone() is None:
                return
            self._leave_everything(db, user_id, "account_deleted")
            db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM friendships WHERE a_id = ? OR b_id = ?", (user_id, user_id))
            db.execute("DELETE FROM messages WHERE from_id = ? OR to_id = ?", (user_id, user_id))
            db.execute("DELETE FROM profiles WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM puzzle_players WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM puzzle_runs WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM puzzle_rush WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM contrib_keys WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM duels WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM waitlist WHERE user_id = ?", (user_id,))
            db.execute("UPDATE games SET nickname = ?, user_id = NULL WHERE user_id = ?", (GUEST_NAME, user_id))
            db.execute("DELETE FROM engine_games WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM invites WHERE from_id = ? OR to_id = ?", (user_id, user_id))
            if db.execute("SELECT 1 FROM matches WHERE white_id = ? OR black_id = ? LIMIT 1",
                          (user_id, user_id)).fetchone():
                db.execute("UPDATE users SET name = ?, name_key = ?, password = 'deleted', rating = 1000, wins = 0, "
                           "losses = 0, draws = 0, last_seen = 0, deleted = 1 WHERE id = ?",
                           (GUEST_NAME, f"deleted:{user_id}", user_id))
            else:
                db.execute("DELETE FROM users WHERE id = ?", (user_id,))
        self.db.scrub()

    # ------------------------------------------------------------ Sitzungen

    def create_session(self, user_id: int, seconds: int = SESSION_SECONDS) -> str:
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.db.connect() as db:
            db.execute("DELETE FROM sessions WHERE expires < ?", (now,))
            db.execute("INSERT INTO sessions (token_hash, user_id, expires) VALUES (?, ?, ?)",
                       (_token_hash(token), user_id, now + seconds))
        return token

    def user_for_token(self, token: str) -> dict | None:
        if not token or len(token) > 100:
            return None
        now = int(time.time())
        with self.db.connect() as db:
            row = db.execute(
                "SELECT users.* FROM sessions JOIN users ON users.id = sessions.user_id "
                "WHERE token_hash = ? AND expires >= ? AND blocked = 0 AND deleted = 0",
                (_token_hash(token), now)).fetchone()
            if not row:
                return None
            if now - row["last_seen"] > 20:  # nicht bei jeder Anfrage schreiben
                db.execute("UPDATE users SET last_seen = ? WHERE id = ?", (now, row["id"]))
        user = dict(row)
        del user["password"]
        return user

    def logout(self, token: str) -> None:
        with self.db.connect() as db:
            db.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))

    def change_password(self, user_id: int, old: object, new: object, keep_token: str) -> None:
        new = check_new_password(new)
        with self.db.connect() as db:
            row = db.execute("SELECT password FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row["password"]:
            raise ApiError(409, "Ein Gast hat kein Passwort – lege erst ein Konto an.")
        if not isinstance(old, str) or len(old) > MAX_PASSWORD or not verify_password(old, row["password"]):
            raise ApiError(403, "Das bisherige Passwort ist falsch.")
        hashed = hash_password(new)
        with self.db.transaction() as db:
            db.execute("UPDATE users SET password = ? WHERE id = ?", (hashed, user_id))
            db.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                       (user_id, _token_hash(keep_token)))

    def reset_password(self, user_id: int) -> str:
        """Nur fuer den Admin (es gibt keine Passwort-Mail)."""
        temporary = secrets.token_urlsafe(9)
        hashed = hash_password(temporary)
        with self.db.transaction() as db:
            if db.execute("UPDATE users SET password = ? WHERE id = ?", (hashed, user_id)).rowcount != 1:
                raise ApiError(404, "Dieses Konto gibt es nicht.")
            db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        return temporary

    def password_matches(self, user_id: int, password: object) -> bool:
        if not isinstance(password, str) or len(password) > MAX_PASSWORD:
            return False
        with self.db.connect() as db:
            row = db.execute("SELECT password FROM users WHERE id = ?", (user_id,)).fetchone()
        return row is not None and bool(row["password"]) and verify_password(password, row["password"])

    # ------------------------------------------------------------ Sperren und Loeschen

    @staticmethod
    def _leave_everything(db, user_id: int, reason: str) -> None:
        """Abmelden und alles Laufende beenden (innerhalb einer Transaktion).
        Offene Partien gegeneinander werden ohne Wertung abgebrochen."""
        now = int(time.time())
        db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        db.execute("UPDATE invites SET status = 'cancelled' WHERE status = 'pending' AND (from_id = ? OR to_id = ?)",
                   (user_id, user_id))
        db.execute("UPDATE matches SET status = 'aborted', reason = ?, version = version + 1, last_move = ? "
                   "WHERE status = 'active' AND (white_id = ? OR black_id = ?)", (reason, now, user_id, user_id))
        db.execute("UPDATE engine_games SET status = 'aborted', reason = ?, updated = ? "
                   "WHERE status = 'active' AND user_id = ?", (reason, now, user_id))
        db.execute("UPDATE duels SET status = 'aborted', reason = ? WHERE status = 'active' AND user_id = ?",
                   (reason, user_id))

    def set_blocked(self, user_id: int, blocked: bool) -> None:
        """Nur fuer den Admin."""
        with self.db.transaction() as db:
            if db.execute("UPDATE users SET blocked = ? WHERE id = ? AND deleted = 0",
                          (int(blocked), user_id)).rowcount != 1:
                raise ApiError(404, "Dieses Konto gibt es nicht.")
            if blocked:
                self._leave_everything(db, user_id, "account_blocked")

    def set_features(self, user_id: int, duels: bool, analysis: bool, many_games: bool | None = None) -> None:
        """Nur fuer den Admin. Ohne Duell-Recht endet ein laufendes Duell."""
        with self.db.transaction() as db:
            if db.execute("UPDATE users SET can_duel = ?, can_analyse = ? WHERE id = ? AND deleted = 0",
                          (int(duels), int(analysis), user_id)).rowcount != 1:
                raise ApiError(404, "Dieses Konto gibt es nicht.")
            if many_games is not None:
                db.execute("UPDATE users SET many_games = ? WHERE id = ?", (int(many_games), user_id))
            if not duels:
                db.execute("UPDATE duels SET status = 'aborted', reason = 'abort' "
                           "WHERE status = 'active' AND user_id = ?", (user_id,))

    def delete(self, user_id: int, delete_games: bool) -> None:
        """Loescht, was zur Person gehoert. Uebrig bleibt eine leere Huelle
        ("Gelöschtes Konto"), damit die Partien anderer lesbar bleiben. Der
        Name ist danach wieder frei."""
        with self.db.connect() as db:
            db.execute("PRAGMA secure_delete = ON")
        with self.db.transaction() as db:
            if db.execute("SELECT 1 FROM users WHERE id = ? AND deleted = 0", (user_id,)).fetchone() is None:
                raise ApiError(404, "Dieses Konto gibt es nicht.")
            self._leave_everything(db, user_id, "account_deleted")
            db.execute("UPDATE users SET name = ?, name_key = ?, password = 'deleted', "
                       "rating = 1000, wins = 0, losses = 0, draws = 0, last_seen = 0, blocked = 0, deleted = 1, "
                       "can_duel = 0, can_analyse = 0, many_games = 0, guest = 0 WHERE id = ?",
                       (DELETED_NAME, f"deleted:{user_id}", user_id))
            db.execute("DELETE FROM friendships WHERE a_id = ? OR b_id = ?", (user_id, user_id))
            db.execute("DELETE FROM messages WHERE from_id = ? OR to_id = ?", (user_id, user_id))
            db.execute("DELETE FROM profiles WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM puzzle_players WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM puzzle_runs WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM puzzle_rush WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM contrib_keys WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM duels WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM waitlist WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM variant_ratings WHERE user_id = ?", (user_id,))
            db.execute("UPDATE games SET nickname = ?, user_id = NULL WHERE user_id = ?", (DELETED_NAME, user_id))
            if delete_games:
                db.execute("DELETE FROM variant_ratings WHERE variant_id IN "
                           "(SELECT id FROM variants WHERE owner_id = ? AND builtin = 0 AND original = 0)", (user_id,))
                db.execute("DELETE FROM variants WHERE owner_id = ? AND builtin = 0 AND original = 0", (user_id,))
        self.db.scrub()

    # ------------------------------------------------------------ Listen

    def players(self, except_id: int, limit: int = -1) -> list:
        """Alle anderen Konten, die staerksten zuerst (limit -1: alle). Die Lobby fragt
        alle paar Sekunden: nur die angezeigten Spalten laden."""
        with self.db.connect() as db:
            rows = db.execute("SELECT id, name, rating, wins, losses, draws, guest, last_seen FROM users "
                              "WHERE id != ? AND deleted = 0 AND blocked = 0 "
                              "ORDER BY rating DESC, name_key LIMIT ?", (except_id, limit)).fetchall()
        online_since = time.time() - ONLINE_SECONDS
        return [{**public_user(row), "online": row["last_seen"] >= online_since} for row in rows]

    def all_users(self) -> list:
        """Fuer die Admin-Seite."""
        with self.db.connect() as db:
            rows = db.execute("SELECT * FROM users WHERE deleted = 0 AND guest = 0 "
                              "ORDER BY rating DESC, name_key").fetchall()
        return [{**public_user(row), "blocked": bool(row["blocked"]), "can_duel": bool(row["can_duel"]),
                 "can_analyse": bool(row["can_analyse"]),
                 "many_games": bool(row["many_games"])} for row in rows]
