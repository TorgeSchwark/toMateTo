"""SQLite: Verbindungen, Schema und Ergaenzungen an aelteren Datenbanken.

Vorhandene Daten werden nie geloescht: neue Tabellen kommen per "CREATE TABLE
IF NOT EXISTS" dazu, neue Spalten per ALTER TABLE.
"""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

SCHEMA = """
-- Protokoll der Partien gegen die Engine
CREATE TABLE IF NOT EXISTS games (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          INTEGER NOT NULL,
    nickname    TEXT NOT NULL,
    human_color TEXT NOT NULL,
    result      TEXT NOT NULL,
    reason      TEXT NOT NULL,
    moves       TEXT NOT NULL,
    final_fen   TEXT NOT NULL,
    engine_id   TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL DEFAULT 'web'
);
-- verhindert doppelte Eintraege, wenn die alte games.csv erneut importiert wird
CREATE UNIQUE INDEX IF NOT EXISTS games_from_csv ON games (ts, nickname, moves) WHERE source = 'csv';

-- eigene Spiele aus dem Editor
CREATE TABLE IF NOT EXISTS variants (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    definition TEXT NOT NULL,
    created    INTEGER NOT NULL,
    builtin    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS users (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT NOT NULL,
    name_key  TEXT NOT NULL UNIQUE,   -- Name ohne Gross-/Kleinschreibung
    password  TEXT NOT NULL,          -- scrypt mit eigenem Salt, nie Klartext (Gaeste: leer)
    rating    INTEGER NOT NULL DEFAULT 1000,
    wins      INTEGER NOT NULL DEFAULT 0,
    losses    INTEGER NOT NULL DEFAULT 0,
    draws     INTEGER NOT NULL DEFAULT 0,
    created   INTEGER NOT NULL,
    last_seen INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,      -- nur der Hash des Cookies
    user_id    INTEGER NOT NULL,
    expires    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS invites (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    from_id    INTEGER NOT NULL,
    to_id      INTEGER NOT NULL,
    variant_id INTEGER,
    game_name  TEXT NOT NULL,
    definition TEXT NOT NULL,         -- Kopie: bleibt gueltig, auch wenn das Spiel geloescht wird
    standard   INTEGER NOT NULL,
    from_color TEXT NOT NULL,         -- w, b oder r (Zufall)
    status     TEXT NOT NULL DEFAULT 'pending',
    match_id   INTEGER,
    created    INTEGER NOT NULL
);

-- Partien zwischen zwei Konten
CREATE TABLE IF NOT EXISTS matches (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    white_id     INTEGER NOT NULL,
    black_id     INTEGER NOT NULL,
    game_name    TEXT NOT NULL,
    definition   TEXT NOT NULL,
    standard     INTEGER NOT NULL,
    history      TEXT NOT NULL DEFAULT '[]',
    positions    TEXT NOT NULL DEFAULT '[]',  -- fuer Stellungswiederholung (Standardschach)
    fen          TEXT NOT NULL DEFAULT '',
    turn         TEXT NOT NULL DEFAULT 'w',
    ply          INTEGER NOT NULL DEFAULT 0,
    version      INTEGER NOT NULL DEFAULT 0,  -- steigt bei jeder Aenderung
    status       TEXT NOT NULL DEFAULT 'active',  -- active, finished, aborted
    winner       TEXT NOT NULL DEFAULT '',        -- w, b oder '' (Remis/offen)
    reason       TEXT NOT NULL DEFAULT '',
    draw_offer   TEXT NOT NULL DEFAULT '',        -- Farbe, die Remis angeboten hat
    white_rating INTEGER,                         -- Elo vor der Wertung
    black_rating INTEGER,
    white_delta  INTEGER NOT NULL DEFAULT 0,      -- Schwarz bekommt das Gegenteil
    created      INTEGER NOT NULL,
    last_move    INTEGER NOT NULL
);

-- laufende und beendete Partien gegen die Engine (Platzbegrenzung)
CREATE TABLE IF NOT EXISTS engine_games (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    human_color TEXT NOT NULL,
    fens        TEXT NOT NULL,
    moves       TEXT NOT NULL DEFAULT '[]',
    ply         INTEGER NOT NULL DEFAULT 0,
    engine_id   TEXT NOT NULL DEFAULT '',
    engine_name TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'active',   -- active, finished, aborted, expired
    winner      TEXT NOT NULL DEFAULT '',
    reason      TEXT NOT NULL DEFAULT '',
    created     INTEGER NOT NULL,
    updated     INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Engine gegen Engine (nur fuer Konten mit diesem Recht, siehe duels.py)
CREATE TABLE IF NOT EXISTS duels (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id  INTEGER NOT NULL,
    game     TEXT NOT NULL DEFAULT '',      -- eigenes Spiel (Kopie der Regeln); leer = Schach
    title    TEXT NOT NULL,
    white    TEXT NOT NULL,                  -- wer spielt (JSON)
    black    TEXT NOT NULL,
    opening  TEXT NOT NULL DEFAULT '',
    book     TEXT NOT NULL DEFAULT '[]',     -- noch zu spielende Eroeffnungszuege
    moves    TEXT NOT NULL DEFAULT '[]',
    fens     TEXT NOT NULL DEFAULT '[]',     -- nur Schach
    ply      INTEGER NOT NULL DEFAULT 0,
    delay    INTEGER NOT NULL,               -- Pause zwischen zwei Zuegen (Sekunden)
    moved_at REAL NOT NULL,
    status   TEXT NOT NULL DEFAULT 'active', -- active, finished, aborted
    winner   TEXT NOT NULL DEFAULT '',
    reason   TEXT NOT NULL DEFAULT '',
    created  INTEGER NOT NULL
);

-- Bewertungen eigener Spiele (Regeln in ratings.py): je Konto und Spiel eine
CREATE TABLE IF NOT EXISTS variant_ratings (
    variant_id INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    stars      INTEGER NOT NULL CHECK (stars BETWEEN 1 AND 5),
    created    INTEGER NOT NULL,
    updated    INTEGER NOT NULL,
    PRIMARY KEY (variant_id, user_id)
);

-- Zeit auf der Seite (stats.py): nur Summen je Tag, nie je Person
CREATE TABLE IF NOT EXISTS usage_daily (
    day            TEXT PRIMARY KEY,
    seconds        INTEGER NOT NULL DEFAULT 0,
    member_seconds INTEGER NOT NULL DEFAULT 0,
    visits         INTEGER NOT NULL DEFAULT 0
);

-- Zaehler fuer /admin/stats (stats.py): nur Summen je Tag, ohne jeden Bezug zu Personen
CREATE TABLE IF NOT EXISTS usage_events (
    day   TEXT NOT NULL,
    kind  TEXT NOT NULL,
    name  TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, kind, name)
);

-- Warteliste fuer einen Platz gegen die Engine (waitlist.py)
CREATE TABLE IF NOT EXISTS waitlist (
    user_id     INTEGER PRIMARY KEY,
    request     TEXT NOT NULL,           -- JSON: was gespielt werden soll
    joined      REAL NOT NULL,
    seen        REAL NOT NULL,           -- zuletzt gefragt: wer wegbleibt, faellt heraus
    ready_until REAL                     -- gesetzt, sobald ein Platz fuer dieses Konto bereitsteht
);

-- Rueckmeldungen (feedback.py): anonym, nur Text, Art und Seite
CREATE TABLE IF NOT EXISTS feedback (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    ts   INTEGER NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    page TEXT NOT NULL DEFAULT ''
);
"""

