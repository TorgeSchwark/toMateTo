"""Gemeinsame Fixtures der Black-Box-Tests.

Die Tests kennen nur das, was ein Mensch von außen sieht: die README
(Spezifikation) und die Bedienoberfläche im Browser. Der Server wird für jeden
Testlauf in ein eigenes temporäres Verzeichnis kopiert und startet dort mit
leerer Datenbank, damit echte Konten und Partien nie berührt werden.
"""
from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import Browser, expect

from ui import ADMIN_PASSWORD, User, new_name, register

WEBSITE = Path(__file__).resolve().parents[2]
REPO = WEBSITE.parent

expect.set_options(timeout=10_000)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _link_or_copy(src: str, dst: str) -> None:
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


class Server:
    """Eine isolierte Kopie der Website mit eigener, leerer Datenbank."""

    def __init__(self, env: dict[str, str] | None = None, admin_password: str | None = ADMIN_PASSWORD):
        self.env = dict(env or {})
        self.admin_password = admin_password
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.tmp = Path(tempfile.mkdtemp(prefix="tomateto-e2e-"))
        self.proc: subprocess.Popen | None = None
        self.log = self.tmp / "server.log"

    def url(self, path: str = "/") -> str:
        return self.base + path

    def _prepare(self) -> Path:
        root = self.tmp / "toMateTo"
        web = root / "website"
        # Website-Dateien kopieren, aber keine Laufzeitdaten und keine Tests.
        shutil.copytree(
            WEBSITE, web,
            ignore=shutil.ignore_patterns("runtime", "tests", "__pycache__", ".venv", "*.pyc"),
        )
        rt_src = WEBSITE / "runtime"
        rt = web / "runtime"
        rt.mkdir()
        if not (rt_src / "active").exists() or not (rt_src / "bin").exists():
            pytest.exit(
                "website/runtime fehlt. Einmalig ausführen:\n"
                "  cd website && python3 deploy_engine.py movegen && "
                "python3 deploy_engine.py classic --activate",
                returncode=2,
            )
        shutil.copy2(rt_src / "active", rt / "active")
        # Programme per Hardlink (schnell), damit nichts im echten runtime/ landet.
        shutil.copytree(rt_src / "bin", rt / "bin", copy_function=_link_or_copy)
        shutil.copytree(rt_src / "engines", rt / "engines", copy_function=_link_or_copy)
        # Nachbarverzeichnisse des Repos (z. B. ../variant_movegen) wie im Original verfügbar machen.
        for entry in REPO.iterdir():
            if entry.name in ("website", ".git"):
                continue
            (root / entry.name).symlink_to(entry)
        return web

    def start(self) -> "Server":
        web = self._prepare()
        env = {k: v for k, v in os.environ.items() if not k.startswith("TOMATETO_")}
        env["TOMATETO_REGISTER_LIMIT"] = "100000"
        if self.admin_password:
            env["TOMATETO_ADMIN_PASSWORD"] = self.admin_password
        env.update(self.env)
        python = shutil.which("python3") or sys.executable
        self.proc = subprocess.Popen(
            [python, "server.py", "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=web, env=env, stdout=open(self.log, "wb"), stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 40
        while time.time() < deadline:
            if self.proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(self.base + "/", timeout=2) as r:
                    if r.status == 200:
                        return self
            except (urllib.error.URLError, ConnectionError, OSError):
                time.sleep(0.2)
        log = self.log.read_text(errors="replace")[-3000:]
        self.stop()
        raise RuntimeError(f"Testserver startet nicht.\n--- server.log ---\n{log}")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        shutil.rmtree(self.tmp, ignore_errors=True)


@pytest.fixture(scope="session")
def server():
    s = Server().start()
    yield s
    s.stop()


@pytest.fixture
def make_server():
    """Startet einen zusätzlichen Server mit eigenen Einstellungen (Umgebungsvariablen)."""
    started: list[Server] = []

    def _make(env: dict[str, str] | None = None, admin_password: str | None = ADMIN_PASSWORD) -> Server:
        s = Server(env, admin_password).start()
        started.append(s)
        return s

    yield _make
    for s in started:
        s.stop()


@pytest.fixture
def new_context(browser: Browser):
    contexts = []

    def _new(**kwargs):
        ctx = browser.new_context(locale="de-DE", **kwargs)
        ctx.set_default_timeout(10_000)
        contexts.append(ctx)
        return ctx

    yield _new
    for ctx in contexts:
        ctx.close()


@pytest.fixture
def new_page(new_context):
    """Eine frische Seite ohne Anmeldung (eigener Browser-Kontext = eigenes Gerät)."""

    def _new(**kwargs):
        page = new_context(**kwargs).new_page()
        page.on("dialog", lambda d: d.accept())
        return page

    return _new


@pytest.fixture
def make_user(new_page, server):
    """Legt über die Oberfläche ein neues Konto an und gibt den angemeldeten Benutzer zurück."""

    def _make(srv: Server | None = None, name: str | None = None) -> User:
        srv = srv or server
        page = new_page()
        user = User(name=name or new_name(), page=page, server=srv)
        register(page, srv, user.name, user.password)
        expect(page).to_have_url(re.compile(re.escape(srv.url("/play")) + r"(\?.*)?$"), timeout=10_000)   # die Seite setzt selbst ?id=… dazu
        return user

    return _make
