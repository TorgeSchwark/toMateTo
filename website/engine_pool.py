"""Engine-Versionen verwalten und ohne Neustart der Website umschalten.

Jede Version ist ein eigenes Verzeichnis runtime/engines/<id>/ mit
engine.json, einem UCI-Programm und seinen Netzen. Ein veroeffentlichtes
Verzeichnis wird nie mehr veraendert. Welche Version neue Anfragen bedient,
steht in der Datei runtime/active, die atomar ersetzt wird.

Umschalten heisst: neue Version starten, Testzuege rechnen lassen, jeden Zug
pruefen - und erst dann auf sie wechseln. Bis dahin (und fuer immer, wenn sie
kaputt ist) bedient die alte Version weiter. Laufende Suchen werden nie
abgebrochen.
"""

from __future__ import annotations

import collections
import contextlib
import json
import os
import queue
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from movegen import START_FEN, Movegen, MovegenError

ENGINE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")

# Testpositionen fuer neue Versionen: Eroeffnung bis Endspiel (so wird jeder
# NNUE-Bucket mindestens einmal benutzt), Schwarz am Zug, Umwandlungen.
SMOKE_FENS = [
    START_FEN,
    "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
    "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 b - - 0 10",
    "r2q1rk1/pp3ppp/2n5/3p4/3P4/2N5/PP3PPP/R2Q1RK1 w - - 0 14",
    "2r3k1/pp3ppp/8/3p4/3P4/8/PP3PPP/2R3K1 w - - 0 25",
    "8/pp3k2/8/3p4/3P4/8/PP3K2/2R3r1 w - - 0 40",
    "n1n5/PPPk4/8/8/8/8/4Kppp/5N1N b - - 0 1",
    "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
    "8/8/8/4k3/8/8/8/3QK3 b - - 0 1",
    "8/8/8/4k3/8/8/4P3/4K3 w - - 0 1",
]


class EngineError(Exception):
    pass


class EngineBusy(EngineError):
    pass


@dataclass(frozen=True)
class EngineVersion:
    id: str
    directory: Path
    command: tuple
    name: str
    note: str
    type: str
    created: str
    arch: str

    @classmethod
    def load(cls, directory: Path, engine_id: str | None = None) -> EngineVersion:
        directory = Path(directory)
        try:
            data = json.loads((directory / "engine.json").read_text(encoding="utf-8"))
            command = data["command"]
            if not command or not all(isinstance(part, str) for part in command):
                raise ValueError("command must be a list of strings")
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise EngineError(f"{directory.name}: engine.json unbrauchbar ({error})")
        return cls(id=engine_id or directory.name, directory=directory, command=tuple(command),
                   name=str(data.get("name") or engine_id or directory.name), note=str(data.get("note") or ""),
                   type=str(data.get("type") or "uci"), created=str(data.get("created") or ""),
                   arch=str(data.get("arch") or ""))

    def argv(self) -> list:
        program = Path(self.command[0])
        if not program.is_absolute():
            program = self.directory / program
        return [str(program.resolve()), *self.command[1:]]

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "note": self.note, "type": self.type,
                "created": self.created, "arch": self.arch}


def list_versions(engines_dir: Path) -> dict:
    versions = {}
    if engines_dir.is_dir():
        for directory in engines_dir.iterdir():
            # Verzeichnisse mit fuehrendem Punkt sind halb fertige Deployments.
            if directory.is_dir() and ENGINE_ID.fullmatch(directory.name):
                try:
                    versions[directory.name] = EngineVersion.load(directory)
                except EngineError:
                    pass
    return versions


def read_active(runtime: Path) -> str | None:
    try:
        value = (runtime / "active").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value if ENGINE_ID.fullmatch(value) else None


def write_active(runtime: Path, engine_id: str) -> None:
    temporary = runtime / f".active.{os.getpid()}.{threading.get_ident()}.tmp"
    temporary.write_text(engine_id + "\n", encoding="utf-8")
    os.replace(temporary, runtime / "active")  # atomar: nie eine halbe Datei