# (Tabelle, Spalte, Typ) - fuer Datenbanken, die vor den Konten angelegt wurden
ADDED_COLUMNS = [
    ("variants", "owner_id", "INTEGER"),
    # Spiele der Grundausstattung: statt eines Namens steht "Original" da
    ("variants", "original", "INTEGER NOT NULL DEFAULT 0"),
    ("games", "user_id", "INTEGER"),
    # Partien gegen den Computer in eigenen Spielen; leer = Schachpartie
    ("engine_games", "variant", "TEXT NOT NULL DEFAULT ''"),
    # geloeschte Konten bleiben als leere Huelle (Partien anderer verweisen darauf)
    ("users", "deleted", "INTEGER NOT NULL DEFAULT 0"),
    ("users", "blocked", "INTEGER NOT NULL DEFAULT 0"),
    # auf der Admin-Seite vergeben: Engine-Duelle ansehen, Partien analysieren
    ("users", "can_duel", "INTEGER NOT NULL DEFAULT 0"),
    ("users", "can_analyse", "INTEGER NOT NULL DEFAULT 0"),
    # auf der Admin-Seite vergeben: mehr als 3 eigene Spiele
    ("users", "many_games", "INTEGER NOT NULL DEFAULT 0"),
    # Gaeste: nur ein Name, kein Passwort; sie werden nach einem Tag ohne Besuch geloescht
    ("users", "guest", "INTEGER NOT NULL DEFAULT 0"),
]

