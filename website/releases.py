"""Versionen der Website.

Die laufende Seite kommt nie aus dem Quellordner, sondern aus einer
eingefrorenen Kopie unter <Laufzeit>/releases/<Nummer>/. So kann man am Code
arbeiten, ohne die Seite zu verstellen, neue Versionen erst testen und mit
einem Schritt umschalten (deploy_site.py) oder zurueckgehen.

    releases/current    Nummer der Version, die laufen soll
    releases/previous   die davor (fuer --rollback)
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
FOLDERS = ("static", "engine_adapters", "deploy")
FILES = ("README.md", "tests/test_website.py", "tests/test_i18n.py")
KEEP = 5


def releases_dir(runtime: Path) -> Path:
    return runtime / "releases"


def read_pointer(runtime: Path, name: str = "current") -> str:
    try:
        value = (releases_dir(runtime) / name).read_text().strip()
    except OSError:
        return ""
    return value if value and (releases_dir(runtime) / value / "server.py").is_file() else ""


def write_pointer(runtime: Path, name: str, value: str) -> None:
    folder = releases_dir(runtime)
    temporary = folder / f".{name}.new"
    temporary.write_text(value + "\n")
    os.replace(temporary, folder / name)  # in einem Schritt: nie halb geschrieben


def make_release(runtime: Path, source: Path = SOURCE) -> str:
    """Kopiert den Quellstand in eine neue Version und gibt ihre Nummer zurueck.
    Die laufende Seite merkt davon nichts."""
    folder = releases_dir(runtime)
    folder.mkdir(parents=True, exist_ok=True)
    release = time.strftime("%Y%m%d-%H%M%S")
    number = 2
    while (folder / release).exists():
        release = f"{time.strftime('%Y%m%d-%H%M%S')}-{number}"
        number += 1
    target = folder / release
    ignore = shutil.ignore_patterns("__pycache__")
    target.mkdir()
    for name in FOLDERS:
        shutil.copytree(source / name, target / name, ignore=ignore)
    for file in sorted(source.glob("*.py")):
        shutil.copy2(file, target / file.name)
    (target / "tests").mkdir()
    for name in FILES:
        if (source / name).is_file():
            shutil.copy2(source / name, target / name)
    return release


def prune(runtime: Path, keep: int = KEEP) -> list:
    """Loescht alte Versionen; die laufende und die davor bleiben immer."""
    folder = releases_dir(runtime)
    protected = {read_pointer(runtime, "current"), read_pointer(runtime, "previous")}
    versions = sorted((p for p in folder.iterdir() if p.is_dir() and (p / "server.py").is_file()),
                      key=lambda p: p.name, reverse=True)
    removed = []
    for old in versions[keep:]:
        if old.name not in protected:
            shutil.rmtree(old)
            removed.append(old.name)
    return removed
