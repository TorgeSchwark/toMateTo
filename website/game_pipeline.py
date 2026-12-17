#!/usr/bin/env python3
"""Ein Spiel zum Original-Spiel ausbauen: alles, was Aufwand macht, in einem Befehl.

    python3 game_pipeline.py status                 was hat welches Spiel?
    python3 game_pipeline.py run "10x10 Chess"      alle Stufen fuer ein Spiel
    python3 game_pipeline.py run "lepetite" --steps original,puzzles
    python3 game_pipeline.py run "lepetite" --dry-run   nur anzeigen, was liefe

Stufen (Standard: alle, in dieser Reihenfolge):
  original    Spiel als Original markieren - erst dann zeigt die Website Raetsel und Turnier
  training    Self-Play-Training mit Netz und Fokus-Netz (nnue-chess/generalized/pipeline.py)
  insights    Einblicke fuer die Seite "Figuren entdecken"
  puzzles     Raetsel (Matt in 1 bis 3, eindeutig) nach website/puzzles/<Spiel>.json
  tournament  Engine-Turnier der Startseite nach <runtime>/tournament-<kurzname>

Alles ist fortsetzbar. Die rechenintensiven Stufen laufen nur auf einem starken Rechner:
auf dem Raspberry Pi (TOMATETO_TRAINING_ALLOWED=0) werden sie verweigert. Danach: Dateien
auf den Server bringen (deploy_site.py / deploy_engine.py variants --nets-only).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import config
import variants
from variant_engine import VariantEngine

HERE = Path(__file__).resolve().parent
PIPELINE = HERE.parent / "nnue-chess" / "generalized" / "pipeline.py"
STEPS = ("original", "training", "insights", "puzzles", "tournament")
HEAVY = {"training", "insights", "puzzles", "tournament"}


def database() -> sqlite3.Connection:
    from db import Database  # legt fehlende Spalten an (auch in einer alten Datenbank)
    Database(config.runtime_dir() / "data" / "tomateto.db")
    return sqlite3.connect(config.runtime_dir() / "data" / "tomateto.db", timeout=30)


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())[:30] or "spiel"


def games() -> list:
    with database() as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT id, name, builtin, original, definition FROM variants ORDER BY id")]


def puzzle_count(name: str) -> int:
    path = HERE / "puzzles" / (re.sub(r"[^A-Za-z0-9]", "_", name) + ".json")
    try:
        return len(json.loads(path.read_text(encoding="utf-8"))["puzzles"])
    except (OSError, ValueError, KeyError):
        return 0


def tournament_state(name: str) -> str:
    runtime = config.runtime_dir()
    for folder in [runtime / "tournament"] + sorted(runtime.glob("tournament-*")):
        if folder.name.endswith("-work"):
            continue
        try:
            index = json.loads((folder / "index.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if index.get("title") == name:
            return f"{len(index.get('games', []))} Partien"
    return "–"


def status() -> None:
    engine = VariantEngine(config.runtime_dir())
    print(f"{'Spiel':<26}{'Original':<10}{'Training':<18}{'Einblicke':<11}{'Rätsel':<8}Turnier")
    for game in games():
        definition = json.loads(game["definition"])
        if game["builtin"]:
            train, insights = "(Standardschach)", ""
            name = "Standardschach"
        else:
            info = engine.training(variants.to_protocol(variants.normalize(definition, one_king=True)))
            train = f"{info['rounds']} Runden" if info["trained"] else "–"
            insights = "ja" if info["insights"] else "–"
            name = game["name"]
        original = "ja" if game["builtin"] or game["original"] else "–"
        print(f"{name:<26}{original:<10}{train:<18}{insights:<11}{puzzle_count(name) or '–'!s:<8}{tournament_state(name)}")


def run_step(step: str, name: str, args, builtin: bool) -> list | None:
    """Der Befehl einer Stufe, oder None, wenn sie keinen braucht."""
    game = ["--standard"] if builtin else ["--site-game", name]
    if step == "training":
        return [sys.executable, "-u", str(PIPELINE), *game, "--publish", "--runtime", str(config.runtime_dir()),
                "--iterations", str(args.rounds), "--patience", "6", "--threads", str(args.threads)]
    if step == "insights":
        return [sys.executable, "-u", str(PIPELINE), *game, "--insights", "--runtime", str(config.runtime_dir())]
    if step == "puzzles":
        # Matt- und Material-Raetsel (je etwa die Haelfte)
        return [sys.executable, "-u", str(HERE / "puzzle_build.py"), *(["--standard"] if builtin else ["--game", name]),
                "--count", str(args.puzzles), "--minutes", str(args.minutes), "--kind", "both"]
    if step == "tournament":
        return [sys.executable, "-u", str(HERE / "tournament_build.py"), "--game", name,
                "--out", str(config.runtime_dir() / ("tournament" if args.main else f"tournament-{slug(name)}"))]
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    run = sub.add_parser("run")
    run.add_argument("game", help="Name des Spiels (wie auf der Website)")
    run.add_argument("--steps", default=",".join(STEPS), help="Komma-getrennt, Standard: alle")
    run.add_argument("--rounds", type=int, default=10, help="Trainingsrunden je Aufruf")
    run.add_argument("--threads", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    run.add_argument("--puzzles", type=int, default=60, help="Anzahl Raetsel")
    run.add_argument("--minutes", type=float, default=30, help="Zeitgrenze fuer die Raetsel")
    run.add_argument("--main", action="store_true", help="Turnier ist das Haupt-Turnier der Startseite")
    run.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.command == "status":
        status()
        return

    steps = [s.strip() for s in args.steps.split(",") if s.strip()]
    unknown = [s for s in steps if s not in STEPS]
    if unknown:
        sys.exit(f"Unbekannte Stufe: {', '.join(unknown)} (moeglich: {', '.join(STEPS)})")
    steps.sort(key=STEPS.index)
    match = [g for g in games() if g["name"] == args.game or (g["builtin"] and args.game in ("Standardschach", "standard"))]
    if len(match) != 1:
        sys.exit(f"Das Spiel „{args.game}“ gibt es {len(match)}-mal - gebraucht wird genau eines.")
    game = match[0]
    if (HEAVY & set(steps)) and os.environ.get("TOMATETO_TRAINING_ALLOWED") == "0" and not args.dry_run:
        sys.exit("Auf diesem Rechner ist Training gesperrt (TOMATETO_TRAINING_ALLOWED=0) - "
                 "bitte auf dem PC ausfuehren und die Ergebnisse hochladen.")
    for step in steps:
        print(f"== {step}", flush=True)
        if step == "original":
            if game["builtin"]:
                print("   Standardschach ist immer ein Original.")
            elif not args.dry_run:
                with database() as db:
                    db.execute("UPDATE variants SET original = 1 WHERE id = ?", (game["id"],))
                print("   markiert.")
            else:
                print("   wuerde als Original markiert.")
            continue
        command = run_step(step, game["name"], args, bool(game["builtin"]))
        print("   " + " ".join(command), flush=True)
        if not args.dry_run:
            done = subprocess.run(command, cwd=HERE)
            if done.returncode != 0:
                sys.exit(f"Stufe {step} schlug fehl (Code {done.returncode}).")
    print("Fertig. Zum Veroeffentlichen: Rätsel/Turnier-Dateien und Netze auf den Server bringen "
          "(deploy_site.py, deploy_engine.py variants --nets-only).")


if __name__ == "__main__":
    main()