class UciProcess:
    """Ein laufendes Engine-Programm. Immer nur von einem Thread benutzt."""

    def __init__(self, version: EngineVersion, start_timeout: float = 120.0):
        self.version = version
        try:
            self._process = subprocess.Popen(version.argv(), cwd=str(version.directory), stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                             errors="replace", bufsize=1)
        except OSError as error:
            raise EngineError(f"Engine {version.id} laesst sich nicht starten: {error}")
        self._lines: queue.Queue = queue.Queue()
        self._stderr: collections.deque = collections.deque(maxlen=10)
        self._error_reader = threading.Thread(target=self._read_stderr, daemon=True)
        self._error_reader.start()
        threading.Thread(target=self._read_stdout, daemon=True).start()
        try:
            self._send("uci")
            self._wait_for("uciok", start_timeout)
            self._send("isready")
            self._wait_for("readyok", start_timeout)
        except EngineError:
            self.close()
            raise

    def _read_stdout(self) -> None:
        try:
            for line in self._process.stdout:
                self._lines.put(line.strip())
        except (OSError, ValueError):
            pass
        self._lines.put(None)

    def _read_stderr(self) -> None:
        try:
            for line in self._process.stderr:
                self._stderr.append(line.strip()[:300])
        except (OSError, ValueError):
            pass

    def _failure(self, what: str) -> EngineError:
        self._error_reader.join(timeout=0.5)
        detail = " | ".join(line for line in self._stderr if line)
        return EngineError(f"Engine {self.version.id}: {what}" + (f" - {detail}" if detail else ""))

    def _send(self, line: str) -> None:
        try:
            self._process.stdin.write(line + "\n")
            self._process.stdin.flush()
        except (OSError, ValueError):
            raise self._failure("Prozess nimmt keine Befehle mehr an")

    def _wait_for(self, keyword: str, timeout: float) -> list:
        deadline = time.monotonic() + timeout
        seen = []
        while True:
            try:
                line = self._lines.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                raise self._failure(f"keine Antwort auf '{keyword}' nach {timeout:.0f} s")
            if line is None:
                raise self._failure("Prozess hat sich beendet")
            seen.append(line)
            if line.split(" ", 1)[0] == keyword:
                return seen

    def search(self, fen: str, movetime_ms: int) -> tuple:
        """(bester Zug, erreichte Tiefe oder None)"""
        self._send(f"position fen {fen}")
        self._send(f"go movetime {movetime_ms}")
        lines = self._wait_for("bestmove", movetime_ms / 1000.0 + 20.0)
        depth = None
        for line in lines:
            words = line.split()
            if words and words[0] == "info" and "depth" in words[:-1]:
                value = words[words.index("depth") + 1]
                if value.isdigit():
                    depth = int(value)
        answer = lines[-1].split()
        if len(answer) < 2:
            raise self._failure("leere bestmove-Antwort")
        return answer[1], depth

    def analyse(self, fen: str, movetime_ms: int, lines: int) -> list:
        """Befehl "analyse" (engine_adapters/uci_common.hpp): die besten Zuege
        mit Folgezuegen, beste zuerst. score aus Sicht der Seite am Zug, bei
        mate: Matt in so vielen Zuegen."""
        self._send(f"position fen {fen}")
        self._send(f"analyse movetime {movetime_ms} lines {lines}")
        found = []
        for line in self._wait_for("analysisdone", movetime_ms / 1000.0 + 20.0):
            words = line.split()
            if "analysis not supported" in line:
                raise self._failure("kann keine Analyse")
            if words[:2] != ["info", "multipv"]:
                continue
            try:
                score_at = words.index("score")
                found.append({"depth": int(words[words.index("depth") + 1]), "mate": words[score_at + 1] == "mate",
                              "score": int(words[score_at + 2]), "moves": words[words.index("pv") + 1:][:3]})
            except (ValueError, IndexError):
                raise self._failure(f"unverstaendliche Analysezeile: {line[:120]}")
        return found

    def alive(self) -> bool:
        return self._process.poll() is None

    def close(self) -> None:
        if self._process.poll() is None:
            try:
                self._process.stdin.write("quit\n")
                self._process.stdin.flush()
                self._process.wait(timeout=1.0)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                self._process.kill()
        try:
            self._process.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            pass
        for stream in (self._process.stdin, self._process.stdout, self._process.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass


def verify_engine(process: UciProcess, movegen: Movegen, movetime_ms: int = 60) -> None:
    for fen in SMOKE_FENS:
        move, _ = process.search(fen, movetime_ms)
        try:
            movegen.position(fen, move)
        except MovegenError:
            raise EngineError(f"Engine {process.version.id}: illegaler Testzug '{move}' in Stellung '{fen}'")


class EnginePool:
    """Haelt die Engine-Prozesse. Hoechstens `max_searches` Suchen laufen
    gleichzeitig; ein zusaetzlicher Prozess ist erlaubt, damit nach einem
    Umschalten nicht sofort wieder neu gestartet werden muss."""

    def __init__(self, runtime: Path, movegen: Movegen, max_searches: int = 2, poll_seconds: float = 1.0,
                 queue_timeout: float = 60.0, log=print):
        self.runtime = Path(runtime)
        self.engines_dir = self.runtime / "engines"
        self.movegen = movegen
        self.poll_seconds = poll_seconds
        self.queue_timeout = queue_timeout
        self.log = log
        self.max_processes = max(1, max_searches) + 1
        self._slots = threading.BoundedSemaphore(max(1, max_searches))
        self._lock = threading.Lock()          # schuetzt die folgenden Felder
        self._ready: EngineVersion | None = None
        self._verified: dict = {}              # id -> Version, in diesem Lauf geprueft
        self._idle: list = []                  # aelteste zuerst
        self._running = 0                      # vorhandene Prozesse (frei + rechnend)
        self._errors: dict = {}                # id -> letzte Fehlermeldung
        self._switch_lock = threading.Lock()   # nur ein Umschalten gleichzeitig
        self._failed_request = None            # nicht in einer Schleife wiederholen
        self._stop = threading.Event()
        # Vorausrechnen: je Partie ein eigener Prozess, dessen Suchtabelle
        # zwischen Vorausrechnen und Antwort erhalten bleibt (siehe brain.py).
        self._pinned: dict = {}                # Schluessel -> ruhender Prozess
        self._pin_busy: set = set()            # gerade in Benutzung
        self._pin_dropped: set = set()         # nach der Benutzung freigeben
        self._pin_wanted: set = set()          # eine Antwort wartet darauf
        self._pin_free = threading.Condition(self._lock)
        self._foreground = 0                   # Suchen, auf deren Antwort jemand wartet

    # ------------------------------------------------------------ Umschalten

    def start(self) -> None:
        self.engines_dir.mkdir(parents=True, exist_ok=True)
        self.sync()
        threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self) -> None:
        while not self._stop.wait(self.poll_seconds):
            try:
                self.sync()
            except Exception as error:  # der Waechter darf nie sterben
                self.log(f"engine watcher: {error!r}")

    def sync(self) -> None:
        """Gleicht die bediente Version mit runtime/active ab."""
        wanted = read_active(self.runtime)
        if wanted and (self._ready is None or self._ready.id != wanted):
            try:
                stamp = (wanted, (self.runtime / "active").stat().st_mtime_ns)
            except OSError:
                return
            if stamp != self._failed_request and not self._activate(wanted):
                self._failed_request = stamp
        if self._ready is None:
            # Nichts Funktionierendes aktiv: die neueste brauchbare Version.
            versions = sorted(list_versions(self.engines_dir).values(), key=lambda v: (v.created, v.id),
                              reverse=True)
            for version in versions:
                if version.id not in self._errors and self._activate(version.id):
                    break

    def _activate(self, engine_id: str) -> bool:
        with self._switch_lock:
            if self._ready is not None and self._ready.id == engine_id:
                return True
            try:
                version = EngineVersion.load(self.engines_dir / engine_id)
                process = UciProcess(version)
                try:
                    verify_engine(process, self.movegen)
                except Exception:
                    process.close()
                    raise
            except Exception as error:
                with self._lock:
                    self._errors[engine_id] = str(error)
                self.log(f"Version {engine_id} NICHT aktiviert: {error}")
                return False
            with self._lock:
                self._verified[engine_id] = version
                self._ready = version
                self._errors.pop(engine_id, None)
                # Freie Prozesse alter Versionen geben ihren Speicher sofort
                # frei (bei Bedarf werden sie neu gestartet).
                retired = [p for p in self._idle if p.version.id != engine_id]
                self._idle = [p for p in self._idle if p.version.id == engine_id]
                self._running -= len(retired)
                self._running += 1
                self._idle.append(process)
                retired += self._trim_locked()
            for old in retired:
                old.close()
            self.log(f"Version {engine_id} ist jetzt aktiv")
            return True

    def activate_now(self, engine_id: str) -> tuple:
        """Fuer die Admin-Seite: (Erfolg, Fehlermeldung)."""
        if engine_id not in list_versions(self.engines_dir):
            return False, "unbekannte Version"
        previous = self._ready.id if self._ready else None
        with self._lock:
            self._errors.pop(engine_id, None)
        self._failed_request = None
        write_active(self.runtime, engine_id)
        if self._activate(engine_id):
            return True, ""
        if previous and read_active(self.runtime) == engine_id:
            write_active(self.runtime, previous)  # auch ein Neustart nimmt die gute
        return False, self._errors.get(engine_id, "Aktivierung fehlgeschlagen")

    # ------------------------------------------------------------ Prozesse

    def _trim_locked(self) -> list:
        retired = []
        while self._running > self.max_processes and self._idle:
            retired.append(self._idle.pop(0))
            self._running -= 1
        return retired

    def _checkout(self, version: EngineVersion, fresh: bool) -> UciProcess:
        retired = []
        found = None
        with self._lock:
            if not fresh:
                for index in range(len(self._idle) - 1, -1, -1):
                    if self._idle[index].version.id != version.id:
                        continue
                    process = self._idle.pop(index)
                    if process.alive():
                        found = process
                        break
                    self._running -= 1
                    retired.append(process)
            if found is None:
                self._running += 1
                retired += self._trim_locked()
        for old in retired:
            old.close()
        if found is not None:
            return found
        try:
            return UciProcess(version)
        except Exception:
            with self._lock:
                self._running -= 1
            raise

    def _checkin(self, process: UciProcess) -> None:
        with self._lock:
            if process.alive():
                self._idle.append(process)
                retired = self._trim_locked()
            else:
                self._running -= 1
                retired = [process]
        for old in retired:
            old.close()

    def _discard(self, process: UciProcess) -> None:
        process.close()
        with self._lock:
            self._running -= 1

    # ------------------------------------------------------------ Suchen

    def _acquire_slot(self, patient: bool) -> None:
        """patient=False (Engine-Duelle): nur ein sofort freier Platz - so
        warten Menschen nie auf ein Duell."""
        got = self._slots.acquire(timeout=self.queue_timeout) if patient else self._slots.acquire(blocking=False)
        if not got:
            raise EngineBusy("Die Engine ist ausgelastet - bitte gleich noch einmal versuchen.")

    @contextlib.contextmanager
    def search_slot(self, patient: bool = True):
        """Ein Rechenplatz fuer eine Suche ausserhalb des Pools (Computer in
        eigenen Spielen): alle Computergegner teilen sich dieselbe Grenze."""
        self._acquire_slot(patient)
        try:
            with self._counted():
                yield
        finally:
            self._slots.release()

    @contextlib.contextmanager
    def _counted(self):
        with self._lock:
            self._foreground += 1
        try:
            yield
        finally:
            with self._lock:
                self._foreground -= 1

    def foreground_searches(self) -> int:
        """So viele Suchen laufen gerade, auf deren Antwort jemand wartet.
        Hintergrundarbeit tritt dafuer zurueck."""
        with self._lock:
            return self._foreground

    # ---------------------------------------------- Vorausrechnen (brain.py)

    def _take_pinned(self, key: str, version: EngineVersion, wait: float = 5.0) -> UciProcess:
        """Der Prozess der Partie `key`, sonst ein neuer. Er gilt als benutzt,
        bis _return_pinned() oder _drop_busy() ihn wieder freigeben."""
        with self._pin_free:
            if not self._pin_free.wait_for(lambda: key not in self._pin_busy, timeout=wait):
                raise EngineBusy("Der Prozess der Partie ist noch beschaeftigt.")
            self._pin_busy.add(key)
            self._pin_dropped.discard(key)
            process = self._pinned.pop(key, None)
        try:
            if process is not None and (not process.alive() or process.version.id != version.id):
                self._discard(process)
                process = None
            return process or self._checkout(version, False)
        except BaseException:
            self._drop_busy(key)
            raise

    def _return_pinned(self, key: str, process: UciProcess) -> None:
        with self._pin_free:
            self._pin_busy.discard(key)
            keep = key not in self._pin_dropped and process.alive() and not self._stop.is_set()
            self._pin_dropped.discard(key)
            if keep:
                self._pinned[key] = process
            self._pin_free.notify_all()
        if not keep:
            self._checkin(process)

    def _drop_busy(self, key: str) -> None:
        with self._pin_free:
            self._pin_busy.discard(key)
            self._pin_dropped.discard(key)
            self._pin_free.notify_all()

    def unpin(self, key: str) -> None:
        """Die Partie ist vorbei: ihr Prozess darf wieder fuer andere rechnen."""
        with self._lock:
            if key in self._pin_busy:
                self._pin_dropped.add(key)
                return
            process = self._pinned.pop(key, None)
        if process is not None:
            self._checkin(process)

    def pinned_keys(self) -> set:
        with self._lock:
            return set(self._pinned) | set(self._pin_busy)

    def ponder(self, key: str, fen: str, movetime_ms: int, engine_id: str | None = None) -> tuple | None:
        """Ein kurzer Abschnitt Vorausrechnen im Prozess der Partie. Liefert
        (bester Zug, Tiefe) oder None. Belegt keinen Rechenplatz der Antworten."""
        with self._lock:
            version = (self._verified.get(engine_id) if engine_id else None) or self._ready
            if key in self._pin_wanted or key in self._pin_busy:
                return None                    # die Antwort hat Vorrang
        if version is None:
            return None
        try:
            process = self._take_pinned(key, version, wait=0.5)
        except EngineBusy:
            return None
        except EngineError as error:
            self.log(f"Vorausrechnen nicht moeglich: {error}")
            return None
        try:
            answer = process.search(fen, movetime_ms)
        except EngineError as error:
            self.log(f"Vorausrechnen mit {version.id} fehlgeschlagen: {error}")
            self._discard(process)
            self._drop_busy(key)
            return None
        except BaseException:
            self._discard(process)
            self._drop_busy(key)
            raise
        self._return_pinned(key, process)
        return answer

    # ------------------------------------------------------------ Antworten

    def ensure_verified(self, engine_id: str) -> EngineVersion:
        """Eine installierte Version geprueft bereithalten, auch wenn sie nicht
        die aktive ist (Engine-Duelle). Die aktive bleibt unveraendert."""
        with self._lock:
            version = self._verified.get(engine_id)
        if version is not None:
            return version
        with self._switch_lock:
            with self._lock:
                version = self._verified.get(engine_id)
            if version is not None:
                return version
            versions = list_versions(self.engines_dir)
            if engine_id not in versions:
                raise EngineError(f"Die Engine {engine_id} gibt es nicht.")
            version = versions[engine_id]
            process = UciProcess(version)
            try:
                verify_engine(process, self.movegen)
            except Exception:
                process.close()
                raise
            with self._lock:
                self._verified[engine_id] = version
                self._running += 1
                self._idle.append(process)
                retired = self._trim_locked()
        for old in retired:
            old.close()
        return version

    def best_move(self, fen: str, movetime_ms: int, engine_id: str | None = None, key: str | None = None,
                  patient: bool = True) -> dict:
        """Rechnet einen Zug. Mit engine_id bleibt eine Partie bei ihrer
        Version, auch wenn inzwischen umgeschaltet wurde. Mit key rechnet der
        Prozess, in dem fuer diese Partie vorausgerechnet wurde. Stuerzt die
        Engine ab, wird mit einem frischen Prozess und zuletzt mit der aktiven
        Version wiederholt."""
        self._acquire_slot(patient)
        try:
            with self._counted():
                if key is not None:
                    with self._lock:
                        self._pin_wanted.add(key)
                try:
                    return self._best_move(fen, movetime_ms, engine_id, key)
                finally:
                    if key is not None:
                        with self._lock:
                            self._pin_wanted.discard(key)
        finally:
            self._slots.release()

    def _best_move(self, fen: str, movetime_ms: int, engine_id: str | None, key: str | None) -> dict:
        with self._lock:
            ready = self._ready
            pinned = self._verified.get(engine_id) if engine_id else None
            use_pin = key is not None and (key in self._pinned or key in self._pin_busy)
        first = pinned or ready
        if first is None:
            raise EngineError("Zurzeit ist keine funktionierende Engine-Version vorhanden.")
        attempts = [(first, False), (first, True)]
        if ready is not None and ready.id != first.id:
            attempts.append((ready, False))
        last_error: Exception = EngineError("unbekannter Fehler")
        for number, (version, fresh) in enumerate(attempts):
            process = None
            from_pin = use_pin and number == 0
            try:
                process = self._take_pinned(key, version) if from_pin else self._checkout(version, fresh)
                move, depth = process.search(fen, movetime_ms)
                state = self.movegen.position(fen, move)  # prueft den Zug
            except (EngineError, MovegenError) as error:
                last_error = error
                self.log(f"Suche mit {version.id} fehlgeschlagen: {error}")
                if process is not None:
                    self._discard(process)
                    if from_pin:
                        self._drop_busy(key)
                continue
            except BaseException:
                if process is not None:
                    self._discard(process)
                    if from_pin:
                        self._drop_busy(key)
                raise
            if from_pin:
                self._return_pinned(key, process)
            else:
                self._checkin(process)
            return {"state": state, "move": move, "depth": depth, "engine_id": version.id,
                    "engine_name": version.name}
        raise EngineError(str(last_error))

    # ------------------------------------------------------------ Auskunft

    def ready_info(self) -> dict | None:
        ready = self._ready
        return ready.public() if ready else None

    def status(self) -> dict:
        versions = list_versions(self.engines_dir)
        with self._lock:
            ready_id = self._ready.id if self._ready else None
            rows = [{**v.public(), "active": v.id == ready_id, "verified": v.id in self._verified,
                     "error": self._errors.get(v.id, "")} for v in versions.values()]
            processes = self._running
        rows.sort(key=lambda row: (row["created"], row["id"]), reverse=True)
        return {"ready": ready_id, "wanted": read_active(self.runtime), "versions": rows, "processes": processes}

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            idle, self._idle = self._idle + list(self._pinned.values()), []
            self._pinned = {}
            self._running -= len(idle)
        for process in idle:
            process.close()
