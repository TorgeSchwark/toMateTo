"""Sperre fuer die Admin-Anmeldung nach falschen Passwoertern.

Je Absender: nach `failures` verschiedenen falschen Passwoertern in `window`
Sekunden wird `lock` Sekunden lang gar nicht mehr geprueft, auch nicht das
richtige. Dasselbe falsche Passwort zaehlt nur einmal: Ein Browser, der ein
altes gespeichert hat, schickt es mit jeder Anfrage mit, und beim Raten nuetzt
eine Wiederholung nichts.

Dazu eine Grenze ueber alle Absender (wer von vielen Adressen aus raet): Ist
sie erreicht, kommen nur noch Absender durch, die sich in den letzten 30 Tagen
schon richtig angemeldet haben. So sperrt ein Angreifer nicht den Besitzer aus.

Alles liegt nur im Arbeitsspeicher: nach einem Neustart ist die Sperre weg.
Das ist in Ordnung, denn neu starten kann nur, wer ohnehin auf dem Rechner ist.
"""

from __future__ import annotations

import collections
import threading
import time

TRUST_SECONDS = 30 * 24 * 3600
DAY = 24 * 3600


class AdminGuard:
    def __init__(self, failures: int = 5, window: float = 900, lock: float = 900,
                 total_failures: int = 40, total_window: float = 3600, clock=time.monotonic):
        self.failures, self.window, self.lock_seconds = failures, window, lock
        self.total_failures, self.total_window = total_failures, total_window
        self.clock = clock
        self._lock = threading.Lock()
        self._recent: dict = {}                    # Absender -> {Pruefsumme: Zeit des Fehlversuchs}
        self._locked: dict = {}                    # Absender -> gesperrt bis
        self._trusted: dict = {}                   # Absender -> letzte richtige Anmeldung
        self._all: collections.deque = collections.deque()   # Zeiten aller Fehlversuche (24 h)

    def _prune(self, now: float) -> None:
        while self._all and self._all[0] <= now - max(DAY, self.total_window):
            self._all.popleft()
        for client in [c for c, until in self._locked.items() if until <= now]:
            del self._locked[client]
        if len(self._recent) > 20000:  # Speicher begrenzen
            self._recent.clear()
        if len(self._trusted) > 1000:
            self._trusted.clear()

    def wait_seconds(self, client: str) -> int:
        """0: das Passwort darf geprueft werden, sonst so lange noch gesperrt."""
        with self._lock:
            now = self.clock()
            self._prune(now)
            if client in self._locked:
                return max(1, int(self._locked[client] - now))
            if self._trusted.get(client, -TRUST_SECONDS * 2) > now - TRUST_SECONDS:
                return 0
            recent = [t for t in self._all if t > now - self.total_window]
            if len(recent) >= self.total_failures:
                return max(1, int(recent[-self.total_failures] + self.total_window - now))
            return 0

    def failure(self, client: str, attempt: str) -> None:
        """`attempt`: Pruefsumme dessen, was falsch war (nur im Speicher)."""
        with self._lock:
            now = self.clock()
            events = self._recent.setdefault(client, {})
            for old in [key for key, when in events.items() if when <= now - self.window]:
                del events[old]
            if attempt in events:
                return
            events[attempt] = now
            self._all.append(now)
            if len(events) >= self.failures:
                self._locked[client] = now + self.lock_seconds
                events.clear()

    def success(self, client: str) -> None:
        with self._lock:
            self._recent.pop(client, None)
            self._trusted[client] = self.clock()

    def status(self) -> dict:
        """Fuer die Admin-Seite (ohne Adressen)."""
        with self._lock:
            now = self.clock()
            self._prune(now)
            return {"failures_24h": sum(1 for t in self._all if t > now - DAY), "locked_now": len(self._locked)}