# Spalten der Tabelle users nach der Umstellung (ohne Adress-Fingerabdruck)
USER_COLUMNS = ("id", "name", "name_key", "password", "rating", "wins", "losses", "draws", "created", "last_seen",
                "deleted", "blocked", "can_duel", "can_analyse", "guest",
                "many_games")
USERS_REBUILT = """
CREATE TABLE users_new (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT NOT NULL,
    name_key  TEXT NOT NULL UNIQUE,
    password  TEXT NOT NULL,
    rating    INTEGER NOT NULL DEFAULT 1000,
    wins      INTEGER NOT NULL DEFAULT 0,
    losses    INTEGER NOT NULL DEFAULT 0,
    draws     INTEGER NOT NULL DEFAULT 0,
    created   INTEGER NOT NULL,
    last_seen INTEGER NOT NULL DEFAULT 0,
    deleted   INTEGER NOT NULL DEFAULT 0,
    blocked   INTEGER NOT NULL DEFAULT 0,
    can_duel  INTEGER NOT NULL DEFAULT 0,
    can_analyse INTEGER NOT NULL DEFAULT 0,
    many_games INTEGER NOT NULL DEFAULT 0,
    guest     INTEGER NOT NULL DEFAULT 0
)"""


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            for table, column, kind in ADDED_COLUMNS:
                existing = [row["name"] for row in db.execute(f"PRAGMA table_info({table})")]
                if column not in existing:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        self._forget_addresses()

    def _forget_addresses(self) -> None:
        """Aeltere Datenbanken haben noch die Spalte email_hash (ein Fingerabdruck
        der Adresse) und die Zeit je Konto (usage_users). Beides gibt es nicht
        mehr: Die Tabellen werden ohne sie neu aufgebaut, und die Datei wird
        danach neu geschrieben, damit auch in freien Seiten und im Write-Ahead-Log
        nichts davon uebrig bleibt."""
        with self.connect() as db:
            columns = [row["name"] for row in db.execute("PRAGMA table_info(users)")]
            has_usage = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'usage_users'").fetchone()
            if "email_hash" not in columns and not has_usage:
                return
            db.execute("PRAGMA secure_delete = ON")
            db.execute("BEGIN IMMEDIATE")
            try:
                if "email_hash" in columns:
                    db.execute("DROP TABLE IF EXISTS users_new")
                    db.execute(USERS_REBUILT)
                    names = ", ".join(USER_COLUMNS)
                    db.execute(f"INSERT INTO users_new ({names}) SELECT {names} FROM users")
                    db.execute("DROP TABLE users")
                    db.execute("ALTER TABLE users_new RENAME TO users")
                if has_usage:
                    db.execute("DROP TABLE usage_users")
                db.execute("DELETE FROM settings WHERE key IN ('mail_key_check', 'address_scrub')")
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            try:  # laeuft noch eine andere Version, kann das kurz gesperrt sein: dann beim naechsten Start
                db.execute("VACUUM")
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.OperationalError:
                pass

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(str(self.path), timeout=15.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    @contextlib.contextmanager
    def connect(self):
        """Fuer Abfragen und einzelne Schreibbefehle (jeder sofort gespeichert)."""
        db = self._open()
        try:
            yield db
        finally:
            db.close()

    @contextlib.contextmanager
    def transaction(self):
        """Alles oder nichts, und immer nur ein Schreiber: damit lassen sich
        Grenzen ("hoechstens 3") und Wertungen ohne Wettlauf pruefen."""
        db = self._open()
        try:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
        finally:
            db.close()
