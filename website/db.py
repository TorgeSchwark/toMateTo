"""SQLite: Verbindungen, Schema und Ergaenzungen an aelteren Datenbanken.

Vorhandene Daten werden nie geloescht: neue Tabellen kommen per "CREATE TABLE
IF NOT EXISTS" dazu, neue Spalten per ALTER TABLE.
"""

from __future__ import annotations

import contextlib
import sqlite3
import threading
import weakref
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
-- Jede Seite fragt alle paar Sekunden nach offenen Anfragen: ohne Index wuerde
-- jedes Mal die ganze Tabelle durchsucht (alte Anfragen bleiben stehen)
CREATE INDEX IF NOT EXISTS invites_to ON invites (to_id, status);
CREATE INDEX IF NOT EXISTS invites_from ON invites (from_id, status);
CREATE INDEX IF NOT EXISTS invites_match ON invites (match_id);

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
CREATE INDEX IF NOT EXISTS matches_white ON matches (white_id, status);
CREATE INDEX IF NOT EXISTS matches_black ON matches (black_id, status);
CREATE INDEX IF NOT EXISTS matches_active ON matches (last_move) WHERE status = 'active';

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
CREATE INDEX IF NOT EXISTS engine_games_active ON engine_games (updated) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS engine_games_user ON engine_games (user_id, status);

-- Elo der Computerstufen, getrennt fuer Schach und eigene Spiele
CREATE TABLE IF NOT EXISTS engine_ratings (
    kind   TEXT NOT NULL,
    level  TEXT NOT NULL,
    rating REAL NOT NULL,
    games  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (kind, level)
);

