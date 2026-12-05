"""Analyse fuer Schach: ein eigenes Programm (runtime/bin/analyse_uci, gebaut mit
`python3 deploy_engine.py analysis`) mit den Netzen einer installierten
NNUE-Version. Die spielenden Engine-Versionen bleiben unveraendert."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from engine_pool import EngineError, EngineVersion, UciProcess, list_versions, read_active

NOT_INSTALLED = "Die Analyse für Schach ist noch nicht installiert (python3 deploy_engine.py analysis)."
MAX_PROCESSES = 2  # je NNUE-Version einer (je 150-300 MB RAM)


def analyst_version(version: EngineVersion, binary: Path) -> EngineVersion:
    """Die Netze (und Tablebases) von `version`, gerechnet vom Analyseprogramm."""
    return EngineVersion(id=version.id, directory=version.directory,
                         command=(str(binary), *version.command[1:]), name=version.name, note=version.note,
                         type=version.type, created=version.created, arch=version.arch)


class ChessAnalyst:
    def __init__(self, runtime: Path):
        self.runtime = Path(runtime)
        self.binary = self.runtime / "bin" / "analyse_uci"
        self._processes: dict = {}  # id -> (Dateistand des Programms, UciProcess)
        self._lock = threading.Lock()  # eine Analyse zur Zeit je Rechner

    def _arch(self) -> str:
        try:
            return str(json.loads((self.runtime / "bin" / "analyse_uci.json").read_text(encoding="utf-8"))["arch"])
        except (OSError, ValueError, KeyError):
            return ""

    def versions(self) -> dict:
        """Installierte NNUE-Versionen, deren Netze das Programm lesen kann."""
        arch = self._arch()
        if not arch or not self.binary.is_file():
            return {}
        return {key: v for key, v in list_versions(self.runtime / "engines").items()
                if v.type == "nnue" and v.arch == arch}

    def default_version(self) -> str | None:
        """Die aktive Version, wenn sie passt, sonst die neueste passende."""
        versions = self.versions()
        active = read_active(self.runtime)
        if active in versions:
            return active
        newest = sorted(versions.values(), key=lambda v: (v.created, v.id), reverse=True)
        return newest[0].id if newest else None

    def analyse(self, fen: str, movetime_ms: int, lines: int, engine_id: str | None = None) -> dict:
        """{"engine_id", "engine_name", "lines": [...]} - siehe UciProcess.analyse."""
        versions = self.versions()
        engine_id = engine_id if engine_id in versions else self.default_version()
        if engine_id is None:
            raise EngineError(NOT_INSTALLED)
        version = versions[engine_id]
        with self._lock:
            stamp = os.stat(self.binary).st_mtime_ns
            known = self._processes.pop(engine_id, None)
            if known and (known[0] != stamp or not known[1].alive()):
                known[1].close()
                known = None
            process = known[1] if known else UciProcess(analyst_version(version, self.binary))
            try:
                found = process.analyse(fen, movetime_ms, lines)
            except EngineError:
                process.close()
                raise
            self._processes[engine_id] = (stamp, process)  # zuletzt benutzt steht hinten
            while len(self._processes) > MAX_PROCESSES:
                self._processes.pop(next(iter(self._processes)))[1].close()
        return {"engine_id": engine_id, "engine_name": version.name, "lines": found}

    def close(self) -> None:
        with self._lock:
            processes, self._processes = list(self._processes.values()), {}
        for _, process in processes:
            process.close()
