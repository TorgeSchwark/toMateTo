"""Mitspieler-Seite und Einladungen – README „Mitspieler (/lobby)“."""
import re

from playwright.sync_api import expect

from ui import (
    accept, create_simple_game, invitation_item, invite, player_row, side, start_match, wait_match_ready,
)


def test_liste_zeigt_andere_konten_mit_elo_und_online(make_user):
    alice = make_user()
    bob = make_user()
    page = bob.goto("/lobby")
    row = player_row(page, alice.name)
    expect(row).to_have_count(1)
    expect(row).to_contain_text("1000")
    expect(row).to_contain_text(re.compile("online", re.I))
    # sich selbst kann man nicht einladen
    expect(player_row(page, bob.name).get_by_role("button", name="Einladen")).to_have_count(0)


def test_einladung_annehmen_startet_partie_mit_gewaehlter_farbe(make_user):
    alice = make_user()
    bob = make_user()
    invite(alice, bob, color="Weiß")

    page = bob.goto("/lobby")
    # Zähler in der Kopfleiste
    expect(page.get_by_role("banner").get_by_role("link", name=re.compile(r"Mitspieler\s*1"))).to_be_visible()
    item = invitation_item(page, alice.name)
    expect(item).to_contain_text("Standardschach")
    expect(item).to_contain_text("Schwarz")

    url = accept(bob, alice)
    alice.page.goto(url)
    expect(side(alice.page)).to_contain_text("Du bist am Zug")
    expect(side(bob.page)).to_contain_text("Warte auf den Zug")
    # Einladung ist danach weg
    bob.goto("/lobby")
    expect(invitation_item(bob.page, alice.name)).to_have_count(0)


def test_farbe_schwarz_waehlen(make_user):
    alice = make_user()
    bob = make_user()
    invite(alice, bob, color="Schwarz")
    url = accept(bob, alice)
    alice.page.goto(url)
    expect(side(bob.page)).to_contain_text("Du bist am Zug")
    expect(side(alice.page)).to_contain_text("Warte auf den Zug")


def test_einladung_ablehnen(make_user):
    alice = make_user()
    bob = make_user()
    invite(alice, bob)
    page = bob.goto("/lobby")
    invitation_item(page, alice.name).get_by_role("button", name="Ablehnen").click()
    expect(invitation_item(page, alice.name)).to_have_count(0)
    page.reload()
    expect(invitation_item(page, alice.name)).to_have_count(0)
    alice.goto("/lobby")
    expect(alice.page.get_by_text(f"An {bob.name}")).to_have_count(0)
    expect(alice.page.get_by_text("Keine laufenden Partien.")).to_be_visible()


def test_einladung_zurueckziehen(make_user):
    alice = make_user()
    bob = make_user()
    invite(alice, bob)
    page = alice.goto("/lobby")
    page.get_by_role("listitem").filter(has_text=f"An {bob.name}").get_by_role("button", name="Zurückziehen").click()
    expect(page.get_by_role("listitem").filter(has_text=f"An {bob.name}")).to_have_count(0)
    bob.goto("/lobby")
    expect(invitation_item(bob.page, alice.name)).to_have_count(0)


def test_hoechstens_10_offene_einladungen(make_user):
    alice = make_user()
    others = [make_user() for _ in range(11)]
    page = alice.goto("/lobby")
    for other in others:
        page.reload()
        button = player_row(page, other.name).get_by_role("button", name="Einladen")
        if button.is_enabled():
            button.click()
            page.wait_for_timeout(300)
    received = 0
    for other in others:
        other.goto("/lobby")
        received += invitation_item(other.page, alice.name).count()
    assert 1 <= received <= 10, f"{received} offene Einladungen"


def test_einladung_zu_eigenem_spiel(make_user):
    alice = make_user()
    bob = make_user()
    game = f"Lobbyspiel {alice.name}"
    create_simple_game(alice, game)
    invite(alice, bob, game=game)
    page = bob.goto("/lobby")
    expect(invitation_item(page, alice.name)).to_contain_text(game)
    accept(bob, alice)
    wait_match_ready(bob.page)
    expect(side(bob.page).get_by_role("heading", level=2).first).to_have_text(game)


def test_laufende_partie_steht_in_der_lobby(make_user):
    alice = make_user()
    bob = make_user()
    url = start_match(alice, bob)
    page = alice.goto("/lobby")
    item = page.get_by_role("listitem").filter(has_text=f"gegen {bob.name}")
    expect(item).to_contain_text(re.compile("du bist dran", re.I))
    item.get_by_role("link", name="Öffnen").click()
    expect(page).to_have_url(url)