-- Raetsel (Matt in 1 bis 3). Die Datei puzzles/*.json wird beim Start eingelesen
CREATE TABLE IF NOT EXISTS puzzles (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         TEXT NOT NULL UNIQUE,
    game        TEXT NOT NULL,
    definition  TEXT NOT NULL,
    start       TEXT NOT NULL,          -- Zuege von der Grundstellung bis zum Raetsel
    solution    TEXT NOT NULL,          -- Loeser, Verteidiger, Loeser ...
    mate_in     INTEGER NOT NULL,
    rating      REAL NOT NULL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    solved      INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS puzzle_players (
    user_id INTEGER PRIMARY KEY,
    rating  REAL NOT NULL DEFAULT 1000,
    solved  INTEGER NOT NULL DEFAULT 0,
    failed  INTEGER NOT NULL DEFAULT 0
);
-- dieselbe Wertung je Spiel: wer in 10x10 stark ist, ist es nicht automatisch in 6x6
CREATE TABLE IF NOT EXISTS puzzle_ratings (
    user_id INTEGER NOT NULL,
    game    TEXT NOT NULL,
    rating  REAL NOT NULL DEFAULT 1000,
    solved  INTEGER NOT NULL DEFAULT 0,
    failed  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, game)
);
-- Raetsel-Rush: ein Lauf = so viele Raetsel wie moeglich (3/5 Minuten oder Ueberleben)
CREATE TABLE IF NOT EXISTS puzzle_rush (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id   INTEGER NOT NULL,
    game      TEXT NOT NULL,
    mode      TEXT NOT NULL,                 -- rush3 | rush5 | survival
    status    TEXT NOT NULL DEFAULT 'open',  -- open | done
    reason    TEXT NOT NULL DEFAULT '',      -- time | strikes | left | idle | empty
    score     INTEGER NOT NULL DEFAULT 0,
    strikes   INTEGER NOT NULL DEFAULT 0,
    puzzle_id INTEGER,
    step      INTEGER NOT NULL DEFAULT 0,
    line      INTEGER NOT NULL DEFAULT 0,
    seen      TEXT NOT NULL DEFAULT '[]',
    started   INTEGER NOT NULL,
    ends      INTEGER NOT NULL DEFAULT 0,    -- 0 = keine Zeitgrenze
    touched   INTEGER NOT NULL DEFAULT 0,
    finished  INTEGER,
    day       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS puzzle_rush_user ON puzzle_rush (user_id, game, mode);
-- Mithelfen: Schluessel der Hilfsprogramme, Kopplungs-Codes, Protokoll der Einsendungen
CREATE TABLE IF NOT EXISTS contrib_keys (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL,
    token_hash     TEXT NOT NULL UNIQUE,
    name           TEXT NOT NULL,
    created        INTEGER NOT NULL,
    last_seen      INTEGER NOT NULL DEFAULT 0,
    verified_until INTEGER NOT NULL DEFAULT 0,
    revoked        INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS contrib_pairs (
    code        TEXT PRIMARY KEY,
    secret_hash TEXT NOT NULL,
    name        TEXT NOT NULL,
    expires     INTEGER NOT NULL,
    user_id     INTEGER,
    token       TEXT
);
CREATE TABLE IF NOT EXISTS contrib_items (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id  INTEGER NOT NULL,
    key_id   INTEGER,
    kind     TEXT NOT NULL,
    game     TEXT NOT NULL,
    accepted INTEGER NOT NULL DEFAULT 0,
    rejected INTEGER NOT NULL DEFAULT 0,
    created  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS puzzle_runs (
    user_id   INTEGER NOT NULL,
    puzzle_id INTEGER NOT NULL,
    status    TEXT NOT NULL DEFAULT 'open',   -- open | solved | failed
    step      INTEGER NOT NULL DEFAULT 0,
    hints     INTEGER NOT NULL DEFAULT 0,
    started   INTEGER NOT NULL,
    delta     INTEGER,
    PRIMARY KEY (user_id, puzzle_id)
);

-- Freunde: a_id hat angefragt, b_id muss zusagen
CREATE TABLE IF NOT EXISTS friendships (
    a_id    INTEGER NOT NULL,
    b_id    INTEGER NOT NULL,
    status  TEXT NOT NULL DEFAULT 'pending',   -- pending | accepted
    created INTEGER NOT NULL,
    PRIMARY KEY (a_id, b_id)
);
CREATE INDEX IF NOT EXISTS friendships_b ON friendships (b_id, status);

-- Nachrichten zwischen Freunden und Gegnern einer Partie
CREATE TABLE IF NOT EXISTS messages (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    from_id INTEGER NOT NULL,
    to_id   INTEGER NOT NULL,
    body    TEXT NOT NULL,
    created INTEGER NOT NULL,
    seen    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS messages_to ON messages (to_id, seen);
CREATE INDEX IF NOT EXISTS messages_pair ON messages (from_id, to_id);

-- Profil: Text, Farbschema und (optional) ein kleines Bild in einer Datei
CREATE TABLE IF NOT EXISTS profiles (
    user_id INTEGER PRIMARY KEY,
    bio     TEXT NOT NULL DEFAULT '',
    theme   TEXT NOT NULL DEFAULT '',
    avatar  INTEGER NOT NULL DEFAULT 0       -- Version des Bildes, 0 = keins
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
    # Raetsel: statt des gespeicherten letzten Zugs wurde ein anderes Matt gespielt (JSON-Zug)
    ("puzzle_runs", "alt", "TEXT"),
    # Raetsel: mate (Matt in n) oder material (Taktik, die Material gewinnt)
    ("puzzles", "kind", "TEXT NOT NULL DEFAULT 'mate'"),
    # weitere gleichwertige Loesungen (Liste von Zugfolgen, hoechstens 2 neben der Hauptloesung)
    ("puzzles", "alts", "TEXT NOT NULL DEFAULT '[]'"),
    # von einem Freiwilligen eingeschickt (Benutzer-Nr.) und ob die Regeln die Eindeutigkeit voll belegen
    ("puzzles", "contributor", "INTEGER"),
    ("puzzles", "checked", "INTEGER NOT NULL DEFAULT 0"),
    # Material-Raetsel: Motive (JSON-Liste: fork, skewer, pin ...); retired = nicht mehr
    # in den Raetsel-Dateien (z. B. ersetzte alte Material-Raetsel) - wird nicht mehr gestellt
    ("puzzles", "themes", "TEXT NOT NULL DEFAULT '[]'"),
    ("puzzles", "retired", "INTEGER NOT NULL DEFAULT 0"),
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
    # Partien gegen die Engine: Stufe (Schach), Wertung in Elo, ob sie zaehlt (Zug zurueck = nein)
    ("engine_games", "level", "TEXT NOT NULL DEFAULT ''"),
    ("engine_games", "rated", "INTEGER NOT NULL DEFAULT 1"),
    ("engine_games", "delta", "INTEGER"),
    # Fernschach: keine Zeitgrenze, der Gegner muss nicht online sein
    ("invites", "slow", "INTEGER NOT NULL DEFAULT 0"),
    ("matches", "slow", "INTEGER NOT NULL DEFAULT 0"),
    ("matches", "variant_id", "INTEGER"),
    ("invites", "friendly", "INTEGER NOT NULL DEFAULT 0"),   # Freundschaftsspiel: ohne Wertung
    ("matches", "friendly", "INTEGER NOT NULL DEFAULT 0"),
    # 960: gemischte Grundaufstellung (die Partie hat dann ihre eigene Regel-Kopie);
    # blind: beide sehen nur die eigenen Figuren und die Felder, die sie erreichen
    ("invites", "chess960", "INTEGER NOT NULL DEFAULT 0"),
    ("invites", "blind", "INTEGER NOT NULL DEFAULT 0"),
    ("matches", "chess960", "INTEGER NOT NULL DEFAULT 0"),
    ("matches", "blind", "INTEGER NOT NULL DEFAULT 0"),
    ("puzzle_runs", "game_delta", "INTEGER"),          # Aenderung der Raetsel-Elo dieses Spiels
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


# So viele Verbindungen bleiben offen. Eine neue Verbindung liest zuerst das ganze
# Schema ein - mit einer je Abfrage ging der groesste Teil der Rechenzeit dafuer
# drauf (Status-Anfrage: etwa acht Verbindungen).
KEEP_OPEN = 8


class _Connection(sqlite3.Connection):
    """Merkt sich ihre Abfragen: Vor der Wiederverwendung wird jede geschlossen,
    damit keine einen alten Stand festhaelt."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cursors = weakref.WeakSet()
        self.reusable = True

    def _track(self, cursor):
        self.cursors.add(cursor)
        return cursor

    def execute(self, sql, *args):
        if "=" in sql and sql.lstrip()[:6].upper() == "PRAGMA":
            self.reusable = False  # eine Einstellung gilt nur fuer diese Verbindung
        return self._track(super().execute(sql, *args))

    def executemany(self, sql, *args):
        return self._track(super().executemany(sql, *args))

    def executescript(self, script):
        self.reusable = False
        return self._track(super().executescript(script))


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._idle: list = []
        self._idle_lock = threading.Lock()
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            added = set()
            for table, column, kind in ADDED_COLUMNS:
                existing = [row["name"] for row in db.execute(f"PRAGMA table_info({table})")]
                if column not in existing:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
                    added.add((table, column))
            if ("puzzle_runs", "game_delta") in added:
                self._split_puzzle_ratings(db)
        self._forget_addresses()

    @staticmethod
    def _split_puzzle_ratings(db) -> None:
        """Einmalig beim Umstellen: die Raetsel-Elo je Spiel aus den bisherigen gewerteten
        Laeufen nachrechnen (Start 1000 plus die Aenderungen in diesem Spiel)."""
        db.execute("UPDATE puzzle_runs SET game_delta = delta WHERE delta IS NOT NULL")
        db.execute("INSERT OR IGNORE INTO puzzle_ratings (user_id, game, rating, solved, failed) "
                   "SELECT r.user_id, p.game, 1000 + SUM(r.delta), SUM(r.status = 'solved'), SUM(r.status = 'failed') "
                   "FROM puzzle_runs r JOIN puzzles p ON p.id = r.puzzle_id "
                   "WHERE r.status != 'open' AND r.delta IS NOT NULL GROUP BY r.user_id, p.game")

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
        db = sqlite3.connect(str(self.path), timeout=15.0, isolation_level=None, factory=_Connection,
                             check_same_thread=False)  # immer nur ein Thread zur selben Zeit
        db.row_factory = sqlite3.Row
        return db

    def _take(self) -> sqlite3.Connection:
        with self._idle_lock:
            if self._idle:
                return self._idle.pop()
        return self._open()

    def _give_back(self, db) -> None:
        """Aufraeumen und fuer die naechste Anfrage aufheben."""
        try:
            for cursor in list(db.cursors):
                cursor.close()
            if db.in_transaction:
                db.execute("ROLLBACK")
        except sqlite3.Error:
            db.reusable = False
        if db.reusable:
            with self._idle_lock:
                if len(self._idle) < KEEP_OPEN:
                    self._idle.append(db)
                    return
        db.close()

    @contextlib.contextmanager
    def connect(self):
        """Fuer Abfragen und einzelne Schreibbefehle (jeder sofort gespeichert)."""
        db = self._take()
        try:
            yield db
        finally:
            self._give_back(db)

    @contextlib.contextmanager
    def transaction(self):
        """Alles oder nichts, und immer nur ein Schreiber: damit lassen sich
        Grenzen ("hoechstens 3") und Wertungen ohne Wettlauf pruefen."""
        db = self._take()
        try:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
        finally:
            self._give_back(db)

    def scrub(self) -> None:
        """Nach dem Loeschen persoenlicher Daten: Das Write-Ahead-Log leeren. Offen
        gehaltene Verbindungen liessen die alten Seiten darin sonst stehen."""
        with self.connect() as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
