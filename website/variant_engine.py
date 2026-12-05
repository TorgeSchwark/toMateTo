"""Der Computergegner fuer eigene Spiele.

Er ist die Suche aus nnue-chess/generalized (Programm vplay) mit dem
Fokus-Netz, das sagt, welche Zuege sich zuerst lohnen. Jedes neue Spiel ist
sofort spielbar: mit der Bewertung nach den Spielregeln. Die ist gemessen bei
gleicher Zeit staerker als das allgemeine Startnetz und rechnet doppelt so
schnell. Hat die Self-Play-Pipeline genau diese Regeln trainiert, nimmt er das
trainierte Netz - falls es besser ist als die Regel-Bewertung - und in jedem
Fall das trainierte Fokus-Netz.

Spielstufen (an messbaren Massstaeben geeicht, siehe generalized/README.md):
anfaenger, mittel und stark.

Installiert wird mit  python3 deploy_engine.py variants
  runtime/bin/vplay
  runtime/variant_nets/start/net.gnn, policy.pol           Startnetze
  runtime/variant_nets/<Regel-Hash>/net.gnn, policy.pol    trainierte Netze
  .../info.json   start: "hand" = vplay kann ohne Netz spielen (geprueft)
                  trainiert: "use_net" = das Netz ist besser als die Regeln
Dateien werden atomar ersetzt; die Website muss dafuer nicht neu starten.
"""

from __future__ import annotations

import os

import hashlib
import json
import subprocess
import queue
import threading
from pathlib import Path

from engine_pool import EngineError

NOT_INSTALLED = ("Der Computergegner für Custom Games ist noch nicht installiert "
                 "(python3 deploy_engine.py variants).")

# Schluessel wie in vplay (--level), dazu der Name auf der Website
LEVELS = {"anfaenger": "Anfänger", "mittel": "Mittel", "stark": "Stark"}


def history_text(moves: list) -> str:
    return f"history {len(moves)} " + " ".join(str(int(n)) for move in moves for n in move)


class Session:
    """Ein laufendes vplay --serve."""

    def __init__(self, command: list, rules: str, identity: tuple):
        self.identity = identity
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, text=True)
        except OSError as error:
            raise EngineError(f"Der Computergegner lässt sich nicht starten: {error}")
        self.answers: queue.Queue = queue.Queue()
        self.lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()
        self._send(rules)

    def _read(self) -> None:
        for line in self.process.stdout:
            self.answers.put(line)
        self.answers.put("")

    def _send(self, line: str) -> None:
        try:
            self.process.stdin.write(line + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError):
            raise EngineError("Der Computergegner ist abgestürzt (Code -1).")

    def alive(self) -> bool:
        return self.process.poll() is None

    def ask(self, line: str, timeout: float) -> dict:
        with self.lock:
            self._send(line)
            try:
                reply = self.answers.get(timeout=timeout)
            except queue.Empty:
                raise EngineError("Der Computer hat zu lange gerechnet.")
        try:
            answer = json.loads(reply)
        except ValueError:
            raise EngineError("Der Computergegner ist abgestürzt (Code -1).")
        if not answer.get("ok"):
            raise EngineError(f"Der Computergegner meldet: {answer.get('error', 'Fehler')}")
        return answer

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
DEFAULT_LEVEL = "mittel"
RULES_ONLY = "hand"  # vplay --net hand: Bewertung nach den Spielregeln, ohne Netz


def rules_key(protocol: str) -> str:
    """Derselbe Schluessel wie in der Pipeline: er haengt nur an den Zugregeln."""
    return hashlib.sha1(" ".join(protocol.split()).encode()).hexdigest()[:10]


