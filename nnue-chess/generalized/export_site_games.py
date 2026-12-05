#!/usr/bin/env python3
"""Exportiert die auf der Website gespeicherten Spiele als Eingabe fuer das
generalisierte NNUE (nur lesend; es werden nur die Spielregeln gelesen, keine
Kontodaten).

    python3 export_site_games.py [--runtime ../../website/runtime] [--out games]

Schreibt je Spiel games/<nummer>_<name>.txt (Regeln) und .names (Figurennamen).
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WEBSITE = HERE.parent.parent / "website"
sys.path.insert(0, str(WEBSITE))

import variants  # noqa: E402  (dieselbe Uebersetzung wie auf der Website)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runtime", type=Path, default=WEBSITE / "runtime")
    parser.add_argument("--out", type=Path, default=HERE / "games")
    args = parser.parse_args()
    database = args.runtime / "data" / "tomateto.db"
    if not database.exists():
        sys.exit(f"Keine Website-Datenbank: {database}")
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    rows = connection.execute("SELECT id, definition FROM variants ORDER BY id").fetchall()
    connection.close()
    args.out.mkdir(parents=True, exist_ok=True)
    for number, text in rows:
        definition = variants.normalize(json.loads(text))
        slug = re.sub(r"[^A-Za-z0-9]+", "_", definition["name"]).strip("_")[:40] or "spiel"
        target = args.out / f"{number}_{slug}.txt"
        target.write_text(variants.to_protocol(definition) + "\n", encoding="utf-8")
        names = ",".join(p["name"].replace(",", " ") for p in definition["pieces"])
        target.with_suffix(".names").write_text(names + "\n", encoding="utf-8")
        print(f"{target.name}: {definition['width']}x{definition['height']}, Figuren: {names}")


if __name__ == "__main__":
    main()
