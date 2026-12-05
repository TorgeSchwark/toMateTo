"""Der Server soll nie ruhen.

Vorausrechnen: Denkt ein Mensch in einer Schachpartie gegen die Engine ueber
seinen Zug nach, rechnet die Engine in kurzen Abschnitten voraus. Die ersten
Abschnitte suchen in seiner Stellung - das fuellt die Suchtabelle fuer alle
Antworten und zeigt, welchen Zug die Engine erwartet. Danach sucht sie vor
allem in der Stellung nach diesem Zug. Zieht der Mensch so, hat die Antwort
einen grossen Vorsprung. (Gemessen mit der NNUE-Engine, 500 ms Antwortzeit:
bei richtig erratenem Zug im Schnitt etwa 3 Halbzuege tiefer, sonst etwa
gleich tief wie ohne Vorausrechnen.)

Training: In der uebrigen Zeit trainiert die Self-Play-Pipeline die eigenen
Spiele weiter. Sie laeuft mit SCHED_IDLE, bekommt also nur Rechenzeit, die
sonst niemand will, und wird angehalten, solange jemand auf eine Antwort
wartet.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from db import Database
from engine_games import ponder_key
from engine_pool import EnginePool
from movegen import Movegen, MovegenError

SLICE_MS = 500            # so lange dauert ein Abschnitt - und hoechstens so lange wartet eine Antwort
GUESS_SLICES = 2          # so viele Abschnitte in der Stellung des Menschen, bevor geraten wird
RECHECK_EVERY = 4         # danach schaut jeder vierte Abschnitt, ob die Erwartung noch gilt
PONDER_SECONDS = 120      # je Stellung; wer laenger nachdenkt, gewinnt kaum noch etwas
REFRESH_SECONDS = 0.5


class Waiting:
    """Eine Partie, in der gerade der Mensch am Zug ist."""

    def __init__(self, ply: int, fen: str, engine_id: str):
        self.ply, self.fen, self.engine_id = ply, fen, engine_id
        self.slices = 0
        self.expected = ""        # erwarteter Zug
        self.child = ""           # Stellung nach diesem Zug
        self.depth = 0
        self.running = False

    def seconds(self) -> float:
        return self.slices * SLICE_MS / 1000.0


class Ponderer:
    def __init__(self, database: Database, pool: EnginePool, movegen: Movegen, threads: int,
                 max_seconds: float = PONDER_SECONDS, slice_ms: int = SLICE_MS, log=print):
        self.db, self.pool, self.movegen, self.log = database, pool, movegen, log
        self.threads = max(1, threads)
        self.max_seconds = max_seconds
        self.slice_ms = slice_ms
        self._games: dict = {}            # game_id -> Waiting
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._refreshed = 0.0
        self._active = 0                  # Abschnitte, die gerade rechnen
        self.total_slices = 0
        self._workers: list = []
        self.enabled = True               # auf der Admin-Seite abschaltbar

    def start(self) -> None:
        for number in range(self.threads):
            worker = threading.Thread(target=self._work, name=f"ponder-{number}", daemon=True)
            self._workers.append(worker)
            worker.start()

    def stop(self) -> None:
        self._stop.set()
        for worker in self._workers:
            worker.join(timeout=self.slice_ms / 1000.0 + 5.0)

    # -------------------------------------------------------- welche Partien

    def _refresh_locked(self) -> None:
        if time.monotonic() - self._refreshed < REFRESH_SECONDS:
            return
        self._refreshed = time.monotonic()
        with self.db.connect() as db:
            rows = db.execute("SELECT id, human_color, fens, ply, engine_id FROM engine_games "
                              "WHERE status = 'active' AND variant = ''").fetchall()
        alive = set()
        for row in rows:
            alive.add(ponder_key(row["id"]))
            fen = json.loads(row["fens"])[-1]
            if fen.split()[1] != row["human_color"]:
                self._games.pop(row["id"], None)          # die Engine ist am Zug
                continue
            known = self._games.get(row["id"])
            if known is None or (known.ply, known.fen) != (row["ply"], fen):
                self._games[row["id"]] = Waiting(row["ply"], fen, row["engine_id"])
        for game_id in [g for g in self._games if ponder_key(g) not in alive]:
            del self._games[game_id]
        for key in self.pool.pinned_keys() - alive:       # Partie vorbei: Prozess freigeben
            self.pool.unpin(key)

    def _next(self):
        """Die Partie, die bisher am wenigsten bekommen hat - oder nichts, wenn
        gerade Antworten Vorrang haben."""
        with self._lock:
            if not self.enabled:
                self._games.clear()
                for key in self.pool.pinned_keys():
                    self.pool.unpin(key)
                return None
            self._refresh_locked()
            if self._active + self.pool.foreground_searches() >= self.threads:
                return None
            open_games = [(g.slices, game_id) for game_id, g in self._games.items()
                          if not g.running and g.seconds() < self.max_seconds]
            if not open_games:
                return None
            game_id = min(open_games)[1]
            state = self._games[game_id]
            state.running = True
            self._active += 1
            return game_id, state

    # -------------------------------------------------------------- rechnen

    def _slice(self, game_id: int, state: Waiting) -> None:
        after_guess = state.slices - GUESS_SLICES
        look = not state.child or after_guess < 0 or after_guess % RECHECK_EVERY == RECHECK_EVERY - 1
        answer = self.pool.ponder(ponder_key(game_id), state.fen if look else state.child, self.slice_ms,
                                  state.engine_id or None)
        state.slices += 1
        self.total_slices += 1
        if answer is None:
            return
        move, depth = answer
        state.depth = depth or state.depth
        if look and state.slices >= GUESS_SLICES and move != state.expected:
            try:
                after = self.movegen.position(state.fen, move)
            except MovegenError:
                return
            state.expected = move
            # keine Antwort vorzurechnen, wenn der erwartete Zug die Partie beendet
            state.child = after["fen"] if after.get("legal_uci") else ""

    def _work(self) -> None:
        while not self._stop.is_set():
            try:
                job = self._next()
                if job is None:
                    self._stop.wait(0.15)
                    continue
                try:
                    self._slice(*job)
                finally:
                    with self._lock:
                        job[1].running = False
                        self._active -= 1
            except Exception as error:  # der Hintergrund darf den Server nie mitreissen
                self.log(f"Vorausrechnen: {error!r}")
                self._stop.wait(2.0)

    def status(self) -> dict:
        with self._lock:
            games = [{"game": game_id, "seconds": round(g.seconds(), 1), "depth": g.depth,
                      "expected": g.expected} for game_id, g in sorted(self._games.items())]
        return {"threads": self.threads, "games": games, "slices": self.total_slices}


class IdleTrainer:
    """Haelt die Self-Play-Pipeline (--watch) am Laufen, solange nichts
    Wichtigeres zu tun ist."""

    def __init__(self, command: list, directory: Path, log_file: Path, busy, log=print):
        self.command, self.directory, self.log_file = command, Path(directory), Path(log_file)
        self.busy = busy                      # () -> True, wenn jemand auf eine Antwort wartet
        self.log = log
        self._process = None
        self._paused = False
        self._stop = threading.Event()
        self._thread = None
        self._restart_at = 0.0
        self._failures = 0
        self._lock = threading.Lock()
        self.enabled = True                   # auf der Admin-Seite abschaltbar

    def start(self) -> None:
        self._thread = threading.Thread(target=self._supervise, name="idle-trainer", daemon=True)
        self._thread.start()

    @staticmethod
    def _lowest_priority() -> None:
        """Im neuen Prozess: eigene Gruppe, Rechenzeit nur, wenn sie sonst
        niemand will."""
        os.setsid()
        try:
            os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))
        except (AttributeError, OSError):
            os.nice(19)

    def _launch(self) -> None:
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        with open(self.log_file, "ab") as out:
            self._process = subprocess.Popen(self.command, cwd=str(self.directory), stdin=subprocess.DEVNULL,
                                             stdout=out, stderr=subprocess.STDOUT,
                                             preexec_fn=self._lowest_priority)
        self._paused = False

    def _signal(self, number: int) -> bool:
        try:
            os.killpg(self._process.pid, number)       # die Pipeline samt ihrem laufenden Werkzeug
            return True
        except (OSError, AttributeError):
            return False

    def _supervise(self) -> None:
        while not self._stop.wait(0.2):
            try:
                with self._lock:
                    if self._stop.is_set():
                        break
                    self._step()
            except Exception as error:
                self.log(f"Leerlauf-Training: {error!r}")
                self._restart_at = time.monotonic() + 600

    def _step(self) -> None:
        if not self.enabled:
            if self._process is not None:     # ausgeschaltet: den Stand sichern lassen und beenden
                self._end_process()
                self._process = None
                self._failures, self._restart_at = 0, 0.0
            return
        if self._process is not None and self._process.poll() is not None:
            self._failures += 1
            wait = min(3600, 60 * self._failures)
            self.log(f"Leerlauf-Training beendet (Code {self._process.returncode}), neuer Versuch in {wait} s")
            self._process = None
            self._restart_at = time.monotonic() + wait
        if self._process is None:
            if time.monotonic() >= self._restart_at and not self.busy():
                self._launch()
            return
        wanted = bool(self.busy())
        if wanted != self._paused and self._signal(signal.SIGSTOP if wanted else signal.SIGCONT):
            self._paused = wanted

    def _end_process(self) -> None:
        if self._process is None or self._process.poll() is not None:
            return
        self._signal(signal.SIGCONT)
        self._signal(signal.SIGTERM)            # die Pipeline sichert den Stand und endet
        try:
            self._process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self._signal(signal.SIGKILL)
            self._process.wait(timeout=5)

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            self._end_process()

    def last_line(self) -> str:
        try:
            with open(self.log_file, "rb") as f:
                f.seek(max(0, f.seek(0, os.SEEK_END) - 2000))
                lines = [l.strip() for l in f.read().decode("utf-8", "replace").splitlines() if l.strip()]
            return lines[-1][:300] if lines else ""
        except OSError:
            return ""

    def status(self) -> dict:
        process = self._process
        running = process is not None and process.poll() is None
        return {"running": running, "paused": running and self._paused, "last": self.last_line()}


def pipeline_command(pipeline: Path, runtime: Path, threads: int, rounds: int) -> list:
    return [sys.executable, "-u", str(pipeline), "--watch", "--publish", "--runtime", str(runtime),
            "--threads", str(max(1, threads)), "--iterations", str(rounds), "--patience", "6"]


class Brain:
    """Beides zusammen; was ausgeschaltet ist, ist None."""

    def __init__(self, ponderer: Ponderer | None, trainer: IdleTrainer | None):
        self.ponderer, self.trainer = ponderer, trainer

    def start(self) -> None:
        for part in (self.ponderer, self.trainer):
            if part:
                part.start()

    def stop(self) -> None:
        for part in (self.trainer, self.ponderer):
            if part:
                part.stop()

    def status(self) -> dict:
        """Ausgeschaltete Teile erscheinen wie nicht vorhandene."""
        return {"pondering": self.ponderer.status() if self.ponderer and self.ponderer.enabled else None,
                "training": self.trainer.status() if self.trainer and self.trainer.enabled else None}
