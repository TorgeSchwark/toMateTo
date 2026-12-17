"""Fremde Rechner rechnen mit: wer das Repo hat, kann `worker/tomateto_worker.py`
starten und dem Server seine Kerne leihen (Zuege der Computergegner in eigenen
Spielen, Analysen).

Ablauf: Der Worker meldet sich an (register) und bekommt ein Token. Der Betreiber
gibt ihn auf der Admin-Seite frei - vorher bekommt er keine Arbeit. Danach fragt
der Worker immer wieder nach Arbeit (poll, Long-Poll, nur ausgehende Verbindungen -
kein offener Port noetig), rechnet und schickt das Ergebnis zurueck (result).

Sicherheit: Nur freigegebene Worker, nur Arbeit ohne Nutzerdaten (Regeln, Zuege,
Stufe). Ein Zug eines Workers wird vom Server auf Legalitaet geprueft wie jeder
andere. Faellt ein Worker aus oder ist zu langsam, rechnet der Server selbst.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from pathlib import Path

POLL_SECONDS = 15.0          # laenger haelt der Server eine Anfrage nicht offen
ONLINE_SECONDS = 45          # so lange gilt ein Worker nach dem letzten Poll als da
MAX_PENDING = 20
MAX_WORKERS = 100
RESULT_BYTES = 200_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS workers (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    threads    INTEGER NOT NULL DEFAULT 1,
    approved   INTEGER NOT NULL DEFAULT 0,
    created    INTEGER NOT NULL,
    last_seen  INTEGER NOT NULL DEFAULT 0,
    jobs       INTEGER NOT NULL DEFAULT 0,
    failed     INTEGER NOT NULL DEFAULT 0,
    seconds    REAL NOT NULL DEFAULT 0
);
"""


def code_version(repo: Path) -> str:
    """Kurzer Hash der Quellen, die das Ergebnis eines Zugs bestimmen. Server und Worker
    muessen denselben haben - sonst rechnen sie nicht gleich."""
    digest = hashlib.sha1()
    for folder in ("nnue-chess/generalized/src", "variant_movegen/src"):
        base = Path(repo) / folder
        for path in sorted(base.rglob("*")) if base.is_dir() else []:
            if path.is_file() and path.suffix in (".cpp", ".h", ".hpp", ".cc"):
                digest.update(path.relative_to(repo).as_posix().encode())
                digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def file_sha(path: Path) -> str:
    digest = hashlib.sha1()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class Job:
    def __init__(self, kind: str, payload: dict):
        self.id = secrets.token_hex(8)
        self.kind, self.payload = kind, payload
        self.done = threading.Event()
        self.result: dict | None = None
        self.error = ""
        self.taken_by: int | None = None
        self.started = 0.0


