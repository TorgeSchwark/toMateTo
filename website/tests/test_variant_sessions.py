#!/usr/bin/env python3
"""Sitzungen der Spiel-Engine: liegengelassene Partien duerfen keinen Prozess behalten.

    python3 tests/test_variant_sessions.py

Statt vplay laeuft ein kleines Python-Programm, das wie `vplay --serve` die Regeln liest und auf jede
weitere Zeile mit einer JSON-Antwort antwortet. Geprueft wird die Verwaltung (variant_engine.py), nicht die Suche.
"""

from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import variant_engine  # noqa: E402

FAKE_SERVE = [sys.executable, "-c",
              "import sys\nsys.stdin.readline()\nfor line in sys.stdin:\n    print('{\"ok\": true}', flush=True)"]


def wait_until(condition, seconds: float = 8.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


class IdleSessions(unittest.TestCase):
    def setUp(self):
        self.engine = variant_engine.VariantEngine(Path("/nicht/vorhanden"))
        self.addCleanup(self.engine.close_all)
        # der Faden soll nach dem Test nicht weiter im Sekundentakt laufen
        self.addCleanup(setattr, self.engine, "reap_interval", 3600.0)

    def open(self, key, identity=("netz",)):
        return self.engine._session(key, identity, FAKE_SERVE, "regeln")

    def test_idle_sessions_are_closed_and_fresh_ones_stay(self):
        old, fresh = self.open("alt"), self.open("neu")
        old.last_used -= 1000
        self.assertEqual(self.engine.close_idle(), 1)
        self.assertIsNotNone(old.process.poll(), "der Prozess der alten Partie muss beendet sein")
        self.assertIsNone(fresh.process.poll(), "die frische Sitzung bleibt")
        self.assertEqual(list(self.engine._sessions), ["neu"])
        self.assertEqual(self.engine.close_idle(), 0)

    def test_nothing_to_do_without_sessions(self):
        self.assertEqual(self.engine.close_idle(), 0)

    def test_using_a_session_counts_as_activity(self):
        session = self.open("partie")
        session.last_used -= 1000
        self.assertIs(self.open("partie"), session, "dieselbe Sitzung wird weiterbenutzt")
        self.assertEqual(self.engine.close_idle(), 0)
        session.last_used -= 1000
        session.ask("go 1 stark history 0", 10.0)  # eine Antwort setzt die Uhr neu
        self.assertEqual(self.engine.close_idle(), 0)
        self.assertIsNone(session.process.poll())

    def test_a_session_that_was_closed_comes_back_with_the_next_move(self):
        first = self.open("partie")
        first.last_used -= 1000
        self.engine.close_idle()
        second = self.open("partie")
        self.assertIsNot(second, first)
        self.assertEqual(second.ask("go 1 stark history 0", 10.0), {"ok": True})

    def test_the_limit_can_be_given(self):
        session = self.open("partie")
        time.sleep(0.05)
        self.assertEqual(self.engine.close_idle(3600), 0)
        self.assertEqual(self.engine.close_idle(0.01), 1)
        self.assertIsNotNone(session.process.poll())

    def test_background_thread_ends_forgotten_games_by_itself(self):
        self.engine.reap_interval = 0.05
        self.engine.session_idle_seconds = 0.3
        session = self.open("vergessen")
        thread = self.engine._reaper
        self.assertIsNotNone(thread)
        self.assertTrue(wait_until(lambda: session.process.poll() is not None),
                        "der Prozess der vergessenen Partie wird ohne weiteren Zugriff beendet")
        self.assertEqual(self.engine._sessions, {})
        self.open("zweite")
        self.assertIs(self.engine._reaper, thread, "ein einziger Faden je Engine")
        self.assertTrue(thread.is_alive())

    def test_no_thread_before_the_first_session(self):
        self.assertIsNone(self.engine._reaper)
        self.assertEqual([t for t in threading.enumerate() if t is self.engine._reaper], [])

    def test_busy_session_is_not_closed_while_it_answers(self):
        """Eine Sitzung, die gerade rechnet, hat die Uhr frisch: auch ein sehr kurzes Limit trifft sie nicht,
        solange die Antwort nicht laenger als das Limit ausbleibt (hier: sofortige Antwort, Limit ausreichend)."""
        session = self.open("partie")
        session.ask("go 1 stark history 0", 10.0)
        self.assertEqual(self.engine.close_idle(5.0), 0)
        self.assertIsNone(session.process.poll())


if __name__ == "__main__":
    unittest.main(verbosity=1)
