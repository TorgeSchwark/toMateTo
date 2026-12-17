#!/usr/bin/env python3
"""ToMateTo-Helfer: erzeugt Raetsel auf deinem Rechner und schickt sie der Website.

Starten (Windows: Doppelklick auf ToMateTo-Helfer.exe; sonst):

    python3 contributor/helper.py

Es oeffnet sich eine Seite im Browser (nur auf diesem Rechner erreichbar):
verbinden - Spiel waehlen - starten - absenden. Mehr ist nicht zu tun.

Sicherheit: Das Programm baut nur ausgehende Verbindungen zur Website auf. Es liest nichts
von deinem Rechner ausser seinem eigenen Ordner. Der Server spielt jedes eingeschickte
Raetsel nach und nimmt nur Gepruefte an; vorher muss dieser Rechner eine Pruefaufgabe
loesen. Der Schluessel liegt in ~/.tomateto-helper/state.json - gib ihn niemandem.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from argparse import Namespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets

FROZEN = getattr(sys, "frozen", False)
HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
REPO = HERE if FROZEN else Path(__file__).resolve().parent.parent
WEBSITE = HERE / "website" if FROZEN else REPO / "website"
HOME = Path(os.environ.get("TOMATETO_HELPER_HOME") or Path.home() / ".tomateto-helper")
DEFAULT_SERVER = "https://tomateto-chess.com"
UI = HERE / "helper_ui.html"


def log(text: str) -> None:
    print(time.strftime("%H:%M:%S"), text, flush=True)


# ------------------------------------------------------------------------------ Server

class Server:
    def __init__(self, base: str, key: str = ""):
        self.base, self.key = base.rstrip("/"), key

    def call(self, path: str, body: dict | None = None, timeout: float = 60.0):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json", "User-Agent": "tomateto-helper", "X-Contrib-Key": self.key}
        request = urllib.request.Request(self.base + path, data=data, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            try:
                return error.code, json.loads(error.read() or b"{}")
            except ValueError:
                return error.code, {}
        except (urllib.error.URLError, OSError) as error:
            raise ConnectionError("Die Website ist gerade nicht erreichbar. Bitte Internetverbindung prüfen.") from error


# ------------------------------------------------------------------------------ Rechenprogramm

def prepare_runtime(runtime: Path, say) -> None:
    """Sorgt dafuer, dass im Arbeitsordner Zuggenerator, Engine und Startnetz liegen."""
    exe = ".exe" if sys.platform == "win32" else ""

    def ready() -> bool:
        return all((runtime / p).exists() for p in (f"bin/vmg_cli{exe}", f"bin/vplay{exe}", "variant_nets/start/net.gnn"))

    if ready():
        return
    payload = HERE / "payload"
    if payload.is_dir():
        say("Richte das Rechenprogramm ein …")
        shutil.copytree(payload, runtime, dirs_exist_ok=True)
        return
    say("Baue das Rechenprogramm (einmalig, dauert einige Minuten) …")
    env = dict(os.environ, TOMATETO_RUNTIME=str(runtime))
    for step in ("movegen", "variants"):
        done = subprocess.run([sys.executable, str(WEBSITE / "deploy_engine.py"), step], env=env, capture_output=True, text=True)
        if done.returncode != 0:
            raise RuntimeError("Das Rechenprogramm konnte nicht gebaut werden (cmake und ein C++-Compiler werden gebraucht).\n"
                               + done.stdout[-400:] + done.stderr[-400:])
    if not ready():
        raise RuntimeError("Das Rechenprogramm ist nach dem Bauen nicht vollständig.")


class Engine:
    """Die Teile der Website (Zuggenerator, Engine, Raetselbau), mit eigenem Arbeitsordner."""
    def __init__(self, runtime: Path):
        os.environ["TOMATETO_RUNTIME"] = str(runtime)
        if str(WEBSITE) not in sys.path:
            sys.path.insert(0, str(WEBSITE))
        import config
        import variants
        import puzzle_build
        from movegen import Movegen
        from variant_engine import VariantEngine
        self.config, self.variants, self.puzzle_build = config, variants, puzzle_build
        self.movegen = Movegen(config.movegen_binary(runtime))
        self.engine = VariantEngine(runtime)

    def best_first(self, definition: dict, start: list) -> list:
        protocol = self.variants.to_protocol(definition)
        lines = self.engine.analyse(protocol, start, 300, 1)["lines"]
        return lines[0]["moves"][0] if lines else [0, 0, -1, 0]

    def builder(self, definition: dict, args: Namespace):
        return self.puzzle_build.Builder(definition, args)


# ------------------------------------------------------------------------------ Ablauf

class Helper:
    def __init__(self, server_url: str, runtime: Path):
        self.home = HOME
        self.home.mkdir(parents=True, exist_ok=True)
        self.runtime = runtime
        self.state_file = self.home / "state.json"
        self.pending_file = self.home / "pending.json"
        self.token = secrets.token_urlsafe(16)          # schuetzt die lokale Seite vor fremden Webseiten
        state = {}
        try:
            state = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        self.server = Server(state.get("server") or server_url, state.get("key", ""))
        if server_url != DEFAULT_SERVER or not state.get("server"):
            self.server.base = server_url.rstrip("/")
        self.user = state.get("user", "")
        self.games: list = []
        self.engine: Engine | None = None
        self.lock = threading.Lock()
        self.pair: dict | None = None
        self.job = {"phase": "idle", "message": "", "found": 0, "sent": 0, "rejected": 0, "target": 0, "total": 0,
                    "game": "", "deadline": 0, "reasons": [], "error": ""}
        self.stop = threading.Event()
        self.pending: list = []
        try:
            data = json.loads(self.pending_file.read_text(encoding="utf-8"))
            self.pending = data.get("puzzles", [])
            self.job["game"] = data.get("game", "")
            self.job["found"] = len(self.pending)
            if self.pending:
                self.job["phase"] = "ready"
        except (OSError, ValueError):
            pass

    # -- Verbindung
    def save(self) -> None:
        self.state_file.write_text(json.dumps({"server": self.server.base, "key": self.server.key, "user": self.user}), encoding="utf-8")
        try:
            os.chmod(self.state_file, 0o600)
        except OSError:
            pass

    def snapshot(self) -> dict:
        with self.lock:
            job = dict(self.job)
            job["left"] = max(0, round(job["deadline"] - time.time())) if job["phase"] == "working" else 0
            return {"connected": bool(self.server.key), "user": self.user, "server": self.server.base,
                    "pair": ({"code": self.pair["code"], "url": self.server.base + "/contribute?code=" + self.pair["code"]}
                             if self.pair and not self.server.key else None),
                    "games": [{"name": g["name"], "puzzles": g["puzzles"]} for g in self.games],
                    "job": job}

    def say(self, **fields) -> None:
        with self.lock:
            self.job.update(fields)

    def connect(self) -> None:
        if self.server.key:
            return
        try:
            status, data = self.server.call("/api/contrib/pair", {"name": socket.gethostname()[:30] or "Mein Rechner"})
        except ConnectionError as error:
            self.say(error=str(error))
            return
        if status != 200:
            self.say(error=data.get("error", "Kopplung nicht möglich."))
            return
        self.pair = data
        self.say(error="")
        threading.Thread(target=self._wait_for_pair, args=(data["secret"], int(data["seconds"])), daemon=True).start()
        try:
            webbrowser.open(self.server.base + "/contribute?code=" + data["code"])
        except Exception:
            pass

    def _wait_for_pair(self, secret: str, seconds: int) -> None:
        end = time.time() + seconds
        while time.time() < end:
            try:
                status, data = self.server.call("/api/contrib/pair/poll", {"secret": secret})
            except ConnectionError:
                time.sleep(3)
                continue
            if data.get("status") == "ok":
                self.server.key, self.user = data["key"], data.get("user", "")
                self.save()
                self.pair = None
                threading.Thread(target=self.load_games, daemon=True).start()
                return
            if data.get("status") == "expired":
                break
            time.sleep(2)
        self.pair = None
        self.say(error="Der Code ist abgelaufen. Bitte noch einmal auf „Verbinden“ klicken.")

    def disconnect(self) -> None:
        self.server.key, self.user, self.games = "", "", []
        self.save()

    def load_games(self) -> None:
        try:
            status, data = self.server.call("/api/contrib/games")
        except ConnectionError as error:
            self.say(error=str(error))
            return
        if status == 401:
            self.disconnect()
            self.say(error=data.get("error", "Bitte neu verbinden."))
            return
        self.games = data.get("games", [])

    # -- Arbeit
    def start(self, game: str, minutes: float, count: int) -> None:
        with self.lock:
            if self.job["phase"] in ("working", "checking", "sending"):
                return
        found = next((g for g in self.games if g["name"] == game), None)
        if found is None:
            self.say(error="Dieses Spiel gibt es nicht.")
            return
        self.stop.clear()
        self.pending = []
        self.say(phase="checking", error="", message="Prüfe diesen Rechner …", found=0, sent=0, rejected=0, reasons=[],
                 target=count, total=0, game=game, deadline=time.time() + minutes * 60)
        threading.Thread(target=self._work, args=(found["definition"], minutes, count), daemon=True).start()

    def _prepare(self) -> None:
        if self.engine is None:
            prepare_runtime(self.runtime, lambda text: self.say(message=text))
            self.engine = Engine(self.runtime)

    def _verify(self) -> None:
        """Pruefaufgabe: ohne funktionierende Engine kein Einsenden."""
        status, task = self.server.call("/api/contrib/challenge")
        if status != 200:
            raise RuntimeError(task.get("error", "Die Prüfaufgabe ist nicht erreichbar."))
        if not task.get("tasks"):
            return
        definitions = {g["name"]: g["definition"] for g in self.games}
        answers = []
        for item in task["tasks"]:
            definition = definitions.get(item["game"])
            if definition is None:
                raise RuntimeError("Die Prüfaufgabe gehört zu einem unbekannten Spiel. Bitte das Programm neu starten.")
            answers.append(self.engine.best_first(definition, item["start"]))
        status, result = self.server.call("/api/contrib/challenge", {"id": task["id"], "moves": answers})
        if not result.get("verified"):
            raise RuntimeError(result.get("message") or "Die Prüfaufgabe wurde nicht gelöst.")

    def _work(self, definition: dict, minutes: float, count: int) -> None:
        try:
            self._prepare()
            self._verify()
            self.say(phase="working", message="Suche Rätsel …")
            args = Namespace(seed=int(time.time()) % 100000, seconds=0.25, minutes=minutes, count=count, share=0.4, opening=4,
                             max_plies=140, kind="mate", gain=250)
            builder = self.engine.builder(definition, args)
            builder.stop = self.stop

            def progress(number: int, puzzles: list) -> None:
                self.pending = list(puzzles)
                self.say(found=number)

            builder.progress = progress
            puzzles = builder.run()
            self.pending = list(puzzles)
            self.pending_file.write_text(json.dumps({"game": definition["name"], "puzzles": self.pending}), encoding="utf-8")
            if not puzzles:
                self.say(phase="idle", message="", error="Diesmal wurde kein Rätsel gefunden. Bitte länger suchen lassen.")
                return
            self.say(phase="ready", found=len(puzzles), message="")
        except (RuntimeError, ConnectionError) as error:
            self.say(phase="idle", error=str(error), message="")
        except Exception as error:   # nichts darf das Programm still beenden
            log(f"Fehler: {error!r}")
            self.say(phase="idle", error="Es ist ein Fehler aufgetreten: " + str(error)[:200], message="")

    def finish_early(self) -> None:
        self.stop.set()

    def submit(self) -> None:
        with self.lock:
            if self.job["phase"] != "ready":
                return
            self.job["phase"] = "sending"
        threading.Thread(target=self._send, daemon=True).start()

    def _send(self) -> None:
        game, accepted, rejected, reasons, total = self.job["game"], 0, 0, set(), 0
        items = [{k: p[k] for k in ("start", "solution", "alternatives") if k in p} for p in self.pending]
        try:
            for index in range(0, len(items), 10):
                batch = items[index:index + 10]
                status, data = self.server.call("/api/contrib/puzzles", {"game": game, "puzzles": batch})
                if status == 403 and "Prüfaufgabe" in data.get("error", ""):
                    self._verify()
                    status, data = self.server.call("/api/contrib/puzzles", {"game": game, "puzzles": batch})
                if status != 200:
                    self.say(phase="ready", error=data.get("error", "Das Absenden hat nicht geklappt.") +
                             (f" ({accepted} Rätsel wurden vorher angenommen.)" if accepted else ""), sent=accepted)
                    return
                accepted += data["accepted"]
                rejected += data["rejected"]
                reasons.update(data.get("reasons", []))
                total = data.get("total", total)
                self.say(sent=accepted, rejected=rejected, message=f"{min(index + 10, len(items))} von {len(items)} gesendet …")
            self.pending = []
            try:
                self.pending_file.unlink()
            except OSError:
                pass
            self.say(phase="done", sent=accepted, rejected=rejected, total=total, reasons=sorted(reasons)[:5], message="", error="")
        except (RuntimeError, ConnectionError) as error:
            self.say(phase="ready", error=str(error))

    def reset(self) -> None:
        with self.lock:
            if self.job["phase"] in ("working", "checking", "sending"):
                return
            self.job.update(phase="idle", error="", message="", found=0, sent=0, rejected=0, reasons=[])
        self.pending = []
        try:
            self.pending_file.unlink()
        except OSError:
            pass


# ------------------------------------------------------------------------------ lokale Seite

def make_handler(helper: Helper):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, body: bytes, kind: str = "application/json", status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, status=200):
            self._send(json.dumps(data).encode(), status=status)

        def _allowed(self) -> bool:
            host = self.headers.get("Host", "").split(":")[0]
            return host in ("127.0.0.1", "localhost") and self.headers.get("X-Helper-Token") == helper.token

        def do_GET(self):
            if self.path.split("?")[0] == "/" and self.headers.get("Host", "").split(":")[0] in ("127.0.0.1", "localhost"):
                page = UI.read_text(encoding="utf-8").replace("__TOKEN__", helper.token)
                return self._send(page.encode(), "text/html; charset=utf-8")
            if not self._allowed():
                return self._json({"error": "verboten"}, 403)
            if self.path == "/api/state":
                return self._json(helper.snapshot())
            self._json({"error": "nicht gefunden"}, 404)

        def do_POST(self):
            if not self._allowed():
                return self._json({"error": "verboten"}, 403)
            length = min(int(self.headers.get("Content-Length") or 0), 10_000)
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                body = {}
            action = self.path
            if action == "/api/connect":
                helper.connect()
            elif action == "/api/disconnect":
                helper.disconnect()
            elif action == "/api/start":
                try:
                    minutes = max(1.0, min(120.0, float(body.get("minutes", 10))))
                    count = max(1, min(500, int(body.get("count", 30))))
                except (TypeError, ValueError):
                    minutes, count = 10.0, 30
                helper.start(str(body.get("game", "")), minutes, count)
            elif action == "/api/finish":
                helper.finish_early()
            elif action == "/api/submit":
                helper.submit()
            elif action == "/api/reset":
                helper.reset()
            else:
                return self._json({"error": "nicht gefunden"}, 404)
            self._json(helper.snapshot())

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--server", default=os.environ.get("TOMATETO_SERVER", DEFAULT_SERVER))
    parser.add_argument("--runtime", default=str(HOME / "runtime"), help="Arbeitsordner für das Rechenprogramm")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    helper = Helper(args.server, Path(args.runtime))
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(helper))
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    log(f"ToMateTo-Helfer läuft: {url}  (Beenden: dieses Fenster schließen oder Strg+C)")
    if helper.server.key:
        threading.Thread(target=helper.load_games, daemon=True).start()
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBeendet.")


if __name__ == "__main__":
    main()
