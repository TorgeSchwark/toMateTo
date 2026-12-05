#!/usr/bin/env python3
"""Die Top-Spiele der Bestenliste fuer das Nachttraining ausgeben.

    python3 export_top.py [--count 3] [--strict]

Ausgabe (JSON, stdout): je Spiel Rang, Regeln (Format von vmg_cli), Spiel- und
Figurennamen - nur das Spiel selbst. Konten, Besitzer, Stimmen und Wertungen
verlassen den Rechner nicht. Gibt es weniger als --count Spiele mit genug
Stimmen, werden die naechstbesten dazugenommen ("ranked": false); --strict
laesst das weg. deploy/train_top3.py ruft dieses Programm per SSH auf.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import config  # noqa: E402
from db import Database  # noqa: E402
from ratings import TOP_COUNT, VOTE_AGE_SECONDS, Ratings  # noqa: E402
from storage import Storage  # noqa: E402

FORMAT = 1


def export(runtime: Path, count: int, fill: bool, vote_age: int | None = None) -> dict:
    path = runtime / "data" / "tomateto.db"
    if not path.is_file():
        raise SystemExit(f"Keine Website-Datenbank: {path}")
    database = Database(path)
    if vote_age is None:  # dieselbe Wartezeit wie der Server (er merkt sie sich)
        stored = Storage(database).get_setting("vote_age")
        vote_age = int(stored) if stored.isdigit() else VOTE_AGE_SECONDS
    return {"format": FORMAT, "created": int(time.time()),
            "games": Ratings(database, vote_age=vote_age).export_games(count, fill)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runtime", type=Path, default=None, help="Daten der Website (sonst website/runtime)")
    parser.add_argument("--count", type=int, default=TOP_COUNT)
    parser.add_argument("--strict", action="store_true", help="nur Spiele mit genug Stimmen")
    parser.add_argument("--vote-age", type=int, help="Wartezeit neuer Konten in Sekunden (sonst wie der Server)")
    args = parser.parse_args()
    if not 1 <= args.count <= 20:
        parser.error("--count: 1 bis 20")
    runtime = (args.runtime or config.runtime_dir()).resolve()
    print(json.dumps(export(runtime, args.count, not args.strict, args.vote_age), ensure_ascii=False))


if __name__ == "__main__":
    main()
