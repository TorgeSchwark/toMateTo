"""Partien gegen die Engine – README „Partien gegen die Engine“.

Jeder Test bekommt einen eigenen Server, weil die Engine-Plätze für die ganze
Website gelten und sich Tests sonst gegenseitig Plätze wegnehmen würden.
"""
import re

import pytest
from playwright.sync_api import Page, expect

from ui import ADMIN_PASSWORD, click_and_confirm, elo, square


@pytest.fixture
def srv(make_server):
    return make_server()


def counter(page: Page):
    """Kopfleiste: „Engine-Partien: x / 3 laufen“."""
    return page.get_by_text(re.compile(r"Engine-Partien:\s*\d+\s*/\s*\d+"))


def move_list(page: Page):
    return page.get_by_role("complementary")


def start_engine_game(user, color: str = "Weiß") -> None:
    page = user.goto("/")
    page.get_by_role("group", name="Du spielst").get_by_role("button", name=color).click()
    page.get_by_role("button", name="Neue Partie").click()


def engine_move(page: Page, frm: str, to: str) -> None:
    for _ in range(3):
        square(page, frm).click()
        square(page, to).click()
        try:
            expect(square(page, frm)).to_have_accessible_name(re.compile(rf"^{frm}\s*$"), timeout=3_000)
            return
        except AssertionError:
            continue
    raise AssertionError(f"Zug {frm}–{to} wurde nicht ausgeführt")


def wait_engine_reply(page: Page) -> None:
    expect(page.get_by_role("complementary")).to_contain_text(re.compile(r"spielte"), timeout=30_000)
    expect(page.get_by_role("complementary")).to_contain_text("Du bist am Zug", timeout=30_000)


def test_ohne_konto_keine_engine_partie(srv, new_page):
    page = new_page()
    page.goto(srv.url("/"))
    expect(page.get_by_text(re.compile("brauchst du ein Konto|Melde dich an"))).to_be_visible()
    button = page.get_by_role("button", name="Neue Partie")
    if button.is_enabled():
        button.click()
        page.wait_for_timeout(1_000)
    page.reload()
    expect(counter(page)).to_contain_text(re.compile(r"0\s*/\s*3"))


def test_engine_antwortet_mit_einem_zug(srv, make_user):
    user = make_user(srv)
    page = user.page
    start_engine_game(user)
    expect(side := page.get_by_role("complementary")).to_contain_text("Du bist am Zug")
    expect(counter(page)).to_contain_text(re.compile(r"1\s*/\s*3"))
    engine_move(page, "e2", "e4")
    wait_engine_reply(page)
    expect(side).to_contain_text(re.compile(r"1\.\s*e2e4\s+[a-h][1-8][a-h][1-8]"))


def test_als_schwarz_zieht_die_engine_zuerst(srv, make_user):
    user = make_user(srv)
    start_engine_game(user, "Schwarz")
    wait_engine_reply(user.page)
    expect(user.page.get_by_role("complementary")).to_contain_text(re.compile(r"1\.\s*[a-h][1-8][a-h][1-8]"))


def test_zug_zurueck(srv, make_user):
    user = make_user(srv)
    page = user.page
    start_engine_game(user)
    engine_move(page, "e2", "e4")
    wait_engine_reply(page)
    page.get_by_role("button", name="Zug zurück").click()
    expect(square(page, "e2")).not_to_have_accessible_name(re.compile(r"^e2\s*$"))
    expect(square(page, "e4")).to_have_accessible_name(re.compile(r"^e4\s*$"))


def test_jedes_konto_hoechstens_ein_platz(srv, make_user):
    user = make_user(srv)
    start_engine_game(user)
    expect(counter(user.page)).to_contain_text(re.compile(r"1\s*/\s*3"))
    start_engine_game(user)
    expect(user.page.get_by_role("complementary")).to_contain_text("Du bist am Zug")
    user.page.reload()
    expect(counter(user.page)).to_contain_text(re.compile(r"1\s*/\s*3"))


def test_hoechstens_drei_gleichzeitig_und_aufgeben_gibt_platz_frei(srv, make_user):
    players = [make_user(srv) for _ in range(4)]
    for p in players[:3]:
        start_engine_game(p)
        expect(p.page.get_by_role("complementary")).to_contain_text("Du bist am Zug")
    last = players[3].page
    start_engine_game(players[3])
    last.wait_for_timeout(1_000)
    last.reload()
    expect(counter(last)).to_contain_text(re.compile(r"3\s*/\s*3"))
    expect(last.get_by_role("button", name="Aufgeben")).to_be_disabled()

    # einer gibt auf → Platz frei
    first = players[0].page
    click_and_confirm(first, "Aufgeben")
    first.reload()
    expect(counter(first)).to_contain_text(re.compile(r"2\s*/\s*3"))
    start_engine_game(players[3])
    expect(last.get_by_role("complementary")).to_contain_text("Du bist am Zug")
    expect(counter(last)).to_contain_text(re.compile(r"3\s*/\s*3"))


def test_platz_wird_nach_inaktivitaet_frei(make_server, make_user):
    srv = make_server({"TOMATETO_ENGINE_IDLE_SECONDS": "3"})
    user = make_user(srv)
    start_engine_game(user)
    expect(counter(user.page)).to_contain_text(re.compile(r"1\s*/\s*3"))
    user.page.wait_for_timeout(6_000)
    user.page.reload()
    expect(counter(user.page)).to_contain_text(re.compile(r"0\s*/\s*3"), timeout=15_000)


def test_engine_partien_zaehlen_nicht_fuer_elo_aber_im_admin_protokoll(srv, make_user, new_page):
    user = make_user(srv)
    page = user.page
    start_engine_game(user)
    engine_move(page, "e2", "e4")
    wait_engine_reply(page)
    click_and_confirm(page, "Aufgeben")
    page.reload()
    expect(counter(page)).to_contain_text(re.compile(r"0\s*/\s*3"))
    assert elo(user) == 1000

    admin = new_page(http_credentials={"username": "admin", "password": ADMIN_PASSWORD})
    admin.goto(srv.url("/admin"))
    log = admin.get_by_role("table").filter(has=admin.get_by_role("columnheader", name="Endstellung"))
    row = log.get_by_role("row").filter(has_text=user.name)
    expect(row).to_have_count(1)
    expect(row).to_contain_text(re.compile(r"[Aa]ufgegeben|[Aa]ufgabe|[Nn]iederlage|verloren"))
