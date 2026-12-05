#!/usr/bin/env python3
"""Auf dem Laptop (in WSL): holt die Top-3-Spiele vom Raspberry Pi, trainiert
sie ueber Nacht und bringt die Netze zurueck auf den Pi.

    bash website/deploy/train_top3.sh pi@raspberrypi.local            (8 Stunden)
    bash website/deploy/train_top3.sh pi@192.168.1.20 --hours 6
    bash website/deploy/train_top3.sh --status                        (Stand ansehen)

Ablauf
  1. SSH-Verbindung aufbauen (ein Passwort muss man hoechstens einmal tippen,
     die Verbindung bleibt dann offen).
  2. Top 3 holen: export_top.py auf dem Pi. Uebertragen werden nur die Regeln
     (mit Spiel- und Figurennamen) - keine Konten, Stimmen oder Partien.
  3. Hat der Pi eines der Spiele schon weiter trainiert, wird von dort
     weitergemacht.
  4. Die drei Spiele bekommen abwechselnd je eine Runde - wird frueh
     abgebrochen, haben alle etwas davon. Nach jeder Runde gehen die Netze auf
     den Pi und sind dort sofort auf der Website spielbar.
  5. Eine Runde beginnt nur, wenn sie voraussichtlich noch in die Zeit passt.

Abbrechen mit Strg+C; derselbe Aufruf macht weiter. Es geht nichts verloren,
auch wenn der Pi zwischendurch nicht erreichbar ist.
Fortschritt: auf dem Bildschirm und in nnue-chess/generalized/transfer/status.txt
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

# TOMATETO_REPO: wenn dieses Skript aus einer Website-Version unter
# runtime/releases/ laeuft, liegt der Projektordner woanders (wie config.py).
REPOSITORY = Path(os.environ.get("TOMATETO_REPO") or Path(__file__).resolve().parents[2]).resolve()
GENERALIZED = REPOSITORY / "nnue-chess" / "generalized"
sys.path.insert(0, str(GENERALIZED))

import pipeline  # noqa: E402

RULES = re.compile(r"variant(?: (?:type|start|extend|-?\d{1,3}))+")  # "extend": erweiterte Regeln
EXPORT_FORMAT = 1


class TransferError(Exception):
    pass


def now() -> str:
    return datetime.datetime.now().strftime("%H:%M:%S")


def say(text: str) -> None:
    print(f"[{now()}] {text}", flush=True)


def rounds_text(count: int) -> str:
    return f"{count} Runde" if count == 1 else f"{count} Runden"


def duration(seconds: float) -> str:
    minutes = max(0, int(seconds // 60))
    return f"{minutes // 60} Std. {minutes % 60:02d} Min." if minutes >= 60 else f"{minutes} Min."


# ------------------------------------------------------------------ Verbindung

class Remote:
    """Der Pi ueber SSH. "local:/pfad" arbeitet stattdessen in einem Ordner auf
    diesem Rechner - damit laesst sich alles ohne Pi testen."""

    def __init__(self, target: str, directory: str, control_dir: Path):
        self.local = target.startswith("local:")
        if self.local:
            self.root = Path(target[len("local:"):]).resolve() / directory
        else:
            # kein "-" am Anfang: ssh laese es als Option
            if target.startswith("-") or not re.fullmatch(r"(?:[A-Za-z0-9._-]+@)?[A-Za-z0-9._:\[\]%-]+", target):
                raise TransferError(f"Ziel '{target}' sieht nicht wie benutzer@host aus")
            if directory.startswith("-") or not re.fullmatch(r"[A-Za-z0-9._/~-]+", directory):
                raise TransferError(f"Ordner '{directory}' enthaelt ungewoehnliche Zeichen")
            self.root = directory
        self.target = target
        self.control = control_dir / "tomateto-%C"
        self.connected = self.local

    def _options(self, interactive: bool) -> list:
        options = ["-o", f"ControlPath={self.control}", "-o", "ControlMaster=auto", "-o", "ControlPersist=15h",
                   "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=4"]
        if not interactive:
            options += ["-o", "BatchMode=yes"]  # nachts nie auf ein Passwort warten
        return options

    def connect(self) -> None:
        """Beim ersten Mal darf SSH nach dem Passwort fragen."""
        if self.local:
            if not self.root.is_dir():
                raise TransferError(f"Ordner fehlt: {self.root}")
            return
        self.control.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        say(f"Verbinde mit {self.target} ...")
        interactive = sys.stdin.isatty()
        done = subprocess.run(["ssh", *self._options(interactive), self.target, "true"])
        if done.returncode != 0:
            raise TransferError(
                f"keine SSH-Verbindung zu {self.target}. Tipp: einmal 'ssh {self.target}' ausprobieren; "
                "in WSL findet man den Pi oft nur ueber seine IP-Adresse statt ueber raspberrypi.local.")
        self.connected = True

    def run(self, command: list, timeout: float = 600) -> str:
        """Fuehrt ein Kommando im Projektordner des Pi aus."""
        if self.local:
            full, where = command, self.root
        else:
            line = f"cd {shlex.quote(str(self.root))} && " + " ".join(shlex.quote(str(c)) for c in command)
            full, where = ["ssh", *self._options(False), self.target, line], None
        try:
            done = subprocess.run([str(c) for c in full], cwd=where, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise TransferError(f"Zeitueberschreitung bei: {' '.join(map(str, command))}")
        except OSError as error:
            raise TransferError(str(error))
        if done.returncode != 0:
            raise TransferError((done.stderr or done.stdout).strip()[-1500:] or f"Code {done.returncode}")
        return done.stdout

    def path(self, relative: str) -> str:
        if self.local:
            return str(self.root / relative)
        return f"{self.target}:{self.root}/{relative}"

    def rsync(self, arguments: list, timeout: float = 900) -> None:
        command = ["rsync", "-a"]
        if not self.local:
            command += ["-z", "-e", " ".join(["ssh", *[shlex.quote(o) for o in self._options(False)]])]
        try:
            done = subprocess.run(command + [str(a) for a in arguments], capture_output=True, text=True,
                                  timeout=timeout)
        except subprocess.TimeoutExpired:
            raise TransferError("Zeitueberschreitung beim Kopieren")
        except OSError as error:
            raise TransferError(f"rsync fehlt? {error}")
        if done.returncode != 0:
            raise TransferError(done.stderr.strip()[-1500:] or f"rsync Code {done.returncode}")


# ------------------------------------------------------------------ Top-Liste

def check_game(entry: object) -> dict:
    """Die Liste kommt von einem anderen Rechner: nur genau das annehmen, was
    ein Spiel ausmacht."""
    if not isinstance(entry, dict):
        raise TransferError("unerwartetes Format der Liste")
    rules, name, pieces = entry.get("rules"), entry.get("name"), entry.get("pieces")
    if not isinstance(rules, str) or len(rules) > 200_000 or not RULES.fullmatch(" ".join(rules.split())):
        raise TransferError("unerwartete Spielregeln in der Liste")
    clean = lambda text: "".join(c for c in str(text) if c.isprintable() and c not in ",/\\")[:40].strip()
    if not isinstance(pieces, list) or not 1 <= len(pieces) <= 20:
        raise TransferError("unerwartete Figurenliste")
    return {"position": int(entry.get("position", 0)), "ranked": bool(entry.get("ranked")),
            "name": clean(name) or "Spiel", "pieces": [clean(p) or "Figur" for p in pieces],
            "rules": " ".join(rules.split())}


def fetch_top(remote: Remote, count: int, strict: bool, runtime: str) -> list:
    command = ["python3", "-B", "website/export_top.py", "--count", str(count)]
    if strict:
        command.append("--strict")
    if runtime:
        command += ["--runtime", runtime]
    try:
        data = json.loads(remote.run(command, timeout=120))
    except ValueError:
        raise TransferError("export_top.py auf dem Pi hat keine Liste geliefert")
    except TransferError as error:
        if "export_top.py" in str(error):
            raise TransferError("auf dem Pi fehlt der neue Code - bitte zuerst:  bash website/deploy/push_to_pi.sh "
                                f"{remote.target}")
        raise
    if data.get("format") != EXPORT_FORMAT:
        raise TransferError(f"unbekanntes Format {data.get('format')} - Code auf beiden Rechnern angleichen")
    return [check_game(entry) for entry in data.get("games", [])][:count]


# ------------------------------------------------------------------ Austausch

def run_name(run) -> str:
    name = run.dir.name.removesuffix("-quick")
    if not pipeline.RUN_NAME.fullmatch(name):
        raise TransferError(f"ungueltiger Ordnername {name}")
    return run.dir.name


def remote_run_dir(run) -> str:
    return f"nnue-chess/generalized/runs/{run_name(run)}"


def pull(remote: Remote, run, staging: Path) -> bool:
    """Holt den Stand des Pi nach incoming/, wenn dort mehr trainiert wurde."""
    source = remote_run_dir(run)
    try:
        theirs = json.loads(remote.run(["cat", f"{source}/state.json"], timeout=60))
    except (TransferError, ValueError):
        return False  # dort wurde dieses Spiel noch nie trainiert
    if int(theirs.get("trained_positions") or 0) <= run.state["trained_positions"]:
        return False
    target = staging / run_name(run)
    shutil.rmtree(target, ignore_errors=True)  # eigener Zwischenordner dieses Skripts
    (target / "nets").mkdir(parents=True)
    for name in pipeline.BUNDLE_FILES:
        try:
            remote.rsync([remote.path(f"{source}/{name}"), target / name])
        except TransferError:
            if name in ("state.json", "best.gnn"):
                return False
    incoming = run.dir / "incoming"
    shutil.rmtree(incoming, ignore_errors=True)
    os.replace(target, incoming)
    return run.adopt_incoming()


def push(remote: Remote, run, staging: Path) -> None:
    """Bringt den Stand auf den Pi (zuerst vollstaendig in incoming.part, dann in
    einem Schritt nach incoming) und veroeffentlicht die Netze dort."""
    bundle = staging / run_name(run)
    shutil.rmtree(bundle, ignore_errors=True)
    (bundle / "nets").mkdir(parents=True)
    for name in pipeline.BUNDLE_FILES:
        source = run.dir / name
        if source.is_file():
            shutil.copy2(source, bundle / name)
    target = remote_run_dir(run)
    remote.run(["mkdir", "-p", f"{target}/incoming.part/nets"])
    remote.rsync([f"{bundle}/", remote.path(f"{target}/incoming.part/")])
    # Den alten Eingang Datei fuer Datei entfernen (nie mit Platzhaltern) und tauschen
    leftovers = pipeline.BUNDLE_FILES + ["state.adopted.json"]
    script = ("set -e; d=\"$1\"; shift; if [ -d \"$d/incoming\" ]; then for f in \"$@\"; do rm -f \"$d/incoming/$f\"; "
              "done; rmdir \"$d/incoming/nets\" 2>/dev/null || true; rmdir \"$d/incoming\"; fi; "
              "mv \"$d/incoming.part\" \"$d/incoming\"")
    remote.run(["sh", "-c", script, "sh", target, *leftovers])


def publish_on_pi(remote: Remote, runtime: str) -> None:
    command = ["env"]
    if runtime:
        command.append(f"TOMATETO_RUNTIME={runtime}")
    command += ["python3", "-B", "website/deploy_engine.py", "variants", "--nets-only"]
    remote.run(command, timeout=900)


# ------------------------------------------------------------------ Ablauf

class Night:
    def __init__(self, remote: Remote, args, workdir: Path):
        self.remote, self.args, self.workdir = remote, args, workdir
        self.staging = workdir / "staging"
        self.staging.mkdir(parents=True, exist_ok=True)
        self.published = self._load("published.json", {})
        self.runs: list = []
        self.rounds: dict = {}
        self.seconds: dict = {}
        self.messages: dict = {}

    def _load(self, name: str, default):
        try:
            return json.loads((self.workdir / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    def _store(self, name: str, text: str) -> None:
        temporary = self.workdir / f".{name}.tmp"
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, self.workdir / name)

    def top_list(self) -> list:
        try:
            self.remote.connect()
            games = fetch_top(self.remote, self.args.count, self.args.strict, self.args.pi_runtime)
            self._store("top.json", json.dumps(games, ensure_ascii=False, indent=1))
            return games
        except TransferError as error:
            saved = [check_game(g) for g in self._load("top.json", [])]
            if not saved:
                raise
            say(f"Der Pi ist nicht erreichbar ({error}). Ich trainiere die zuletzt geholte Liste weiter.")
            return saved

    def key(self, run) -> str:
        return run.dir.name

    def unpublished(self, run) -> bool:
        if run.state["trained_positions"] == 0:
            return False
        return self.published.get(self.key(run)) != self.stamp(run)

    @staticmethod
    def stamp(run) -> str:
        return f"{run.state['trained_positions']}|{run.state['best']}|{run.state.get('policy')}"

    def send(self, run) -> None:
        if not self.unpublished(run):
            return
        try:
            if not self.remote.connected:
                self.remote.connect()
            push(self.remote, run, self.staging)
            publish_on_pi(self.remote, self.args.pi_runtime)
        except TransferError as error:
            self.messages[self.key(run)] = f"noch nicht auf dem Pi: {str(error).splitlines()[-1][:150]}"
            say(f"{run.game.name}: Uebertragung gescheitert - spaeter noch einmal. ({error})")
            return
        self.published[self.key(run)] = self.stamp(run)
        self._store("published.json", json.dumps(self.published, indent=1))
        self.messages[self.key(run)] = f"auf dem Pi seit {now()}"
        say(f"{run.game.name}: Netze auf dem Pi veroeffentlicht.")

    def write_status(self, deadline: float) -> None:
        lines = [f"Nachttraining - Stand {datetime.datetime.now():%d.%m. %H:%M:%S}",
                 f"Restzeit: {duration(deadline - time.time())}", ""]
        for run in self.runs:
            state = run.state
            strength = "noch nicht gemessen"
            if state.get("vs_rules"):
                strength = f"gegen Regel-Bewertung {state['vs_rules'][0]:+} Elo"
                if state.get("vs_start") and any(state["vs_start"]):
                    strength += f", gegen Startnetz {state['vs_start'][0]:+} Elo"
            lines += [f"{run.game.name}: {rounds_text(state['round'])}, "
                      f"{state['trained_positions']:,} Stellungen trainiert",
                      f"    {strength}",
                      f"    heute Nacht {rounds_text(self.rounds.get(self.key(run), 0))}; "
                      f"{self.messages.get(self.key(run), 'noch nichts uebertragen')}"]
        self._store("status.txt", "\n".join(lines) + "\n")

    def train(self, games: list) -> int:
        args = self.args
        overrides = {k: getattr(args, k) for k in pipeline.DEFAULTS if getattr(args, k, None) is not None}
        pipeline.build_tools(args.threads)
        for game in games:
            run = pipeline.Run(pipeline.Game(game["name"], game["rules"], game["pieces"]), overrides, args.threads,
                               args.quick)
            self.runs.append(run)
        deadline = time.time() + args.hours * 3600
        for run in self.runs:
            if self.remote.connected:
                try:
                    if pull(self.remote, run, self.staging):
                        say(f"{run.game.name}: mache mit dem weiter trainierten Stand vom Pi weiter.")
                except TransferError as error:
                    say(f"{run.game.name}: Stand vom Pi nicht geholt ({error})")
        self.write_status(deadline)
        finished: set = set()
        while True:
            progressed = False
            for run in self.runs:
                key = self.key(run)
                if key in finished:
                    continue
                if run.state["rejected_in_a_row"] >= args.patience:
                    finished.add(key)
                    say(f"{run.game.name}: {args.patience} Runden ohne Fortschritt - fertig fuer heute.")
                    continue
                if args.max_rounds and self.rounds.get(key, 0) >= args.max_rounds:
                    finished.add(key)
                    continue
                estimate = self.seconds.get(key) or max(self.seconds.values(), default=0.0)
                if time.time() + estimate > deadline:
                    continue
                say(f"{run.game.name}: Runde {run.state['round'] + 1} beginnt - noch "
                    f"{duration(deadline - time.time())}"
                    + (f", eine Runde dauert etwa {duration(estimate)}" if estimate else ""))
                started = time.monotonic()
                try:
                    run.one_round()
                except pipeline.PipelineError as error:
                    say(f"{run.game.name}: {error}")
                    finished.add(key)  # ein kaputtes Spiel haelt die anderen nicht auf
                    continue
                self.seconds[key] = max(self.seconds.get(key, 0.0) * 0.5, time.monotonic() - started)
                self.rounds[key] = self.rounds.get(key, 0) + 1
                progressed = True
                self.send(run)
                self.write_status(deadline)
            if not progressed:
                break
        say("Training beendet. Bringe fehlende Netze auf den Pi ...")
        for run in self.runs:
            self.send(run)
        self.write_status(deadline)
        print()
        print((self.workdir / "status.txt").read_text(encoding="utf-8"))
        missing = [run.game.name for run in self.runs if self.unpublished(run)]
        for run in self.runs:
            run.close()
        if missing:
            say("Noch nicht auf dem Pi: " + ", ".join(missing) + " - derselbe Aufruf holt das nach.")
            return 1
        return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("target", nargs="?", help="benutzer@host des Pi (oder local:/ordner zum Testen)")
    parser.add_argument("--dir", default="toMateTo", help="Projektordner auf dem Pi (wie bei push_to_pi.sh)")
    parser.add_argument("--hours", type=float, default=8.0, help="Zeitgrenze (Standard 8)")
    parser.add_argument("--count", type=int, default=3, help="so viele Spiele der Bestenliste")
    parser.add_argument("--strict", action="store_true", help="nur Spiele mit genug Stimmen")
    parser.add_argument("--threads", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    parser.add_argument("--patience", type=int, default=6, help="Runden ohne Fortschritt, dann ist ein Spiel fertig")
    parser.add_argument("--max-rounds", type=int, default=0, help="hoechstens so viele Runden je Spiel (0 = Zeit)")
    parser.add_argument("--status", action="store_true", help="den Stand des laufenden/letzten Trainings zeigen")
    parser.add_argument("--list", action="store_true", help="nur die Top-Liste vom Pi zeigen")
    parser.add_argument("--quick", action="store_true", help="winzige Probelaeufe (eigener Ordner ...-quick)")
    parser.add_argument("--pi-runtime", default="", help="nur fuer Tests: anderer Datenordner auf dem Pi")
    for key, value in pipeline.DEFAULTS.items():
        parser.add_argument("--" + key.replace("_", "-"), type=type(value), dest=key, help=argparse.SUPPRESS)
    args = parser.parse_args()

    workdir = GENERALIZED / "transfer"
    workdir.mkdir(parents=True, exist_ok=True)
    if args.status:
        status = workdir / "status.txt"
        print(status.read_text(encoding="utf-8") if status.exists() else "Noch kein Nachttraining gelaufen.")
        return
    if not args.target:
        parser.error("bitte den Pi angeben, z.B. pi@raspberrypi.local")
    if args.hours <= 0:
        parser.error("--hours muss positiv sein")

    try:
        remote = Remote(args.target, args.dir, Path.home() / ".ssh")
        night = Night(remote, args, workdir)
        games = night.top_list()
        if not games:
            sys.exit("Auf der Bestenliste steht noch kein eigenes Spiel.")
        print()
        for game in games:
            note = "" if game["ranked"] else "  (noch nicht genug Stimmen - als Auffueller)"
            print(f"  Platz {game['position']}: {game['name']}{note}")
        print()
        if args.list:
            return
        say(f"Ich trainiere {args.hours:g} Stunden mit {args.threads} Threads. Den Rechner nicht schlafen legen.")
        sys.exit(night.train(games))
    except (TransferError, pipeline.PipelineError) as error:
        sys.exit(f"Fehler: {error}")
    except KeyboardInterrupt:
        sys.exit("\nAbgebrochen - derselbe Aufruf macht beim letzten fertigen Schritt weiter.")


if __name__ == "__main__":
    main()