class WorkerHub:
    def __init__(self, database, repo: Path, log=print):
        self.db = database
        self.repo = Path(repo)
        self.log = log
        self.enabled = True
        self._lock = threading.Condition()
        self._queue: list = []              # Jobs, die noch keiner hat
        self._jobs: dict = {}               # id -> Job (offene)
        self._online: dict = {}             # worker id -> {"seen", "slots", "busy", "code", "kinds"}
        self._code = ""
        with self.db.connect() as db:
            db.executescript(SCHEMA)

    # ------------------------------------------------------------ Anmeldung

    def code(self) -> str:
        if not self._code:
            self._code = code_version(self.repo)
        return self._code

    def register(self, name: object, threads: object) -> dict:
        from errors import ApiError
        name = " ".join(str(name or "").split())[:40] or "Worker"
        try:
            threads = max(1, min(256, int(threads)))
        except (TypeError, ValueError):
            threads = 1
        token = secrets.token_urlsafe(32)
        with self.db.transaction() as db:
            if db.execute("SELECT COUNT(*) FROM workers WHERE approved = 0").fetchone()[0] >= MAX_PENDING:
                raise ApiError(429, "Zu viele unbestätigte Worker. Bitte später noch einmal.")
            if db.execute("SELECT COUNT(*) FROM workers").fetchone()[0] >= MAX_WORKERS:
                raise ApiError(429, "Es sind schon genug Worker angemeldet.")
            db.execute("INSERT INTO workers (name, token_hash, threads, created) VALUES (?, ?, ?, ?)",
                       (name, hashlib.sha256(token.encode()).hexdigest(), threads, int(time.time())))
        return {"token": token, "approved": False}

    def _worker(self, token: str):
        if not token:
            return None
        with self.db.connect() as db:
            return db.execute("SELECT * FROM workers WHERE token_hash = ?",
                              (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()

    def known(self, token: str) -> bool:
        return self._worker(token) is not None

    # ------------------------------------------------------------ Arbeit holen und abgeben

    def poll(self, token: str, slots: object, code: object, kinds: object, busy: object = 0) -> dict:
        from errors import ApiError
        worker = self._worker(token)
        if worker is None:
            raise ApiError(401, "Unbekanntes Token.")
        try:
            slots = max(0, min(256, int(slots)))
            busy = max(0, int(busy))
        except (TypeError, ValueError):
            slots, busy = 1, 0
        kinds = [k for k in kinds if isinstance(k, str)][:8] if isinstance(kinds, list) else []
        now = time.time()
        with self.db.connect() as db:
            db.execute("UPDATE workers SET last_seen = ?, threads = ? WHERE id = ?",
                       (int(now), max(1, slots), worker["id"]))
        info = {"seen": now, "slots": slots, "busy": busy, "code": str(code or ""), "kinds": kinds}
        approved = bool(worker["approved"])
        if not (approved and self.enabled):
            with self._lock:
                self._online[worker["id"]] = info
            time.sleep(min(POLL_SECONDS, 5))
            return {"approved": approved, "enabled": self.enabled, "jobs": [], "code": self.code()}
        deadline = now + POLL_SECONDS
        with self._lock:
            self._online[worker["id"]] = info
            while True:
                free = slots - busy
                taken = []
                for job in list(self._queue):
                    if len(taken) >= free:
                        break
                    if job.kind in kinds and info["code"] == self.code():
                        self._queue.remove(job)
                        job.taken_by, job.started = worker["id"], time.time()
                        taken.append({"id": job.id, "kind": job.kind, "payload": job.payload})
                if taken or time.time() >= deadline or not self.enabled:
                    info["seen"] = time.time()
                    return {"approved": True, "enabled": self.enabled, "jobs": taken, "code": self.code()}
                self._lock.wait(timeout=min(1.0, deadline - time.time()))
                info["seen"] = time.time()

    def result(self, token: str, job_id: object, ok: object, result: object, error: object) -> dict:
        from errors import ApiError
        worker = self._worker(token)
        if worker is None:
            raise ApiError(401, "Unbekanntes Token.")
        with self._lock:
            job = self._jobs.get(job_id) if isinstance(job_id, str) else None
            if job is None or job.taken_by != worker["id"]:
                return {"ok": False}   # zu spaet (Zeit abgelaufen) oder fremd: ignorieren
            if ok is True and isinstance(result, dict):
                job.result = result
            else:
                job.error = str(error or "Fehler")[:200]
            took = time.time() - job.started
            job.done.set()
        with self.db.connect() as db:
            db.execute("UPDATE workers SET jobs = jobs + 1, failed = failed + ?, seconds = seconds + ? WHERE id = ?",
                       (0 if job.result is not None else 1, took, worker["id"]))
        return {"ok": True}

    # ------------------------------------------------------------ Server: Arbeit vergeben

    def capacity(self, kind: str) -> int:
        """Freie Plaetze bei freigegebenen, erreichbaren Workern, die `kind` koennen."""
        if not self.enabled:
            return 0
        now = time.time()
        with self.db.connect() as db:
            approved = {row["id"] for row in db.execute("SELECT id FROM workers WHERE approved = 1")}
        free = 0
        with self._lock:
            for worker_id, info in self._online.items():
                if (worker_id in approved and now - info["seen"] <= ONLINE_SECONDS and kind in info["kinds"]
                        and info["code"] == self.code()):
                    free += max(0, info["slots"] - info["busy"])
            queued = len(self._queue) + sum(1 for j in self._jobs.values() if j.taken_by is not None and not j.done.is_set())
        return max(0, free - queued)

    def run(self, kind: str, payload: dict, timeout: float) -> dict | None:
        """Ergebnis eines Workers oder None (kein freier Worker, zu langsam, Fehler):
        dann rechnet der Server selbst."""
        if self.capacity(kind) <= 0:
            return None
        job = Job(kind, payload)
        with self._lock:
            self._queue.append(job)
            self._jobs[job.id] = job
            self._lock.notify_all()
        try:
            job.done.wait(timeout)
        finally:
            with self._lock:
                self._jobs.pop(job.id, None)
                if job in self._queue:
                    self._queue.remove(job)
        if job.result is None:
            self.log(f"Worker-Job {kind} fehlgeschlagen ({job.error or 'Zeit abgelaufen'}) - rechne selbst")
            return None
        return job.result

    # ------------------------------------------------------------ Admin

    def listing(self) -> list:
        now = time.time()
        with self.db.connect() as db:
            rows = db.execute("SELECT * FROM workers ORDER BY approved, id").fetchall()
        with self._lock:
            online = dict(self._online)
        out = []
        for row in rows:
            info = online.get(row["id"])
            out.append({"id": row["id"], "name": row["name"], "approved": bool(row["approved"]), "threads": row["threads"],
                        "created": row["created"], "jobs": row["jobs"], "failed": row["failed"],
                        "seconds": round(row["seconds"]),
                        "online": bool(info and now - info["seen"] <= ONLINE_SECONDS),
                        "code_ok": bool(info and info["code"] == self.code()),
                        "busy": info["busy"] if info else 0})
        return out

    def approve(self, worker_id: int, approved: bool) -> None:
        with self.db.transaction() as db:
            db.execute("UPDATE workers SET approved = ? WHERE id = ?", (1 if approved else 0, worker_id))

    def delete(self, worker_id: int) -> None:
        with self.db.transaction() as db:
            db.execute("DELETE FROM workers WHERE id = ?", (worker_id,))
        with self._lock:
            self._online.pop(worker_id, None)

    def wake(self) -> None:
        with self._lock:
            self._lock.notify_all()
