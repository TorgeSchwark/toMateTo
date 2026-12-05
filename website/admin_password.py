#!/usr/bin/env python3
"""Das Passwort der Admin-Seite setzen (Benutzer: admin). Wirkt sofort, ohne
Neustart.

    python3 admin_password.py            fragt zweimal danach (Eingabe unsichtbar)
    python3 admin_password.py --remove   entfernt es wieder

Gespeichert wird nur ein Fingerabdruck (scrypt), nie das Passwort selbst, in
<Laufzeit>/data/admin.hash. Ist TOMATETO_ADMIN_PASSWORD gesetzt, gilt das
zusaetzlich.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys

import config
from accounts import MAX_PASSWORD, MIN_PASSWORD, hash_password


def hash_file(runtime):
    return runtime / "data" / "admin.hash"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--remove", action="store_true")
    args = parser.parse_args()
    target = hash_file(config.runtime_dir())
    if args.remove:
        target.unlink(missing_ok=True)
        print("Entfernt. Die Admin-Seite ist gesperrt (falls kein TOMATETO_ADMIN_PASSWORD gesetzt ist).")
        return 0
    first = getpass.getpass(f"Neues Admin-Passwort (mindestens {MIN_PASSWORD} Zeichen): ")
    if not MIN_PASSWORD <= len(first) <= MAX_PASSWORD:
        print(f"Es braucht {MIN_PASSWORD} bis {MAX_PASSWORD} Zeichen. Nichts geändert.")
        return 1
    if getpass.getpass("Noch einmal: ") != first:
        print("Die Eingaben sind verschieden. Nichts geändert.")
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".new")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(hash_password(first) + "\n")
    os.replace(temporary, target)
    print("Gespeichert. Admin-Seite: /admin, Benutzer admin.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
