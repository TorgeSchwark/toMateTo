"""Konten: Registrieren, Anmelden, Passwort – laut README „Konten, Mitspieler und Elo“."""
import re

from playwright.sync_api import expect

from ui import (
    PASSWORD, account_link, can_login, expect_logged_in, expect_logged_out, login, logout,
    new_name, password_form, register, register_form,
)


def _rejected(page, server, new_page, name, password=PASSWORD):
    """Registrierung darf nicht durchgehen: kein Wechsel in die Lobby, keine Anmeldung möglich."""
    page.wait_for_timeout(700)
    assert "/play" not in page.url, "Registrierung hätte abgelehnt werden müssen"
    expect_logged_out(page)
    assert not can_login(new_page, server, name, password), "Konto wurde trotzdem angelegt"


def test_registrierung_meldet_an_und_startet_mit_1000_elo(make_user):
    user = make_user()
    expect_logged_in(user.page, user.name)
    expect(account_link(user.page)).to_contain_text("1000 Elo")


def test_passwort_muss_mindestens_8_zeichen_haben(server, new_page):
    page = new_page()
    name = new_name()
    register(page, server, name, "1234567")
    _rejected(page, server, new_page, name, "1234567")

    # genau 8 Zeichen reichen
    name8 = new_name()
    register(page, server, name8, "12345678")
    expect(page).to_have_url(re.compile("/play"))


def test_passwort_wiederholung_muss_passen(server, new_page):
    page = new_page()
    name = new_name()
    register(page, server, name, PASSWORD, repeat=PASSWORD + "x")
    _rejected(page, server, new_page, name)


def test_namen_sind_eindeutig_ohne_gross_klein(server, make_user, new_page):
    first = make_user()
    page = new_page()
    register(page, server, first.name.upper(), PASSWORD)
    page.wait_for_timeout(700)
    assert "/play" not in page.url, "gleicher Name (andere Schreibweise) wurde akzeptiert"
    expect_logged_out(page)


def test_name_3_bis_20_zeichen(server, new_page):
    page = new_page()
    register(page, server, "ab", PASSWORD)
    _rejected(page, server, new_page, "ab")

    # 21 Zeichen: entweder abgelehnt oder schon bei der Eingabe gekürzt – nie gespeichert
    long_name = (new_name() + "x" * 21)[:21]
    page = new_page()
    register(page, server, long_name, PASSWORD)
    page.wait_for_timeout(700)
    assert not can_login(new_page, server, long_name, PASSWORD)
    if "/play" in page.url:
        shown = re.match(r"\s*(\S+)\s", account_link(page).inner_text()).group(1)
        assert len(shown) <= 20


def test_anmelden_mit_name_ohne_gross_klein(server, make_user, new_page):
    user = make_user()
    for login_name in (user.name, user.name.upper(), user.name.lower()):
        assert can_login(new_page, server, login_name, user.password), f"Anmeldung mit {login_name!r} scheitert"


def test_falsches_passwort_wird_abgelehnt(server, make_user, new_page):
    user = make_user()
    page = new_page()
    login(page, server, user.name, user.password + "falsch")
    expect(page.get_by_role("alert").filter(has_text=re.compile(r"\S")).first).to_be_visible()
    expect_logged_out(page)


def test_abmelden(server, make_user):
    user = make_user()
    logout(user.page, server)
    user.goto("/lobby")
    expect_logged_out(user.page)


def test_passwort_aendern_meldet_andere_geraete_ab(server, make_user, new_page):
    user = make_user()
    other_device = new_page()
    login(other_device, server, user.name, user.password)
    expect_logged_in(other_device, user.name)

    page = user.goto("/account")
    form = password_form(page)
    # falsches bisheriges Passwort
    form.get_by_label("Bisheriges Passwort").fill("nicht-das-passwort")
    form.get_by_label("Neues Passwort").fill("ganz-neu-4567")
    form.get_by_role("button", name="Ändern").click()
    expect(form.get_by_role("alert").filter(has_text=re.compile(r"\S"))).to_be_visible()
    assert can_login(new_page, server, user.name, user.password)

    # richtiges bisheriges Passwort
    form.get_by_label("Bisheriges Passwort").fill(user.password)
    form.get_by_label("Neues Passwort").fill("ganz-neu-4567")
    form.get_by_role("button", name="Ändern").click()
    expect(form.get_by_role("status").filter(has_text=re.compile(r"\S"))).to_be_visible()

    assert can_login(new_page, server, user.name, "ganz-neu-4567")
    assert not can_login(new_page, server, user.name, user.password)
    # das andere Gerät ist abgemeldet, dieses bleibt angemeldet
    other_device.reload()
    expect_logged_out(other_device)
    user.goto("/lobby")
    expect_logged_in(user.page, user.name)


def test_neue_konten_je_absender_begrenzt(make_server, new_page):
    srv = make_server({"TOMATETO_REGISTER_LIMIT": "3"})
    page = new_page()
    for _ in range(3):
        name = new_name()
        register(page, srv, name, PASSWORD)
        expect(page).to_have_url(re.compile("/play"))
        logout(page, srv)
    name = new_name()
    register(page, srv, name, PASSWORD)
    _rejected(page, srv, new_page, name)
    expect(register_form(page).get_by_role("alert").filter(has_text=re.compile(r"\S"))).to_be_visible()
