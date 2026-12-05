"""Bedien-Hilfen: so, wie ein Mensch die Seite benutzt (Rollen, Beschriftungen, Texte)."""
from __future__ import annotations

import itertools
import random
import re
import string
from dataclasses import dataclass, field

from playwright.sync_api import Locator, Page, expect

ADMIN_PASSWORD = "e2e-admin-passwort"
PASSWORD = "e2e-passwort-123"

_counter = itertools.count(1)
_run = "".join(random.choices(string.ascii_lowercase, k=3))


def new_name(prefix: str = "t") -> str:
    """Eindeutiger Kontoname (3–20 Zeichen)."""
    return f"{prefix}{_run}{next(_counter)}{random.randint(10, 99)}"


@dataclass
class User:
    name: str
    page: Page
    server: object
    password: str = PASSWORD

    def goto(self, path: str) -> Page:
        self.page.goto(self.server.url(path))
        return self.page


# --------------------------------------------------------------------------- Konten

def register_form(page: Page) -> Locator:
    return page.locator("#registerForm")


def login_form(page: Page) -> Locator:
    return page.locator("#loginForm")


def password_form(page: Page) -> Locator:
    return page.locator("form").filter(has=page.get_by_role("button", name="Ändern"))


def register(page: Page, server, name: str, password: str, repeat: str | None = None) -> None:
    page.goto(server.url("/account"))
    f = register_form(page)
    f.get_by_label("Name").fill(name)
    f.get_by_label("Passwort (mindestens").fill(password)
    f.get_by_label("Passwort wiederholen").fill(password if repeat is None else repeat)
    f.get_by_role("button", name="Konto anlegen").click()


def login(page: Page, server, login_name: str, password: str) -> None:
    page.goto(server.url("/account"))
    f = login_form(page)
    f.get_by_label("Name").fill(login_name)
    f.get_by_label("Passwort").fill(password)
    f.get_by_role("button", name="Anmelden").click()


def account_link(page: Page) -> Locator:
    """Kopfleiste: „name 1000 Elo“ bzw. „Account“."""
    return page.get_by_role("banner").get_by_role("link").filter(has_text=re.compile(r"Elo|Account"))


def expect_logged_in(page: Page, name: str) -> None:
    expect(account_link(page)).to_have_text(re.compile(rf"^\s*{re.escape(name)}\s*·?\s*\d+\s*Elo\s*$"))


def expect_logged_out(page: Page) -> None:
    expect(account_link(page)).to_have_text(re.compile(r"Account"))


def can_login(new_page, server, login_name: str, password: str) -> bool:
    """Prüft in einem frischen Browser, ob die Anmeldung gelingt."""
    page = new_page()
    login(page, server, login_name, password)
    try:
        expect(account_link(page)).to_have_text(re.compile(r"Elo"), timeout=4_000)
        return True
    except AssertionError:
        return False


def elo(user: User) -> int:
    """Elo-Zahl aus der Kopfleiste (nach frischem Laden)."""
    user.goto("/lobby")
    expect(account_link(user.page)).to_contain_text("Elo")
    text = account_link(user.page).inner_text()
    m = re.search(r"(\d+)\s*Elo", text)
    assert m, f"keine Elo in der Kopfleiste: {text!r}"
    return int(m.group(1))


def logout(page: Page, server) -> None:
    page.goto(server.url("/account"))
    page.get_by_role("button", name="Abmelden").click()
    expect_logged_out(page)


# --------------------------------------------------------------------------- Brett

def square(page: Page, sq: str) -> Locator:
    """Ein Feld des Bretts, z. B. „e4“ (Beschriftung beginnt mit dem Feldnamen)."""
    return page.get_by_role("grid").get_by_role("button", name=re.compile(rf"^{sq}(?![0-9])"))


_BUTTON = re.compile(r'button "([a-p][0-9]{1,2})([^"\n]*)"')


def board_labels(page: Page) -> dict[str, str]:
    """Feld → Beschriftung (ohne Feldnamen), aus dem Barrierefreiheits-Baum."""
    snap = page.get_by_role("grid").aria_snapshot()
    return {m.group(1): m.group(2).strip() for m in _BUTTON.finditer(snap)}


def piece_at(page: Page, sq: str) -> str:
    return board_labels(page).get(sq, "")


def targets(page: Page) -> set[str]:
    return {sq for sq, label in board_labels(page).items() if "möglicher Zug" in label}


def select(page: Page, sq: str, expect_any: bool = True) -> set[str]:
    """Figur anklicken und die angebotenen Zielfelder zurückgeben."""
    square(page, sq).click()
    if expect_any:
        try:
            expect(page.get_by_role("grid").get_by_role("button", name=re.compile("möglicher Zug")).first).to_be_visible(timeout=3_000)
        except AssertionError:
            pass
    else:
        page.wait_for_timeout(1_200)
    return targets(page)


