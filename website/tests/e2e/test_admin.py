"""Admin-Seite – README „Konten …“, „Buy me a coffee“, „Neue Engine-Version“."""
import re

import pytest
from playwright.sync_api import expect

from ui import (
    ADMIN_PASSWORD, can_login, create_simple_game, game_list, new_name,
)


def admin_page(new_page, srv, password=ADMIN_PASSWORD):
    page = new_page(http_credentials={"username": "admin", "password": password})
    response = page.goto(srv.url("/admin"))
    return page, response


def is_admin_view(page) -> bool:
    return page.get_by_role("heading", name="ToMateTo Admin").count() > 0


def test_admin_braucht_zugangsdaten(server, new_page):
    page = new_page()
    response = page.goto(server.url("/admin"))
    assert response.status in (401, 403)
    assert not is_admin_view(page)

    page, response = admin_page(new_page, server, password="falsch")
    assert response.status in (401, 403)
    assert not is_admin_view(page)

    page, response = admin_page(new_page, server)
    assert response.status == 200
    assert is_admin_view(page)


def test_ohne_admin_passwort_bleibt_admin_gesperrt(make_server, new_page):
    srv = make_server(admin_password=None)
    for pw in ("", "admin", ADMIN_PASSWORD):
        page, response = admin_page(new_page, srv, password=pw)
        assert response.status in (401, 403), f"/admin offen mit Passwort {pw!r}"
        assert not is_admin_view(page)


def donate_link(page):
    return page.get_by_role("link", name=re.compile("Spende|Buy me a coffee", re.I))


def test_spendenknopf(make_server, new_page):
    srv = make_server()
    visitor = new_page()
    admin, _ = admin_page(new_page, srv)
    field = admin.get_by_role("textbox", name="PayPal.me-Name oder Link")
    save = admin.get_by_role("button", name="Speichern")

    def pages_show_button(expected_href=None):
        for path in ("/", "/lobby", "/variants", "/editor", "/account"):
            visitor.goto(srv.url(path))
            link = donate_link(visitor)
            if expected_href is None:
                assert not link.first.is_visible(), f"Spendenknopf sichtbar auf {path}"
            else:
                expect(link.first).to_be_visible()
                assert expected_href in (link.first.get_attribute("href") or ""), path

    # ohne Eintrag kein Knopf
    pages_show_button(None)

    # fremde Links werden abgelehnt
    field.fill("https://evil.example/paypal.me/x")
    save.click()
    admin.wait_for_timeout(500)
    pages_show_button(None)

    # PayPal.me-Name
    field.fill("tomatetotest")
    save.click()
    expect(admin.get_by_role("status").first).not_to_contain_text("Kein Spendenknopf")
    pages_show_button("paypal.me/tomatetotest")

    # https-Link zu paypal.com
    link = "https://www.paypal.com/donate/?hosted_button_id=TESTBUTTON"
    field.fill(link)
    save.click()
    admin.wait_for_timeout(500)
    pages_show_button("paypal.com/donate")

    # leer speichern entfernt ihn
    field.fill("")
    save.click()
    expect(admin.get_by_role("status").first).to_contain_text("Kein Spendenknopf")
    pages_show_button(None)


def test_vorlaeufiges_passwort_erzeugen(server, make_user, new_page):
    user = make_user()
    admin, _ = admin_page(new_page, server)
    row = admin.get_by_role("row").filter(has_text=re.compile(rf"^\s*{re.escape(user.name)}\b"))
    before = admin.locator("body").inner_text()
    row.get_by_role("button", name="Neues Passwort").click()
    confirm = admin.get_by_role("button", name=re.compile("Wirklich"))
    if confirm.count():
        confirm.first.click()
    admin.wait_for_timeout(800)
    after = admin.locator("body").inner_text()
    new_words = set(re.findall(r"\S{8,}", after)) - set(re.findall(r"\S{8,}", before))
    candidates = [w.strip("„“\"'.,:;()") for w in new_words]
    working = [w for w in candidates if can_login(new_page, server, user.name, w)]
    assert working, f"kein vorläufiges Passwort gefunden/funktionsfähig; neu auf der Seite: {sorted(new_words)}"
    assert not can_login(new_page, server, user.name, user.password), "altes Passwort gilt noch"


def test_admin_sieht_konten_und_kann_eigene_spiele_loeschen(server, make_user, new_page):
    user = make_user()
    game = f"Adminlöschen {new_name()}"
    create_simple_game(user, game)
    admin, _ = admin_page(new_page, server)
    expect(admin.get_by_role("row").filter(has_text=user.name).first).to_contain_text("1000")
    games = admin.get_by_role("table").filter(has=admin.get_by_role("columnheader", name="Figuren"))
    row = games.get_by_role("row").filter(has_text=game)
    expect(row).to_contain_text(user.name)
    # eingebautes Standardschach ist nicht löschbar
    expect(games.get_by_role("row").filter(has_text="Standardschach").get_by_role("button", name="Löschen")).to_have_count(0)
    row.get_by_role("button", name="Löschen").click()
    confirm = admin.get_by_role("button", name=re.compile("Wirklich"))
    if confirm.count():
        confirm.first.click()
    expect(games.get_by_role("row").filter(has_text=game)).to_have_count(0)
    user.goto("/variants")
    expect(game_list(user.page).get_by_text(game)).to_have_count(0)


@pytest.mark.slow
def test_engine_version_umschalten_und_zurueck(make_server, new_page):
    srv = make_server()
    admin, _ = admin_page(new_page, srv)
    versions = admin.get_by_role("table").filter(has=admin.get_by_role("columnheader", name="Architektur"))
    activate = versions.get_by_role("button", name="Aktivieren")
    if activate.count() == 0:
        pytest.skip("nur eine Engine-Version vorhanden")
    active_line = admin.get_by_text(re.compile(r"^Aktiv:"))
    original = re.search(r"Aktiv:\s*(\S+)", active_line.inner_text()).group(1)

    row = versions.get_by_role("row").filter(has=activate).first
    target = re.search(r"\(([^()]+)\)", row.get_by_role("cell").nth(1).inner_text()).group(1)
    row.get_by_role("button", name="Aktivieren").click()
    for _ in range(60):
        admin.wait_for_timeout(1_000)
        admin.reload()
        if f"Aktiv: {target}" in active_line.inner_text():
            break
    assert f"Aktiv: {target}" in active_line.inner_text()

    # die Website zeigt die neue Version
    visitor = new_page()
    visitor.goto(srv.url("/"))
    version_text = visitor.get_by_text(re.compile(r"^Engine-Version:")).inner_text()
    admin.reload()
    expected_name = versions.get_by_role("row").filter(has_text=target).get_by_role("cell").nth(1).inner_text()
    assert version_text.split(":", 1)[1].strip() in expected_name

    # zurück zur alten Version
    versions.get_by_role("row").filter(has_text=f"({original})").get_by_role("button", name="Aktivieren").click()
    for _ in range(60):
        admin.wait_for_timeout(1_000)
        admin.reload()
        if f"Aktiv: {original}" in active_line.inner_text():
            break
    assert f"Aktiv: {original}" in active_line.inner_text()
