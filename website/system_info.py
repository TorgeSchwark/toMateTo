"""Wie es dem Rechner geht, fuer die Admin-Seite. Was es auf einem Rechner
nicht gibt (z. B. vcgencmd ausserhalb des Pi), fehlt einfach."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path

# Bits von "vcgencmd get_throttled"
THROTTLE_BITS = {0: "Unterspannung", 1: "Takt begrenzt", 2: "gedrosselt", 3: "Temperaturgrenze",
                 16: "Unterspannung seit dem Start", 17: "Takt begrenzt seit dem Start",
                 18: "gedrosselt seit dem Start", 19: "Temperaturgrenze seit dem Start"}


def _read(path: str) -> str:
    try:
        return Path(path).read_text()
    except OSError:
        return ""


def temperature() -> float | None:
    text = _read("/sys/class/thermal/thermal_zone0/temp").strip()
    return round(int(text) / 1000, 1) if text.isdigit() else None


def memory() -> dict:
    values = {}
    for line in _read("/proc/meminfo").splitlines():
        name, _, rest = line.partition(":")
        if rest.split()[:1] and rest.split()[0].isdigit():
            values[name] = int(rest.split()[0]) * 1024
    total, free = values.get("MemTotal"), values.get("MemAvailable")
    return {"total": total, "used": total - free} if total and free is not None else {}


def throttled() -> list | None:
    """Was die Stromversorgung bzw. Kuehlung meldet; None: nicht feststellbar."""
    tool = shutil.which("vcgencmd")
    if not tool:
        return None
    try:
        text = subprocess.run([tool, "get_throttled"], capture_output=True, text=True, timeout=3).stdout
        flags = int(text.strip().split("=")[1], 16)
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None
    return [label for bit, label in THROTTLE_BITS.items() if flags >> bit & 1]


def snapshot(folder: Path) -> dict:
    disk = shutil.disk_usage(folder)
    uptime = _read("/proc/uptime").split()
    try:
        load = [round(value, 2) for value in os.getloadavg()]
    except (OSError, AttributeError):
        load = []
    return {"host": platform.node(), "cores": os.cpu_count(), "load": load, "temperature": temperature(),
            "throttled": throttled(), "memory": memory(), "disk": {"total": disk.total, "free": disk.free},
            "uptime": int(float(uptime[0])) if uptime else None}