def move(page: Page, frm: str, to: str, promote: str | None = None) -> None:
    """Zug über zwei Klicks; wartet, bis das Ausgangsfeld leer ist."""
    for _ in range(3):
        square(page, frm).click()
        try:
            expect(square(page, to)).to_have_accessible_name(re.compile("möglicher Zug"), timeout=3_000)
            break
        except AssertionError:
            continue
    else:
        raise AssertionError(f"{frm}–{to} wird nicht als möglicher Zug angeboten; angeboten: {sorted(targets(page))}")
    square(page, to).click()
    if promote:
        dialog = page.get_by_role("dialog")
        dialog.get_by_role("button", name=re.compile(rf"\b{promote}\b")).first.click()
    expect(square(page, frm)).to_have_accessible_name(re.compile(rf"^{frm}\s*$"))


def side(page: Page) -> Locator:
    return page.get_by_role("complementary")


def click_and_confirm(page: Page, name) -> None:
    """Knopf drücken; fragt die Seite nach („Wirklich …?“), wird bestätigt."""
    page.get_by_role("button", name=name).click()
    confirm = page.get_by_role("button", name=re.compile(r"[Ww]irklich|[Bb]estätigen|^Ja\b"))
    try:
        confirm.first.click(timeout=1_500)
    except Exception:
        pass


# --------------------------------------------------------------------------- Mitspieler / Partien

def choose_option(select_box: Locator, starts_with: str) -> None:
    expect(select_box).to_contain_text(starts_with)  # Liste wird ggf. nachgeladen
    options = select_box.locator("option").all_inner_texts()
    for text in options:
        if text.strip().startswith(starts_with):
            select_box.select_option(label=text.strip())
            return
    raise AssertionError(f"Option „{starts_with}“ fehlt, vorhanden: {options}")


def player_row(page: Page, name: str) -> Locator:
    return page.get_by_role("row").filter(has_text=re.compile(rf"(^|\s){re.escape(name)}(\s|$)"))


def invite(inviter: User, invitee: User, game: str = "Standardschach", color: str = "Weiß") -> None:
    page = inviter.goto("/lobby")
    choose_option(page.get_by_label("Spieltyp"), game)
    page.get_by_label("Deine Farbe").select_option(color)
    player_row(page, invitee.name).get_by_role("button", name="Einladen").click()
    expect(page.get_by_text(re.compile(rf"Einladung an {re.escape(invitee.name)} gesendet"))).to_be_visible()


def invitation_item(page: Page, inviter_name: str) -> Locator:
    return page.get_by_role("listitem").filter(has_text=re.compile(rf"{re.escape(inviter_name)} \(\d+\) lädt dich ein"))


def accept(invitee: User, inviter: User) -> str:
    page = invitee.goto("/lobby")
    invitation_item(page, inviter.name).get_by_role("button", name="Annehmen").click()
    expect(page).to_have_url(re.compile(r"/match"))
    return page.url


def wait_match_ready(page: Page) -> None:
    expect(side(page)).to_contain_text(re.compile(r"Du bist am Zug|Warte auf den Zug"))


def start_match(white: User, black: User, game: str = "Standardschach") -> str:
    """white lädt black ein (white spielt Weiß), black nimmt an; beide stehen auf der Partieseite."""
    invite(white, black, game=game, color="Weiß")
    url = accept(black, white)
    white.page.goto(url)
    wait_match_ready(white.page)
    wait_match_ready(black.page)
    return url


def your_turn(page: Page) -> None:
    expect(side(page)).to_contain_text("Du bist am Zug")


def play(white: User, black: User, moves: list[str]) -> None:
    """Abwechselnd ziehen, z. B. ["e2-e4", "e7-e5"]; Weiß beginnt."""
    for i, mv in enumerate(moves):
        user = white if i % 2 == 0 else black
        frm, to = mv.split("-")
        your_turn(user.page)
        move(user.page, frm, to)


# --------------------------------------------------------------------------- Eigene Spiele (Editor)

