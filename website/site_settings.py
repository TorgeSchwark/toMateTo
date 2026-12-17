"""Was der Betreiber auf der Admin-Seite einstellt. Gespeichert wird in der
Tabelle settings. Ohne Eintrag gilt der Wert vom Start (Umgebungsvariable oder
Vorgabe). Alles wirkt sofort, ohne Neustart."""

from __future__ import annotations

from errors import ApiError
from storage import Storage

# Name -> (kleinster, groesster erlaubter Wert)
NUMBERS = {"max_engine_games": (1, 12), "max_matches": (1, 500), "engine_idle_minutes": (1, 120), "claim_hours": (1, 720)}
SWITCHES = ("registration_open", "pondering", "idle_training", "auto_limits")
# Name -> hoechste Laenge
# Name -> erlaubte Werte
CHOICES = {"compute_mode": ("local", "remote_first", "remote_only")}
TEXTS = {"notice": 300, "impressum": 4000, "privacy": 30000}


class SiteSettings:
    def __init__(self, storage: Storage, defaults: dict):
        self.storage = storage
        self.defaults = {**{name: "" for name in TEXTS}, "registration_open": True, "auto_limits": False,
                         "compute_mode": "local", **defaults}

    def stored(self, name: str):
        """Der gespeicherte Wert, oder None, wenn nie etwas gespeichert wurde."""
        text = self.storage.get_setting("site." + name)
        if name in TEXTS:
            return text if text else None
        if not text:
            return None
        if name in CHOICES:
            return text if text in CHOICES[name] else None
        if name in SWITCHES:
            return text == "1"
        try:
            low, high = NUMBERS[name]
            return min(max(int(text), low), high)
        except ValueError:
            return None

    def get(self, name: str):
        value = self.stored(name)
        return self.defaults.get(name) if value is None else value

    def all(self) -> dict:
        return {name: self.get(name) for name in (*NUMBERS, *SWITCHES, *CHOICES, *TEXTS)}

    def save(self, changes: dict) -> None:
        """Nur die genannten Werte. Erst alles pruefen, dann alles speichern."""
        prepared = {}
        for name, value in changes.items():
            if name in NUMBERS:
                low, high = NUMBERS[name]
                if type(value) is not int or not low <= value <= high:
                    raise ApiError(400, "invalid setting")
                prepared[name] = str(value)
            elif name in SWITCHES:
                if type(value) is not bool:
                    raise ApiError(400, "invalid setting")
                prepared[name] = "1" if value else "0"
            elif name in CHOICES:
                if value not in CHOICES[name]:
                    raise ApiError(400, "invalid setting")
                prepared[name] = value
            elif name in TEXTS:
                if not isinstance(value, str) or len(value) > TEXTS[name]:
                    raise ApiError(400, "invalid setting")
                cleaned = "".join(c for c in value.replace("\r\n", "\n") if c == "\n" or c.isprintable())
                prepared[name] = cleaned.strip()
            else:
                raise ApiError(400, "invalid setting")
        for name, text in prepared.items():
            self.storage.set_setting("site." + name, text)
