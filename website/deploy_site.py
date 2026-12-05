#!/usr/bin/env python3
"""Neue Version der Website testen und ohne Ausfall online bringen.

    python3 deploy_site.py              testet alles (einige Minuten), dann umschalten
    python3 deploy_site.py --quick      nur die schnellen Pruefungen (unter 1 Minute)
    python3 deploy_site.py --rollback   zurueck zur Version davor
    python3 deploy_site.py --status     was laeuft gerade?

Die Seite bleibt die ganze Zeit online: Getestet wird eine Kopie mit eigenen
Testdaten. Erst wenn alles besteht, schaltet serve.py um. Schlaegt etwas fehl,
bleibt die laufende Version unveraendert.

Ohne laufendes serve.py wird die neue Version nur vorgemerkt; sie startet beim
naechsten Start.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import config
import releases

QUICK_PARTS = "pages,accounts,guests,tournament and about,own games,admin,statistics,launch,deploy without downtime"


def running(runtime: Path) -> dict:
    """Zustand von serve.py, {} wenn es nicht laeuft."""
    try:
        state = json.loads((runtime / "supervisor.json").read_text())
        os.kill(state["pid"], 0)
    except (OSError, ValueError, KeyError):
        return {}
    return state


def check(release: Path, repo: Path, quick: bool) -> bool:
    env = {**os.environ, "TOMATETO_REPO": str(repo), "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("TOMATETO_RUNTIME", None)  # die Tests nehmen ihre eigenen Daten
    for file in sorted(release.rglob("*.py")):
        try:
            compile(file.read_bytes(), str(file), "exec")
        except SyntaxError as error:
            print(f"Syntaxfehler: {error}")
            return False
    print("== alles uebersetzt?")
    if subprocess.run([sys.executable, "-B", "tests/test_i18n.py"], cwd=release, env=env).returncode != 0:
        return False
    command = [sys.executable, "-B", "tests/test_website.py"]
    if quick:
        command += ["--only", QUICK_PARTS]
    print(f"== Website-Tests ({'schnell' if quick else 'alle, einige Minuten'}), die Seite bleibt online")
    return subprocess.run(command, cwd=release, env=env).returncode == 0


def activate(runtime: Path, release: str) -> bool:
    current = releases.read_pointer(runtime)
    if current and current != release:
        releases.write_pointer(runtime, "previous", current)
    releases.write_pointer(runtime, "current", release)
    state = running(runtime)
    if not state:
        print(f"serve.py laeuft nicht: Version {release} startet beim naechsten Start.")
        return True
    os.kill(state["pid"], signal.SIGHUP)
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        time.sleep(0.5)
        now = running(runtime)
        if now and now["generation"] > state["generation"]:
            if now["result"] == "ok" and now["release"] == release:
                print(f"Version {release} ist online - ohne Unterbrechung.")
                return True
            print(f"Umschalten fehlgeschlagen: {now['result']}\nDie Version {now['release']} laeuft weiter.")
            return False
    print("serve.py hat nicht geantwortet - bitte das Serverprotokoll ansehen.")
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--quick", action="store_true", help="nur die schnellen Pruefungen")
    parser.add_argument("--rollback", action="store_true", help="zurueck zur Version davor")
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    runtime, repo = config.runtime_dir(), config.REPO_DIR

    if args.status:
        state = running(runtime)
        print(f"serve.py: {'laeuft, Version ' + state['release'] + ' (' + state['result'] + ')' if state else 'laeuft nicht'}")
        print(f"vorgemerkt: {releases.read_pointer(runtime) or '-'}, davor: "
              f"{releases.read_pointer(runtime, 'previous') or '-'}")
        return 0
    if args.rollback:
        previous = releases.read_pointer(runtime, "previous")
        if not previous:
            print("Es gibt keine fruehere Version.")
            return 1
        print(f"zurueck zur Version {previous}")
        return 0 if activate(runtime, previous) else 1

    release = releases.make_release(runtime)
    folder = releases.releases_dir(runtime) / release
    print(f"neue Version {release} aus {releases.SOURCE}")
    started = time.monotonic()
    if not check(folder, repo, args.quick):
        print(f"\nTests nicht bestanden - nichts umgeschaltet, die Seite laeuft unveraendert weiter.\n"
              f"(Die abgelehnte Version liegt in {folder}.)")
        return 1
    print(f"Tests bestanden ({time.monotonic() - started:.0f} s)")
    if not activate(runtime, release):
        return 1
    releases.prune(runtime)
    return 0


if __name__ == "__main__":
    sys.exit(main())
