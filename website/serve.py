#!/usr/bin/env python3
"""Haelt die Website online, waehrend neue Versionen kommen.

    python3 serve.py [--host 0.0.0.0] [--port 8080] [weitere Optionen fuer server.py]

Dieses kleine Programm haelt den Port offen und startet server.py aus der
aktuellen Version (releases.py) mit genau diesem Port. Auf SIGHUP (so macht es
deploy_site.py) startet es die Version, die releases/current nennt, wartet, bis
sie bereit ist, und laesst erst dann die alte ihre laufenden Anfragen beenden.
Dazwischen geht keine Verbindung verloren. Wird die neue nicht bereit, laeuft
die alte weiter. Stuerzt der Server ab, wird er neu gestartet.

Zustand: <Laufzeit>/supervisor.json
"""

from __future__ import annotations

import argparse
import json
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import config
import releases

READY_TIMEOUT = 180        # Sekunden, bis eine neue Version bereit sein muss
STOP_TIMEOUT = 90          # so lange darf die alte ihre Anfragen beenden


def log(message: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S ") + "[serve] " + message, flush=True)


class Supervisor:
    def __init__(self, runtime: Path, repo: Path, listener: socket.socket, extra: list):
        self.runtime, self.repo, self.listener, self.extra = runtime, repo, listener, extra
        self.worker: subprocess.Popen | None = None
        self.release = ""
        self.generation = 0
        self.old: list = []

    def start_worker(self, release: str) -> subprocess.Popen | None:
        """Startet server.py aus `release`; None, wenn es nicht bereit wird."""
        folder = releases.releases_dir(self.runtime) / release
        read_end, write_end = os.pipe()
        env = {**os.environ, "TOMATETO_RUNTIME": str(self.runtime), "TOMATETO_REPO": str(self.repo),
               "PYTHONDONTWRITEBYTECODE": "1"}
        fd = self.listener.fileno()
        command = [sys.executable, "-B", "-u", str(folder / "server.py"), "--listen-fd", str(fd),
                   "--ready-fd", str(write_end), *self.extra]
        try:
            process = subprocess.Popen(command, cwd=str(folder), env=env, pass_fds=(fd, write_end))
        finally:
            os.close(write_end)
        deadline, answer = time.monotonic() + READY_TIMEOUT, b""
        try:
            while time.monotonic() < deadline and b"\n" not in answer:
                readable, _, _ = select.select([read_end], [], [], 0.5)
                if readable:
                    chunk = os.read(read_end, 100)
                    if not chunk:      # Prozess hat die Leitung ohne "ready" geschlossen
                        break
                    answer += chunk
        finally:
            os.close(read_end)
        if answer.startswith(b"ready"):
            return process
        self.stop_worker(process, patience=5)
        return None

    @staticmethod
    def stop_worker(process: subprocess.Popen, patience: float = STOP_TIMEOUT) -> None:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=patience)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def write_state(self, result: str) -> None:
        state = {"pid": os.getpid(), "worker_pid": self.worker.pid if self.worker else None,
                 "release": self.release, "generation": self.generation, "result": result,
                 "port": self.listener.getsockname()[1], "time": time.strftime("%Y-%m-%d %H:%M:%S")}
        temporary = self.runtime / ".supervisor.json.new"
        temporary.write_text(json.dumps(state))
        os.replace(temporary, self.runtime / "supervisor.json")

    def switch(self, wanted: str) -> bool:
        """Neue Version starten und erst dann die alte beenden."""
        log(f"starte Version {wanted}")
        fresh = self.start_worker(wanted)
        self.generation += 1
        if fresh is None:
            log(f"Version {wanted} wird nicht bereit - {self.release or 'nichts'} laeuft weiter")
            if self.release:
                releases.write_pointer(self.runtime, "current", self.release)
            self.write_state(f"failed: {wanted} wurde nicht bereit (Ausgabe im Serverprotokoll)")
            return False
        previous, previous_release = self.worker, self.release
        self.worker, self.release = fresh, wanted
        if previous is not None:
            stopper = threading.Thread(target=self.stop_worker, args=(previous,), daemon=True)
            stopper.start()
            self.old.append(stopper)
            log(f"Version {wanted} ist online, {previous_release} beendet noch laufende Anfragen")
        else:
            log(f"Version {wanted} ist online")
        self.write_state("ok")
        return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args, extra = parser.parse_known_args()

    runtime = config.runtime_dir()
    repo = config.REPO_DIR
    runtime.mkdir(parents=True, exist_ok=True)
    if not releases.read_pointer(runtime):
        first = releases.make_release(runtime)
        releases.write_pointer(runtime, "current", first)
        log(f"erste Version {first} aus {releases.SOURCE} angelegt")

    listener = socket.socket(socket.AF_INET6 if ":" in args.host else socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((args.host, args.port))
    listener.listen(128)
    # Beide Versionen nehmen kurz gleichzeitig an: ohne Blockieren, sonst haengt
    # die eine in accept(), wenn die andere schneller war.
    listener.setblocking(False)

    wanted = {"reload": False, "stop": False}
    signal.signal(signal.SIGHUP, lambda *_: wanted.update(reload=True))
    signal.signal(signal.SIGTERM, lambda *_: wanted.update(stop=True))
    signal.signal(signal.SIGINT, lambda *_: wanted.update(stop=True))

    supervisor = Supervisor(runtime, repo, listener, extra)
    if not supervisor.switch(releases.read_pointer(runtime)):
        sys.exit("Der Server startet nicht.")
    log(f"ToMateTo ist unter http://{args.host}:{args.port} erreichbar (PID {os.getpid()})")

    pause = 1.0
    last_crash = 0.0
    try:
        while not wanted["stop"]:
            time.sleep(0.3)
            if wanted["reload"]:
                wanted["reload"] = False
                target = releases.read_pointer(runtime)
                if target:
                    supervisor.switch(target)
            if supervisor.worker.poll() is not None and not wanted["stop"]:
                log(f"Server beendet sich unerwartet (Code {supervisor.worker.returncode}) - Neustart in {pause:.0f} s")
                time.sleep(pause)
                pause = 1.0 if time.monotonic() - last_crash > 120 else min(30.0, pause * 2)
                last_crash = time.monotonic()
                restarted = supervisor.start_worker(supervisor.release)
                if restarted is not None:
                    supervisor.worker = restarted
                    supervisor.write_state("ok")
    finally:
        log("beende")
        if supervisor.worker:
            supervisor.stop_worker(supervisor.worker)
        for stopper in supervisor.old:
            stopper.join(timeout=STOP_TIMEOUT)
        try:
            (runtime / "supervisor.json").unlink()
        except OSError:
            pass


if __name__ == "__main__":
    main()
