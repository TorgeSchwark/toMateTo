"""Pfade. Alles Veraenderliche (Engine-Versionen, Datenbank, Builds) liegt im
Laufzeit-Verzeichnis - Standard website/runtime, aenderbar ueber die
Umgebungsvariable TOMATETO_RUNTIME."""

from __future__ import annotations

import os
from pathlib import Path

WEBSITE_DIR = Path(__file__).resolve().parent
# Eine Version unter runtime/releases/ liegt woanders: dann nennt TOMATETO_REPO
# den Projektordner (serve.py setzt es).
REPO_DIR = Path(os.environ.get("TOMATETO_REPO") or WEBSITE_DIR.parent).resolve()
STATIC_DIR = WEBSITE_DIR / "static"
MOVEGEN_SOURCE_DIR = REPO_DIR / "variant_movegen"
ADAPTER_SOURCE_DIR = WEBSITE_DIR / "engine_adapters"


def runtime_dir() -> Path:
    return Path(os.environ.get("TOMATETO_RUNTIME") or WEBSITE_DIR / "runtime").resolve()


EXE = ".exe" if os.name == "nt" else ""


def movegen_binary(runtime: Path) -> Path:
    return runtime / "bin" / ("vmg_cli" + EXE)
