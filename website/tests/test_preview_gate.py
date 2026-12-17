#!/usr/bin/env python3
"""Tests fuer preview_gate.py: Anmeldeformular, Cookie, Sperre nach falschen Passwoertern.

    python3 tests/test_preview_gate.py

Ein kleiner Testserver ruft preview_gate.allow() so auf wie server.py.
"""

from __future__ import annotations

import http.client
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

WEBSITE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(WEBSITE))

import preview_gate  # noqa: E402
from accounts import hash_password  # noqa: E402

PASSWORD = "ein-langes-test-passwort"
HASH = hash_password(PASSWORD)
SECRET = b"geheimer Inhalt"


def make_handler(gate):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _send(self, status, content_type, body, extra=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _client(self):
            return self.headers.get("X-Test-Client") or self.client_address[0]

        def _forwarded_scheme(self):
            return self.headers.get("X-Forwarded-Proto", "")

        def _serve(self):
            if preview_gate.allow(self, gate):
                if self.command == "POST":
                    self.rfile.read(int(self.headers.get("Content-Length", "0")))
                self._send(200, "text/plain; charset=utf-8", SECRET)

        do_GET = do_HEAD = do_POST = _serve

    return Handler


class GateTest(unittest.TestCase):
    password_hash = HASH

    def setUp(self):
        self.now = [1_000_000.0]
        self.gate = preview_gate.PreviewGate(self.password_hash, delay=0, clock=lambda: self.now[0])
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.gate))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, response, response.read()
        finally:
            connection.close()

    def login(self, password=PASSWORD, target="/", client="a"):
        body = urlencode({"password": password, "next": target})
        return self.request("POST", preview_gate.LOGIN_PATH, body,
                            {"Content-Type": "application/x-www-form-urlencoded", "X-Test-Client": client})

    def cookie_of(self, response):
        header = response.getheader("Set-Cookie") or ""
        return header.split(";")[0]


