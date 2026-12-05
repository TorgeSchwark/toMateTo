"""Partien zwischen Konten, Spielende und Elo – README „Konten, Mitspieler und Elo“."""
import re

import pytest
from playwright.sync_api import expect

from ui import (
    Editor, click_and_confirm, elo, move, new_name, open_game, play, select, side, start_match,
    targets, wait_match_ready, your_turn,
)

FOOLS_MATE = ["f2-f3", "e7-e5", "g2-g4", "d8-h4"]


def expected_elo(me: float, opp: float, score: float) -> float:
    """Formel aus der README: K = 32."""
    erwartet = 1 / (1 + 10 ** ((opp - me) / 400))
    return me + 32 * (score - erwartet)


def finished(page):
    """Nach Spielende gibt es weder Aufgeben noch Remis-Angebot."""
    expect(page.get_by_role("button", name="Aufgeben")).to_have_count(0)
    expect(page.get_by_role("button", name=re.compile("Remis anbieten"))).to_have_count(0)


def test_zug_erscheint_beim_gegner_und_zugrecht_wechselt(make_user):
    white, black = make_user(), make_user()
    start_match(white, black)
    move(white.page, "e2", "e4")
    expect(side(white.page)).to_contain_text("Warte auf den Zug")
    expect(side(black.page)).to_contain_text("e2–e4")
    your_turn(black.page)


def test_nur_wer_am_zug_ist_kann_ziehen(make_user):
    white, black = make_user(), make_user()
    start_match(white, black)
    assert select(black.page, "e7", expect_any=False) == set()
    # Weiß bekommt nur die regelgerechten Ziele angeboten
    assert select(white.page, "e2") == {"e3", "e4"}
    assert select(white.page, "g1") == {"f3", "h3"}


def test_abbrechen_ohne_wertung_nur_vor_dem_zweiten_zug(make_user):
    white, black = make_user(), make_user()
    start_match(white, black)
    click_and_confirm(white.page, "Abbrechen (ohne Wertung)")
    expect(side(white.page)).to_contain_text(re.compile("abgebrochen", re.I))
    expect(side(black.page)).to_contain_text(re.compile("abgebrochen", re.I))
    assert elo(white) == 1000 and elo(black) == 1000

    # nach dem ersten Zug beider Seiten gibt es kein Abbrechen mehr
    w2, b2 = make_user(), make_user()
    start_match(w2, b2)
    move(w2.page, "e2", "e4")
    expect(side(w2.page).get_by_role("button", name=re.compile("Abbrechen"))).to_be_visible()
    your_turn(b2.page)
    move(b2.page, "e7", "e5")
    for page in (w2.page, b2.page):
        page.reload()
        wait_match_ready(page)
        expect(page.get_by_role("button", name=re.compile("Abbrechen"))).to_have_count(0)


def test_aufgeben_wertet_mit_elo(make_user):
    white, black = make_user(), make_user()
    start_match(white, black)
    play(white, black, ["e2-e4", "e7-e5"])
    your_turn(white.page)
    click_and_confirm(white.page, "Aufgeben")
    expect(side(white.page)).to_contain_text("verloren")
    expect(side(black.page)).to_contain_text("gewonnen")
    finished(white.page)
    assert elo(white) == 984
    assert elo(black) == 1016
    expect(black.page.get_by_role("listitem").filter(has_text=f"gegen {white.name}")).to_contain_text("Gewonnen")


def test_schachmatt_beendet_partie(make_user):
    white, black = make_user(), make_user()
    start_match(white, black)
    play(white, black, FOOLS_MATE)
    expect(side(black.page)).to_contain_text(re.compile("gewonnen", re.I))
    expect(side(white.page)).to_contain_text(re.compile("verloren", re.I))
    expect(side(white.page)).to_contain_text(re.compile("matt", re.I))
    finished(white.page)
    assert (elo(white), elo(black)) == (984, 1016)


def test_remis_durch_einigung(make_user):
    white, black = make_user(), make_user()
    start_match(white, black)
    play(white, black, ["e2-e4", "e7-e5"])
    your_turn(white.page)
    white.page.get_by_role("button", name="Remis anbieten").click()
    expect(side(black.page)).to_contain_text("bietet Remis an")
    black.page.get_by_role("button", name="Remis annehmen").click()
    for page in (white.page, black.page):
        expect(side(page)).to_contain_text("Remis")
        finished(page)
    assert (elo(white), elo(black)) == (1000, 1000)


def test_remisangebot_wird_durch_zug_abgelehnt(make_user):
    white, black = make_user(), make_user()
    start_match(white, black)
    play(white, black, ["e2-e4", "e7-e5"])
    your_turn(white.page)
    white.page.get_by_role("button", name="Remis anbieten").click()
    move(white.page, "g1", "f3")
    expect(side(black.page)).to_contain_text("bietet Remis an")
    your_turn(black.page)
    move(black.page, "b8", "c6")
    expect(side(black.page)).not_to_contain_text("bietet Remis an")
    your_turn(white.page)
    expect(white.page.get_by_role("button", name="Remis anbieten")).to_be_enabled()
    expect(white.page.get_by_role("button", name="Aufgeben")).to_be_visible()


