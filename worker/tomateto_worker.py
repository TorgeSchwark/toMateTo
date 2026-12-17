#!/usr/bin/env python3
"""ToMateTo-Worker: leiht dem Server die Rechenleistung dieses Rechners.

    python3 worker/tomateto_worker.py --server https://tomateto.win --threads 16

Beim ersten Start meldet sich der Worker an und wartet, bis der Betreiber ihn auf der
Admin-Seite freigibt (das Token liegt danach in worker/state.json). Dann holt er sich
Arbeit (Zuege der Computergegner in eigenen Spielen, Analysen), rechnet sie mit dem
eigenen Prozessor und schickt das Ergebnis zurueck. Es werden nur ausgehende
Verbindungen aufgebaut - am Router muss nichts geoeffnet werden.

Gebraucht: Python >= 3.10, cmake und ein C++-Compiler (das Rechenprogramm wird beim
ersten Start aus diesem Repository gebaut). Der Worker liest keine Daten des Rechners
und fuehrt nichts aus ausser dem eigenen, gebauten Rechenprogramm. Beenden: Strg+C.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "website"))
from remote_workers import code_version, file_sha  # noqa: E402

KINDS = ["vplay"]


def log(text: str) -> None:
    print(time.strftime("%H:%M:%S"), text, flush=True)


class Server:
    def __init__(self, base: str, token: str = ""):
        self.base, self.token = base.rstrip("/"), token

    def call(self, path: str, body: dict | None = None, timeout: float = 40.0) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, headers={
            "Content-Type": "application/json", "X-Worker-Token": self.token, "User-Agent": "tomateto-worker"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())

    def download(self, relative: str, target: Path) -> None:
        request = urllib.request.Request(self.base + "/worker/net?path=" + urllib.request.quote(relative),
                                         headers={"X-Worker-Token": self.token, "User-Agent": "tomateto-worker"})
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".part")
        with urllib.request.urlopen(request, timeout=300) as response, open(temporary, "wb") as out:
            while block := response.read(1 << 20):
                out.write(block)
        temporary.replace(target)


def find_binary(rebuild: bool) -> Path:
    """Das Rechenprogramm (vplay = play aus nnue-chess/generalized), bei Bedarf bauen."""
    build = HERE / "build"
    binary = build / "play"
    if binary.exists() and not rebuild:
        return binary
    log("Baue das Rechenprogramm (einmalig, dauert einige Minuten) ...")
    subprocess.run(["cmake", "-S", str(REPO / "nnue-chess" / "generalized"), "-B", str(build),
                    "-DCMAKE_BUILD_TYPE=Release"], check=True)
    subprocess.run(["cmake", "--build", str(build), "--target", "play", "-j", str(os.cpu_count() or 2)], check=True)
    return binary


class Worker:
    def __init__(self, server: Server, binary: Path, threads: int, per_job: int):
        self.server, self.binary = server, binary
        self.per_job = max(1, min(per_job, threads))
        self.slots = max(1, threads // self.per_job)
        self.threads = threads
        self.nets = HERE / "nets"
        self.busy = 0
        self.lock = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=self.slots)
        self.code = code_version(REPO)

    def ensure(self, ref: dict) -> str:
        relative = ref["path"]
        target = (self.nets / relative).resolve()
        if self.nets.resolve() not in target.parents:
            raise ValueError("ungueltiger Pfad")
        if not target.is_file() or file_sha(target) != ref["sha"]:
            log(f"Lade Netz {relative} ...")
            self.server.download(relative, target)
            if file_sha(target) != ref["sha"]:
                raise ValueError("Netz stimmt nicht mit der Pruefsumme ueberein")
        return str(target)

    def run_vplay(self, payload: dict) -> dict:
        net = "hand" if payload["net"] == "hand" else self.ensure(payload["net"])
        command = [str(self.binary), "--net", net, "--movetime-ms", str(int(payload["movetime_ms"])),
                   "--level", str(payload["level"])]
        if self.per_job > 1:
            command += ["--threads", str(self.per_job)]
        if payload.get("policy"):
            command += ["--policy", self.ensure(payload["policy"])]
        command += [str(item) for item in payload.get("extra", [])]
        numbers = " ".join(str(int(n)) for move in payload["moves"] for n in move)
        request = f"{payload['protocol']}\nhistory {len(payload['moves'])} {numbers}\n"
        done = subprocess.run(command, input=request, capture_output=True, text=True,
                              timeout=payload["movetime_ms"] / 1000.0 + 20.0)
        return json.loads(done.stdout)

    def handle(self, job: dict) -> None:
        try:
            if job["kind"] != "vplay":
                raise ValueError("unbekannte Art")
            answer = self.run_vplay(job["payload"])
            body = {"id": job["id"], "ok": True, "result": answer}
        except Exception as error:  # ein Fehler gehoert dem Server gemeldet, nicht dem Worker
            body = {"id": job["id"], "ok": False, "error": str(error)[:200]}
        finally:
            with self.lock:
                self.busy -= 1
        try:
            self.server.call("/api/worker/result", body)
        except Exception as error:
            log(f"Ergebnis nicht abgegeben: {error}")

    def loop(self) -> None:
        said = ""
        delay = 2.0
        while True:
            try:
                with self.lock:
                    busy = self.busy
                answer = self.server.call("/api/worker/poll", {"slots": self.slots, "busy": busy, "code": self.code,
                                                               "kinds": KINDS})
                delay = 2.0
            except (urllib.error.URLError, OSError, ValueError) as error:
                if said != "offline":
                    log(f"Server nicht erreichbar ({error}) - ich versuche es weiter.")
                    said = "offline"
                time.sleep(delay)
                delay = min(60.0, delay * 2)
                continue
            state = "work" if answer.get("approved") and answer.get("enabled") else "wait"
            if state == "wait" and said != "wait":
                log("Noch nicht freigegeben: der Betreiber muss diesen Worker auf der Admin-Seite bestätigen."
                    if not answer.get("approved") else "Die Mitarbeit ist auf dem Server gerade ausgeschaltet.")
            elif state == "work" and said != "work":
                if answer.get("code") != self.code:
                    log("Achtung: Dein Stand des Repositories weicht vom Server ab - bitte `git pull` und neu starten. "
                        "Bis dahin bekommst du keine Arbeit.")
                else:
                    log(f"Freigegeben. {self.slots} Aufgaben gleichzeitig mit je {self.per_job} Threads.")
            said = state
            for job in answer.get("jobs", []):
                with self.lock:
                    self.busy += 1
                self.pool.submit(self.handle, job)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--server", default="https://tomateto.win")
    parser.add_argument("--threads", type=int, default=os.cpu_count() or 2, help="so viele Threads darf der Worker nutzen")
    parser.add_argument("--per-job", type=int, default=0,
                        help="Threads je Aufgabe (Standard: halb so viele wie --threads, hoechstens 8)")
    parser.add_argument("--name", default=socket.gethostname())
    parser.add_argument("--rebuild", action="store_true", help="Rechenprogramm neu bauen")
    args = parser.parse_args()

    state_file = HERE / "state.json"
    state = {}
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    server = Server(args.server)
    if state.get("server") == server.base and state.get("token"):
        server.token = state["token"]
    else:
        reply = server.call("/api/worker/register", {"name": args.name, "threads": args.threads})
        server.token = reply["token"]
        state_file.write_text(json.dumps({"server": server.base, "token": server.token}), encoding="utf-8")
        log("Angemeldet. Das Token liegt in worker/state.json - gib es niemandem weiter.")
    binary = find_binary(args.rebuild)
    per_job = args.per_job or max(1, min(8, args.threads // 2))
    Worker(server, binary, args.threads, per_job).loop()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nBeendet.")