class VariantEngine:
    def __init__(self, runtime: Path):
        self.binary = Path(runtime) / "bin" / "vplay"
        self.nets = Path(runtime) / "variant_nets"
        self._sessions: dict = {}          # Partie -> Session
        self._lock = threading.Lock()
        self.max_sessions = 3
        self.ponder_seconds = 0            # server.py schaltet es ein

    def _info(self, folder: str) -> dict:
        try:
            return json.loads((self.nets / folder / "info.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def net_for(self, protocol: str) -> tuple:
        """(Netzdatei oder RULES_ONLY, Beschreibung). Raises EngineError, wenn
        nichts installiert ist."""
        if not self.binary.exists():
            raise EngineError(NOT_INSTALLED)
        # nur, wenn das installierte vplay nachweislich ohne Netz spielen kann
        rules_only = self._info("start").get("hand") is True
        key = rules_key(protocol)
        trained = self.nets / key / "net.gnn"
        if trained.exists():
            info = self._info(key)
            rounds = int(info.get("rounds", 0) or 0)
            if rules_only and info.get("use_net") is False:
                return RULES_ONLY, {"trained": True, "rounds": rounds,
                                    "label": "Bewertung nach den Spielregeln, Zugauswahl trainiert "
                                             f"({rounds} Runden Self-Play in diesem Spiel)"}
            return trained, {"trained": True, "rounds": rounds,
                             "label": f"trainiertes Netz ({rounds} Runden Self-Play in diesem Spiel)"}
        start = self.nets / "start" / "net.gnn"
        if not start.exists():
            raise EngineError(NOT_INSTALLED)
        if rules_only:
            return RULES_ONLY, {"trained": False, "rounds": 0,
                                "label": "Untrainiert – Bewertung nach den Spielregeln"}
        return start, {"trained": False, "rounds": 0, "label": "Untrainiert – allgemeines Startnetz"}

    def training(self, protocol: str) -> dict:
        """Fuer Spielelisten: ist das Spiel trainiert, und gibt es Einblicke?"""
        folder = rules_key(protocol)
        info = self._info(folder) if (self.nets / folder / "net.gnn").exists() else None
        return {"trained": info is not None, "rounds": int(info.get("rounds", 0) or 0) if info else 0,
                "insights": (self.nets / folder / "insights.json").is_file()}

    def insights(self, protocol: str) -> dict | None:
        """Was beim Training herauskam (siehe generalized/src/insights.cpp)."""
        try:
            return json.loads((self.nets / rules_key(protocol) / "insights.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def policy_for(self, protocol: str) -> Path | None:
        """Das fuer dieses Spiel trainierte Fokus-Netz, sonst das allgemeine."""
        for folder in (rules_key(protocol), "start"):
            policy = self.nets / folder / "policy.pol"
            if policy.exists():
                return policy
        return None

    def think(self, protocol: str, moves: list, movetime_ms: int, level: str = "stark") -> dict:
        """moves: bisherige Zuege [von, nach, umwandlung, art]. Liefert move, score, depth, nodes."""
        if level not in LEVELS:
            raise EngineError(f"Unbekannte Spielstufe: {level}")
        net, info = self.net_for(protocol)
        answer = self.run(net, self.policy_for(protocol), protocol, moves, movetime_ms, level,
                          threads=self.search_threads())
        return {**answer, "engine": info}

    def _command(self, net, policy: Path | None, threads: int) -> list:
        command = [str(self.binary), "--net", str(net)]
        if threads > 1:
            command += ["--threads", str(threads)]
        if policy:
            command += ["--policy", str(policy)]
        return command

    # ---- Dauerlauf: ein Prozess je Partie, der seine Merktabelle behaelt und
    # weiterrechnet, solange der Mensch am Zug ist.

    def game_think(self, key, protocol: str, moves: list, movetime_ms: int, level: str) -> dict:
        """Wie think(), aber im Prozess dieser Partie."""
        if self._info("start").get("serve") is not True:
            return self.think(protocol, moves, movetime_ms, level)
        net, info = self.net_for(protocol)
        policy = self.policy_for(protocol)
        threads = self.search_threads()
        rules = " ".join(protocol.split())
        identity = (str(net), str(policy), rules, threads, self._stamp(self.binary), self._stamp(net))
        session = self._session(key, identity, self._command(net, policy, threads) + ["--serve"], rules)
        try:
            answer = session.ask(f"go {int(movetime_ms)} {level} {history_text(moves)}",
                                 movetime_ms / 1000.0 + 20.0)
        except EngineError:
            self.close_game(key)
            return self.think(protocol, moves, movetime_ms, level)
        # Weiterrechnen, waehrend der Mensch ueberlegt (nur die starke Stufe
        # nutzt die volle Merktabelle; die schwaecheren bleiben schwaecher).
        if self.ponder_seconds > 0 and level == "stark":
            try:
                session.ask(f"ponder {self.ponder_seconds} {history_text([*moves, answer['move']])}", 10.0)
            except EngineError:
                self.close_game(key)
        return {**answer, "engine": info}

    @staticmethod
    def _stamp(path) -> int:
        try:
            return os.stat(path).st_mtime_ns
        except OSError:
            return 0

    def _session(self, key, identity: tuple, command: list, rules: str) -> "Session":
        with self._lock:
            session = self._sessions.pop(key, None)
            if session and (session.identity != identity or not session.alive()):
                session.close()
                session = None
            if session is None:
                session = Session(command, rules, identity)
            self._sessions[key] = session  # zuletzt benutzt steht hinten
            while len(self._sessions) > self.max_sessions:
                oldest = next(iter(self._sessions))
                self._sessions.pop(oldest).close()
        return session

    def close_game(self, key) -> None:
        with self._lock:
            session = self._sessions.pop(key, None)
        if session:
            session.close()

    def close_all(self) -> None:
        with self._lock:
            sessions, self._sessions = list(self._sessions.values()), {}
        for session in sessions:
            session.close()

    def search_threads(self) -> int:
        """Kerne je Zug des Computers (nur, wenn das installierte vplay es kann)."""
        if self._info("start").get("threads") is not True:
            return 1
        try:
            wanted = int(os.environ.get("TOMATETO_SEARCH_THREADS") or 0)
        except ValueError:
            wanted = 0
        return max(1, min(64, wanted or min(8, (os.cpu_count() or 2) - 1)))

    # ---- Analyse und Engine-Duelle (vplay --analyse / --variety)

    def can_analyse(self) -> bool:
        """Kann das installierte vplay analysieren? (beim Installieren geprueft)"""
        return self.binary.exists() and self._info("start").get("analyse") is True

    def analyse(self, protocol: str, moves: list, movetime_ms: int, lines: int = 3) -> dict:
        """Die besten Zuege mit je 2 Folgezuegen: {"lines": [{"moves", "score",
        "depth"}], "engine": ...}. score aus Sicht der Seite am Zug."""
        if not self.can_analyse():
            raise EngineError("Die Analyse für Custom Games ist noch nicht installiert "
                              "(python3 deploy_engine.py variants).")
        net, info = self.net_for(protocol)
        answer = self.run(net, self.policy_for(protocol), protocol, moves, movetime_ms, "stark",
                          extra=("--analyse", str(int(lines))))
        return {**answer, "engine": info}

    def duel_move(self, protocol: str, moves: list, movetime_ms: int, level: str, rules_only: bool = False,
                  variety: int = 30) -> dict:
        """Ein Zug im Engine-Duell. rules_only: ohne das trainierte Netz, nur
        mit der Bewertung nach den Regeln. Die Stufe "stark" waehlt ab und zu
        einen Zug, der hoechstens `variety` Centibauern schlechter ist."""
        net, info = self.net_for(protocol)
        if rules_only:
            if self._info("start").get("hand") is not True:
                raise EngineError(NOT_INSTALLED)
            net = RULES_ONLY
        extra = ("--variety", str(int(variety))) if level == "stark" and self.can_analyse() else ()
        answer = self.run(net, self.policy_for(protocol), protocol, moves, movetime_ms, level, extra=extra)
        return {**answer, "engine": info}

    def run(self, net, policy: Path | None, protocol: str, moves: list, movetime_ms: int, level: str,
            threads: int = 1, extra: tuple = ()) -> dict:
        """Ein Aufruf von vplay mit genau diesen Netzen."""
        numbers = " ".join(str(int(n)) for move in moves for n in move)
        request = f"{' '.join(protocol.split())}\nhistory {len(moves)} {numbers}\n"
        command = [str(self.binary), "--net", str(net), "--movetime-ms", str(int(movetime_ms)), "--level", level]
        if threads > 1:
            command += ["--threads", str(threads)]
        if policy:
            command += ["--policy", str(policy)]
        command += list(extra)
        try:
            done = subprocess.run(command, input=request, capture_output=True, text=True,
                                  timeout=movetime_ms / 1000.0 + 20.0)
        except subprocess.TimeoutExpired:
            raise EngineError("Der Computer hat zu lange gerechnet.")
        except OSError as error:
            raise EngineError(f"Der Computergegner lässt sich nicht starten: {error}")
        try:
            answer = json.loads(done.stdout)
        except ValueError:
            raise EngineError(f"Der Computergegner ist abgestürzt (Code {done.returncode}).")
        if not answer.get("ok"):
            raise EngineError(f"Der Computergegner meldet: {answer.get('error', 'Fehler')}")
        return answer