def test_elo_formel_bei_ungleicher_wertung(make_user):
    strong, weak, x, y = make_user(), make_user(), make_user(), make_user()
    # strong gewinnt gegen x (1016), weak verliert gegen y (984)
    for winner, loser in ((strong, x), (y, weak)):
        start_match(winner, loser)
        play(winner, loser, ["e2-e4", "e7-e5"])
        your_turn(winner.page)
        click_and_confirm(loser.page, "Aufgeben")
        expect(side(winner.page)).to_contain_text("gewonnen")
    assert (elo(strong), elo(weak)) == (1016, 984)

    # Außenseiter gewinnt
    start_match(weak, strong)
    play(weak, strong, ["e2-e4", "e7-e5"])
    click_and_confirm(strong.page, "Aufgeben")
    expect(side(weak.page)).to_contain_text("gewonnen")
    assert abs(elo(weak) - expected_elo(984, 1016, 1)) <= 1
    assert abs(elo(strong) - expected_elo(1016, 984, 0)) <= 1


def test_dreifache_stellungswiederholung_ist_remis(make_user):
    white, black = make_user(), make_user()
    start_match(white, black)
    play(white, black, ["g1-f3", "g8-f6", "f3-g1", "f6-g8"] * 2)
    for page in (white.page, black.page):
        expect(side(page)).to_contain_text("Remis")
        finished(page)
    assert (elo(white), elo(black)) == (1000, 1000)


def test_sieg_beanspruchen_wenn_gegner_nicht_zieht(make_server, make_user):
    srv = make_server({"TOMATETO_CLAIM_AFTER_SECONDS": "4"})
    white, black = make_user(srv), make_user(srv)
    start_match(white, black)
    play(white, black, ["e2-e4", "e7-e5", "g1-f3"])
    # Schwarz ist am Zug und zieht nicht. Sofort geht es noch nicht …
    claim = white.page.get_by_role("button", name=re.compile("beanspruchen"))
    expect(claim).to_have_count(0)
    # … nach Ablauf der Frist schon.
    white.page.wait_for_timeout(5_000)
    white.page.reload()
    expect(claim).to_be_visible()
    click_and_confirm(white.page, re.compile("beanspruchen"))
    expect(side(white.page)).to_contain_text("gewonnen")
    assert elo(white) == 1016


# --------------------------------------------------------------------------- eigene Spiele als Partie

def _knight_game(user, name):
    """König + Springer: viel Platz für Wiederholungen."""
    ed = Editor(user).name(name)
    ed.king("König", "e1")
    ed.add_piece("Reiter", "Springer").kind("Springen").allowed("Ziehen + Schlagen").draw_mode("in alle Richtungen")
    ed.mark(1, 2).start_squares("g1")
    return ed.save()


def test_eigenes_spiel_kennt_keine_dreifache_wiederholung(make_user):
    white, black = make_user(), make_user()
    game = f"Reiterspiel {new_name()}"
    _knight_game(white, game)
    start_match(white, black, game=game)
    play(white, black, ["g1-f3", "g8-f6", "f3-g1", "f6-g8"] * 2 + ["g1-f3"])
    expect(side(black.page)).to_contain_text("Du bist am Zug")
    expect(black.page.get_by_role("button", name="Aufgeben")).to_be_visible()


def test_eigenes_spiel_wird_gewertet(make_user):
    white, black = make_user(), make_user()
    game = f"Wertung {new_name()}"
    _knight_game(white, game)
    start_match(white, black, game=game)
    play(white, black, ["g1-f3", "g8-f6"])
    click_and_confirm(black.page, "Aufgeben")
    expect(side(white.page)).to_contain_text("gewonnen")
    assert (elo(white), elo(black)) == (1016, 984)


def test_seite_ohne_figuren_verliert(make_user):
    """Spielende „eine Seite ohne Figuren“: 3×3, je ein Stein, Weiß schlägt sofort."""
    white, black = make_user(), make_user()
    game = f"Leerspiel {new_name()}"
    ed = Editor(white).name(game).size(3)
    ed.add_piece("Stein", "Turm").kind("Gleiten").unlimited(True).allowed("Ziehen + Schlagen")
    ed.draw_mode("in alle Richtungen").mark(0, 1)
    ed.start_squares("a1")
    ed.save()
    start_match(white, black, game=game)
    move(white.page, "a1", "a3")
    expect(side(white.page)).to_contain_text("gewonnen")
    expect(side(black.page)).to_contain_text("verloren")


def test_laufende_partie_bleibt_nach_loeschen_des_spiels_spielbar(server, make_user):
    white, black = make_user(), make_user()
    game = f"Kopie {new_name()}"
    _knight_game(white, game)
    url = start_match(white, black, game=game)
    move(white.page, "g1", "f3")

    open_game(white.page, server, game)
    click_and_confirm(white.page, "Mein Spiel löschen")
    white.page.goto(server.url("/variants"))
    expect(white.page.get_by_text(game)).to_have_count(0)

    black.page.goto(url)
    your_turn(black.page)
    move(black.page, "g8", "f6")
    white.page.goto(url)
    your_turn(white.page)
    move(white.page, "f3", "g5")
    expect(side(black.page)).to_contain_text("f3–g5")