class Editor:
    """Bedienung von „Neues Spiel erstellen“."""

    def __init__(self, user: User, fresh: bool = True):
        self.user = user
        self.page = user.goto("/editor")
        if fresh:
            self.page.get_by_role("button", name="Alles leeren").click()
            self.page.wait_for_timeout(200)

    # 1. Spielfeld
    def name(self, text: str) -> "Editor":
        self.page.get_by_label("Name des Spiels").fill(text)
        return self

    def size(self, width: int, height: int | None = None) -> "Editor":
        for label, value in (("Breite", width), ("Höhe", height if height is not None else width)):
            box = self.page.get_by_label(label, exact=True)
            box.fill(str(value))
            box.press("Tab")
        self.page.wait_for_timeout(150)
        return self

    def castling_distance(self, n: int) -> "Editor":
        box = self.page.get_by_label("Rochade: so viele Felder zieht der König")
        box.fill(str(n))
        box.press("Tab")
        return self

    # 2./3. Figuren
    def add_piece(self, name: str, image: str | None = None) -> "Editor":
        self.page.get_by_role("button", name="+ Neue Figur").click()
        self.page.get_by_label("Name der Figur").fill(name)
        if image:
            self.page.get_by_role("button", name=f"Bild {image}").click()
        return self

    def rule(self, label: str, on: bool = True) -> "Editor":
        box = self.page.locator("label").filter(has_text=re.compile(rf"^\s*{re.escape(label)}")).locator("input[type=checkbox]")
        if box.is_checked() != on:
            box.click()
        expect(box).to_be_checked(checked=on)
        return self

    def kind(self, kind: str) -> "Editor":
        """„Gleiten“ oder „Springen“."""
        self.page.get_by_role("group", name="Zugart").get_by_role("button", name=kind).click()
        return self

    def unlimited(self, on: bool = True) -> "Editor":
        return self.rule("unbegrenzt weit", on)

    def allowed(self, what: str) -> "Editor":
        """„Ziehen + Schlagen“, „Nur ziehen“ oder „Nur schlagen“."""
        self.page.get_by_role("group", name="Was ist erlaubt").get_by_role("button", name=what).click()
        return self

    def draw_mode(self, mode: str) -> "Editor":
        """„nur das angeklickte Feld“, „auch links ↔ rechts gespiegelt“, „in alle Richtungen …“."""
        box = self.page.get_by_label("Beim Klicken mitzeichnen")
        choose_option(box, mode)
        return self

    def offset_cell(self, dx: int, dy: int) -> Locator:
        return self.page.get_by_role("button", name=re.compile(rf"^Feld {dx} seitwärts, {dy} vorwärts(?![0-9])"))

    def mark(self, dx: int, dy: int) -> "Editor":
        cell = self.offset_cell(dx, dy)
        expect(cell).to_have_count(1)
        before = cell.get_attribute("aria-label")
        cell.click()
        expect(self.offset_cell(dx, dy)).not_to_have_accessible_name(before)
        return self

    def start_squares(self, *squares: str) -> "Editor":
        for sq in squares:
            region = self.page.locator("section, div").filter(
                has=self.page.get_by_role("heading", name="Startfelder")).last
            region.get_by_role("button", name=re.compile(rf"^{sq}(?![0-9])")).click()
            expect(region.get_by_role("button", name=re.compile(rf"^{sq}(?![0-9])"))).to_have_accessible_name(
                re.compile(r"\(Weiß\)"))
        return self

    def save(self, expect_ok: bool = True) -> str:
        self.page.get_by_role("button", name="Spiel speichern").click()
        if expect_ok:
            expect(self.page).to_have_url(re.compile(r"/variants\?id=\d+"))
            wait_sandbox_ready(self.page)
        return self.page.url

    def error_text(self) -> str:
        alerts = self.page.get_by_role("alert").all_inner_texts()
        return " ".join(a.strip() for a in alerts if a.strip())

    # Bausteine für typische Figuren
    def king(self, name: str = "König", *squares: str) -> "Editor":
        self.add_piece(name, "König").rule("König").kind("Gleiten").unlimited(False).allowed("Ziehen + Schlagen")
        self.draw_mode("in alle Richtungen").mark(0, 1).mark(1, 1)
        return self.start_squares(*squares)

    def rook(self, name: str = "Turm", *squares: str, castle: bool = False) -> "Editor":
        self.add_piece(name, "Turm")
        if castle:
            self.rule("Rochade")
        self.kind("Gleiten").unlimited(True).allowed("Ziehen + Schlagen").draw_mode("in alle Richtungen").mark(0, 1)
        return self.start_squares(*squares)


def wait_sandbox_ready(page: Page) -> None:
    expect(page.get_by_text(re.compile(r"(Weiß|Schwarz) ist am Zug|gewonnen|Remis|Patt|Matt", re.I)).first).to_be_visible()


def create_simple_game(user: User, name: str | None = None) -> str:
    """Kleinstes sinnvolles eigenes Spiel: je ein König."""
    ed = Editor(user)
    ed.name(name or f"Spiel {new_name('g')}")
    ed.king("König", "e1")
    return ed.save()


def game_list(page: Page) -> Locator:
    """Liste unter „Spiel wählen“ auf /variants."""
    box = page.locator("section, div").filter(has=page.get_by_role("heading", name="Spiel wählen")).last
    return box.get_by_role("list")


def open_game(page: Page, server, game_name: str) -> None:
    page.goto(server.url("/variants"))
    game_list(page).get_by_role("button").filter(has_text=game_name).first.click()
    wait_sandbox_ready(page)


def sandbox_status(page: Page) -> Locator:
    return page.get_by_text(re.compile(r"ist am Zug|gewonnen|Remis|Patt|matt", re.I)).first
