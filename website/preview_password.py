#!/usr/bin/env python3
"""Passwort der Vorschau festlegen (siehe preview_gate.py).

    python3 preview_password.py            fragt zweimal nach dem Passwort
    python3 preview_password.py --stdin    liest es aus der Standardeingabe (eine Zeile)

Ausgegeben wird die Zeile fuer die Umgebungsdatei der Vorschau, z.B.
/etc/tomateto-beta.env. Gespeichert wird nur die scrypt-Pruefsumme, nie das Passwort.
Danach den Dienst neu starten:  sudo systemctl restart tomateto-beta
"""

from __future__ import annotations

import argparse
import getpass
import sys

from accounts import hash_password

MIN_LENGTH = 8


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stdin", action="store_true", help="Passwort aus der Standardeingabe lesen")
    args = parser.parse_args()
    if args.stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("Passwort der Vorschau: ")
        if getpass.getpass("Noch einmal: ") != password:
            print("Die beiden Eingaben sind verschieden.", file=sys.stderr)
            return 1
    if len(password) < MIN_LENGTH:
        print(f"Bitte mindestens {MIN_LENGTH} Zeichen.", file=sys.stderr)
        return 1
    # einfache Anfuehrungszeichen: das "$" der Pruefsumme bleibt in der Shell und in systemd wie es ist
    print(f"TOMATETO_PREVIEW_PASSWORD_HASH='{hash_password(password)}'")
    return 0


if __name__ == "__main__":
    sys.exit(main())
