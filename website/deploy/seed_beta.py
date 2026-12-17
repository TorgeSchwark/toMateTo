#!/usr/bin/env python3
"""Die Spiele einer Vorschau fuellen (siehe install_beta.sh): Originale von einer anderen Seite uebernehmen.

    python3 deploy/seed_beta.py --export LAUFZEIT > spiele.json     auf dem PC, liest nur
    python3 deploy/seed_beta.py spiele.json                         im Ordner website der Vorschau

Uebernommen werden nur die Originale (original = 1, nicht eingebaut). Sie gehoeren niemandem: Konten
kommen nicht mit. Ein Spiel, dessen Name es schon gibt, bleibt unberuehrt. Danach den Dienst neu
starten. Raetsel liest die Vorschau selbst aus website/puzzles (TOMATETO_PUZZLES_DIR), Turniere
liegen als Dateien unter runtime/tournament*.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def export_games(runtime: Path) -> list:
    source = sqlite3.connect(f"file:{Path(runtime) / 'data' / 'tomateto.db'}?mode=ro", uri=True)
    source.row_factory = sqlite3.Row
    rows = source.execute("SELECT id, name, definition, created FROM variants "
                          "WHERE original = 1 AND builtin = 0 ORDER BY id").fetchall()
    return [dict(row) for row in rows]


def import_games(games: list) -> None:
    import config
    from db import Database

    database = Database(config.runtime_dir() / "data" / "tomateto.db")
    for game in games:
        with database.transaction() as db:
            if db.execute("SELECT 1 FROM variants WHERE name = ?", (game["name"],)).fetchone():
                print(f"{game['name']}: gibt es schon")
                continue
            taken = db.execute("SELECT 1 FROM variants WHERE id = ?", (game["id"],)).fetchone()
            db.execute("INSERT INTO variants (id, name, definition, created, builtin, owner_id, original) "
                       "VALUES (?, ?, ?, ?, 0, NULL, 1)",
                       (None if taken else game["id"], game["name"], game["definition"], game["created"]))
            print(f"{game['name']}: eingespielt")


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--export":
        json.dump(export_games(Path(sys.argv[2])), sys.stdout, ensure_ascii=False, indent=1)
        return 0
    if len(sys.argv) == 2 and not sys.argv[1].startswith("-"):
        import_games(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