class WithPassword(GateTest):
    def test_without_login_nothing_is_served(self):
        status, response, body = self.request("GET", "/play", headers={"Accept": "text/html"})
        self.assertEqual(status, 401)
        self.assertIn(b"<form", body)
        self.assertIn(b'value="/play"', body)
        self.assertNotIn(SECRET, body)
        for method in ("GET", "POST"):
            status, _, body = self.request(method, "/api/status", body=b"{}" if method == "POST" else None,
                                           headers={"Accept": "application/json"})
            self.assertEqual(status, 401)
            self.assertEqual(body, b'{"error": "login required"}')

    def test_head_has_no_body(self):
        status, _, body = self.request("HEAD", "/", headers={"Accept": "text/html"})
        self.assertEqual((status, body), (401, b""))

    def test_wrong_password(self):
        status, response, body = self.login("falsch")
        self.assertEqual(status, 401)
        self.assertIn("Falsches Passwort".encode(), body)
        self.assertIsNone(response.getheader("Set-Cookie"))

    def test_right_password_sets_a_cookie_that_opens_the_site(self):
        status, response, _ = self.login(target="/play?game=3")
        self.assertEqual(status, 303)
        self.assertEqual(response.getheader("Location"), "/play?game=3")
        header = response.getheader("Set-Cookie")
        self.assertIn("HttpOnly", header)
        self.assertIn("SameSite=Lax", header)
        self.assertNotIn("Secure", header)  # ohne https (Heimnetz) wuerde der Browser es sonst verwerfen
        status, _, body = self.request("GET", "/play", headers={"Cookie": self.cookie_of(response)})
        self.assertEqual((status, body), (200, SECRET))
        status, _, body = self.request("POST", "/api/x", body=b"{}", headers={"Cookie": self.cookie_of(response)})
        self.assertEqual((status, body), (200, SECRET))

    def test_cookie_is_secure_behind_https_proxy(self):
        body = urlencode({"password": PASSWORD})
        _, response, _ = self.request("POST", preview_gate.LOGIN_PATH, body,
                                      {"Content-Type": "application/x-www-form-urlencoded", "X-Forwarded-Proto": "https"})
        self.assertIn("Secure", response.getheader("Set-Cookie"))

    def test_login_never_redirects_to_another_site(self):
        for target in ("//evil.example/x", "https://evil.example/", "/\\evil.example", "javascript:alert(1)", "",
                       "/ok\r\nSet-Cookie: x=1", preview_gate.LOGIN_PATH):
            status, response, _ = self.login(target=target)
            self.assertEqual((status, response.getheader("Location")), (303, "/"), target)

    def test_target_is_escaped_in_the_form(self):
        _, _, body = self.request("GET", '/"><script>alert(1)</script>', headers={"Accept": "text/html"})
        self.assertNotIn(b"<script>alert", body)

    def test_forged_and_expired_cookies_do_not_work(self):
        _, response, _ = self.login()
        good = self.cookie_of(response).split("=", 1)[1]
        expires, mac = good.split(".")
        for bad in ("", "x", f"{expires}.{'0' * len(mac)}", f"{int(expires) + 1}.{mac}", f".{mac}", f"{expires}.",
                    "²." + mac, "9" * 30 + "." + mac, expires + ".é" + mac[1:]):
            status, _, _ = self.request("GET", "/", headers={"Cookie": f"{preview_gate.COOKIE}={bad}"})
            self.assertEqual(status, 401, bad)
        self.now[0] += preview_gate.VALID_SECONDS + 1
        status, _, _ = self.request("GET", "/", headers={"Cookie": f"{preview_gate.COOKIE}={good}"})
        self.assertEqual(status, 401)

    def test_a_new_password_logs_everybody_out(self):
        _, response, _ = self.login()
        cookie = self.cookie_of(response)
        other = preview_gate.PreviewGate(hash_password("ein-anderes-passwort"), delay=0, clock=lambda: self.now[0])
        self.assertTrue(self.gate.cookie_ok(cookie.split("=", 1)[1]))
        self.assertFalse(other.cookie_ok(cookie.split("=", 1)[1]))

    def test_five_wrong_passwords_lock_the_sender_out(self):
        for number in range(5):
            self.assertEqual(self.login(f"falsch-{number}")[0], 401)
        status, response, body = self.login()  # auch das richtige Passwort wird jetzt nicht geprueft
        self.assertEqual(status, 429)
        self.assertIsNotNone(response.getheader("Retry-After"))
        self.assertIn("Zu viele".encode(), body)
        self.assertEqual(self.login(client="b")[0], 303)  # ein anderer Absender ist nicht betroffen

    def test_unauthenticated_post_does_not_confuse_the_connection(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request("POST", "/api/x", body=b"GET /secret HTTP/1.1\r\n\r\n",
                               headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            self.assertEqual(response.status, 401)
            response.read()
            connection.request("GET", "/", headers={"Accept": "text/html"})  # neue Verbindung, kein Mischmasch
            self.assertEqual(connection.getresponse().status, 401)
        finally:
            connection.close()

    def test_oversized_login_is_refused(self):
        status, _, _ = self.request("POST", preview_gate.LOGIN_PATH, b"x" * (preview_gate.MAX_FORM + 1),
                                    {"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 413)


class WithoutPassword(GateTest):
    password_hash = ""

    def test_everything_stays_locked(self):
        for method, path in (("GET", "/"), ("HEAD", "/"), ("POST", "/api/x")):
            status, _, _ = self.request(method, path, headers={"Accept": "text/html"})
            self.assertEqual(status, 503, (method, path))
        status, response, _ = self.login("")
        self.assertEqual(status, 503)
        self.assertIsNone(response.getheader("Set-Cookie"))
        self.assertFalse(self.gate.cookie_ok("1.2"))


class FromEnv(unittest.TestCase):
    def test_only_with_the_switch(self):
        self.assertIsNone(preview_gate.PreviewGate.from_env({}))
        self.assertIsNone(preview_gate.PreviewGate.from_env({"TOMATETO_PREVIEW_PASSWORD_HASH": HASH}))
        gate = preview_gate.PreviewGate.from_env({"TOMATETO_PREVIEW": "1", "TOMATETO_PREVIEW_PASSWORD_HASH": f" {HASH}\n"})
        self.assertTrue(gate.configured)
        self.assertFalse(preview_gate.PreviewGate.from_env({"TOMATETO_PREVIEW": "1"}).configured)


if __name__ == "__main__":
    unittest.main()
