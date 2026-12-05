"""Eigene Spiele erstellen, verwalten und ausprobieren – README „Eigene Spiele“."""
import re

import pytest
from playwright.sync_api import expect

from ui import (
    Editor, click_and_confirm, create_simple_game, elo, game_list, move, new_name, open_game,
    piece_at, sandbox_status, select, square, wait_sandbox_ready,
)


# --------------------------------------------------------------------------- Erstellen und Liste

def test_neues_spiel_erstellen_erscheint_fuer_alle(server, make_user, new_page):
    alice, bob = make_user(), make_user()
    game = f"Drachen {new_name()}"
    create_simple_game(alice, game)

    page = alice.goto("/variants")
    expect(game_list(page)).to_contain_text(f"{game} (von dir)")
    expect(page.get_by_text(re.compile(r"Deine Spiele: 1 / 3"))).to_be_visible()

    page = bob.goto("/variants")
    expect(game_list(page).get_by_role("button").filter(has_text=game)).to_contain_text(alice.name)
    bob.goto("/lobby")
    expect(bob.page.get_by_label("Spieltyp").locator("option").filter(has_text=game)).to_contain_text(alice.name)

    # „Alle sehen die Liste“ – auch ohne Konto
    guest = new_page()
    guest.goto(server.url("/variants"))
    expect(game_list(guest)).to_contain_text(game)


def test_schwarz_wird_gespiegelt(make_user):
    user = make_user()
    ed = Editor(user).name(f"Spiegel {new_name()}").size(6, 5)
    ed.king("König", "c1")
    ed.add_piece("Läufer", "Läufer").kind("Gleiten").unlimited(True).draw_mode("in alle Richtungen").mark(1, 1)
    ed.start_squares("a2", "f1")
    ed.save()
    page = user.page
    assert "König (Weiß)" in piece_at(page, "c1")
    assert "König (Schwarz)" in piece_at(page, "c5")
    assert "Läufer (Weiß)" in piece_at(page, "a2")
    assert "Läufer (Schwarz)" in piece_at(page, "a4")
    assert "Läufer (Schwarz)" in piece_at(page, "f5")
    # Brett hat genau 6×5 Felder
    expect(page.get_by_role("grid").get_by_role("button")).to_have_count(30)


@pytest.mark.parametrize("n,last", [(3, "c3"), (16, "p16")])
def test_brettgroesse_3_bis_16_erlaubt(make_user, n, last):
    user = make_user()
    ed = Editor(user).name(f"Größe{n} {new_name()}").size(n)
    ed.king("König", "a1")
    ed.save()
    expect(user.page.get_by_role("grid").get_by_role("button")).to_have_count(n * n)
    expect(square(user.page, last)).to_be_visible()


@pytest.mark.parametrize("n", [2, 17])
def test_brettgroesse_ausserhalb_3_bis_16_nicht_moeglich(make_user, n):
    user = make_user()
    ed = Editor(user).name(f"Falsch{n} {new_name()}").size(n)
    ed.king("König", "a1")
    ed.save(expect_ok=False)
    user.page.wait_for_timeout(800)
    if re.search(r"/variants\?id=\d+", user.page.url):
        cells = user.page.get_by_role("grid").get_by_role("button").count()
        assert 9 <= cells <= 256, f"Spiel mit {cells} Feldern gespeichert"
        assert cells != n * n


def test_hoechstens_20_figuren(make_user):
    user = make_user()
    ed = Editor(user).name(f"Viele {new_name()}")
    add = user.page.get_by_role("button", name="+ Neue Figur")
    for i in range(21):
        if not add.is_enabled():
            break
        add.click()
    pieces = user.page.locator("section, div").filter(
        has=user.page.get_by_role("heading", name="2. Figuren")).last.get_by_role("listitem")
    count = pieces.count()
    assert count >= 1
    assert count <= 20, f"{count} Figuren im Editor"


def test_drei_spiele_pro_konto_und_loeschen_gibt_platz_frei(server, make_user):
    user = make_user()
    names = [f"Platz{i} {new_name()}" for i in range(4)]
    for game in names[:3]:
        create_simple_game(user, game)
    expect(user.page.get_by_text(re.compile(r"Deine Spiele: 3 / 3"))).to_be_visible()

    ed = Editor(user).name(names[3])
    ed.king("König", "e1")
    ed.save(expect_ok=False)
    user.page.wait_for_timeout(800)
    assert not re.search(r"/variants\?id=\d+", user.page.url), "viertes Spiel wurde gespeichert"
    assert ed.error_text(), "keine Fehlermeldung beim vierten Spiel"
    user.goto("/variants")
    expect(user.page.get_by_text(names[3])).to_have_count(0)

    open_game(user.page, server, names[0])
    click_and_confirm(user.page, "Mein Spiel löschen")
    user.goto("/variants")
    expect(game_list(user.page).get_by_text(names[0])).to_have_count(0)
    expect(user.page.get_by_text(re.compile(r"Deine Spiele: 2 / 3"))).to_be_visible()
    create_simple_game(user, names[3])


def test_fremde_spiele_kann_man_nicht_loeschen(server, make_user):
    alice, bob = make_user(), make_user()
    game = f"Fremd {new_name()}"
    create_simple_game(alice, game)
    open_game(bob.page, server, game)
    expect(bob.page.get_by_role("button", name=re.compile("löschen"))).to_have_count(0)


def test_ohne_konto_kann_man_nichts_speichern(server, new_page):
    page = new_page()
    page.goto(server.url("/editor"))
    page.get_by_label("Name des Spiels").fill(f"Gast {new_name()}")
    page.get_by_role("button", name="+ Neue Figur").click()
    page.get_by_role("button", name="Spiel speichern").click()
    page.wait_for_timeout(800)
    assert not re.search(r"/variants\?id=\d+", page.url)


def test_suche_nach_spiel_oder_ersteller(server, make_user):
    alice, bob = make_user(), make_user()
    game_a = f"Suchmich {new_name()}"
    game_b = f"Anderes {new_name()}"
    create_simple_game(alice, game_a)
    create_simple_game(bob, game_b)
    page = bob.goto("/variants")
    search = page.get_by_placeholder("Spiel oder Ersteller suchen")
    search.fill(game_a)
    expect(game_list(page).get_by_text(game_a)).to_be_visible()
    expect(game_list(page).get_by_text(game_b)).to_have_count(0)
    search.fill(alice.name)
    expect(game_list(page).get_by_text(game_a)).to_be_visible()
    expect(game_list(page).get_by_text(game_b)).to_have_count(0)


def test_entwurf_bleibt_im_browser_und_laesst_sich_leeren(make_user):
    user = make_user()
    draft = f"Entwurf {new_name()}"
    ed = Editor(user).name(draft)
    ed.add_piece("Wächter", "Schild")
    user.page.wait_for_timeout(500)
    user.page.reload()
    expect(user.page.get_by_label("Name des Spiels")).to_have_value(draft)
    expect(user.page.get_by_text("Wächter").first).to_be_visible()

    user.page.get_by_role("button", name="Alles leeren").click()
    expect(user.page.get_by_label("Name des Spiels")).to_have_value("")
    expect(user.page.get_by_text("Wächter")).to_have_count(0)

    user.page.get_by_role("button", name="Vorherigen Entwurf zurückholen").click()
    expect(user.page.get_by_label("Name des Spiels")).to_have_value(draft)


def test_als_vorlage_bearbeiten(server, make_user):
    alice, bob = make_user(), make_user()
    game = f"Vorlage {new_name()}"
    ed = Editor(alice).name(game)
    ed.king("König", "e1")
    ed.add_piece("Kanone", "Kanone").kind("Springen").draw_mode("in alle Richtungen").mark(0, 2)
    ed.start_squares("a1")
    ed.save()

    open_game(bob.page, server, game)
    bob.page.get_by_role("link", name="Als Vorlage bearbeiten").click()
    expect(bob.page).to_have_url(re.compile("/editor"))
    expect(bob.page.get_by_text("Kanone").first).to_be_visible()
    copy = f"Kopie {new_name()}"
    bob.page.get_by_label("Name des Spiels").fill(copy)
    bob.page.get_by_role("button", name="Spiel speichern").click()
    expect(bob.page).to_have_url(re.compile(r"/variants\?id=\d+"))
    wait_sandbox_ready(bob.page)
    assert "Kanone (Weiß)" in piece_at(bob.page, "a1")
    bob.goto("/variants")
    expect(game_list(bob.page)).to_contain_text(f"{copy} (von dir)")
    expect(game_list(bob.page).get_by_role("button").filter(has_text=game)).to_contain_text(alice.name)


# --------------------------------------------------------------------------- Zugfeld im Editor

def _offset_cells(page):
    return page.get_by_role("button", name=re.compile(r"^Feld -?\d+ seitwärts, -?\d+ vorwärts"))


def _blocked_cells(page):
    """Nicht anklickbare Zellen erkennt man am Hinweis beim Darüberfahren."""
    return page.get_by_title("So weit kommt auf diesem Brett keine Figur.")


@pytest.mark.parametrize("n", [8, 5, 6])
def test_zugfeld_hat_doppelte_brettgroesse(make_user, n):
    """Weiteste Züge: n−1 Felder in jede Richtung; bei gerader Größe obere Reihe und rechte Spalte gesperrt."""
    user = make_user()
    ed = Editor(user).size(n)
    ed.add_piece("Testfigur")
    page = user.page
    expect(_offset_cells(page)).to_have_count((2 * n - 1) ** 2 - 1)
    far = n - 1
    for dx, dy in ((-far, far), (far, -far), (far, far), (-far, -far), (0, far), (-far, 0)):
        expect(ed.offset_cell(dx, dy)).to_have_count(1)
    expect(ed.offset_cell(n, 0)).to_have_count(0)
    expect(ed.offset_cell(0, n)).to_have_count(0)
    blocked = (2 * (2 * n) - 1) if n % 2 == 0 else 0
    expect(_blocked_cells(page)).to_have_count(blocked)
    for i in range(blocked):
        expect(_blocked_cells(page).nth(i)).to_be_disabled()


def test_zugfeld_zeichenmodi(make_user):
    user = make_user()
    ed = Editor(user)
    ed.add_piece("Testfigur").kind("Springen").allowed("Ziehen + Schlagen")
    marked = lambda: user.page.get_by_role("button", name=re.compile(r"^Feld .*: "))

    ed.draw_mode("nur das angeklickte").mark(1, 2)
    expect(marked()).to_have_count(1)
    ed.page.get_by_role("button", name="Bewegung löschen").click()
    expect(marked()).to_have_count(0)

    ed.draw_mode("auch links").mark(1, 2)
    expect(marked()).to_have_count(2)
    expect(ed.offset_cell(-1, 2)).to_have_accessible_name(re.compile(": "))
    ed.page.get_by_role("button", name="Bewegung löschen").click()

    ed.draw_mode("in alle Richtungen").mark(1, 2)
    expect(marked()).to_have_count(8)


# --------------------------------------------------------------------------- Regeln eigener Figuren (Ausprobieren)

def test_gleiten_mit_weite_und_blockade(make_user):
    """Gleiten: je Richtung eigene Weite; eigene Figuren blockieren."""
    user = make_user()
    ed = Editor(user).name(f"Gleiter {new_name()}")
    ed.king("König", "e1")
    ed.add_piece("Läufer2", "Läufer").kind("Gleiten").unlimited(False).allowed("Ziehen + Schlagen")
    ed.draw_mode("in alle Richtungen").mark(2, 2)  # höchstens 2 Felder diagonal
    ed.start_squares("d3")
    ed.add_piece("Turm", "Turm").kind("Gleiten").unlimited(True).allowed("Ziehen + Schlagen")
    ed.draw_mode("in alle Richtungen").mark(0, 1)
    ed.start_squares("a1", "a3")
    ed.save()
    page = user.page
    # d3: zwei Felder diagonal in jede Richtung, e2/f1 und c2/b1 frei
    assert select(page, "d3") == {"c4", "b5", "e4", "f5", "c2", "b1", "e2", "f1"}
    # Turm a1: nach oben bis vor a3 (eigene Figur), nach rechts bis vor e1 (eigener König)
    assert select(page, "a1") == {"a2", "b1", "c1", "d1"}


def test_springen_ignoriert_figuren_dazwischen(make_user):
    user = make_user()
    ed = Editor(user).name(f"Springer {new_name()}")
    ed.king("König", "e1")
    ed.add_piece("Pferd", "Springer").kind("Springen").allowed("Ziehen + Schlagen")
    ed.draw_mode("in alle Richtungen").mark(1, 2)
    ed.start_squares("b1")
    ed.add_piece("Wand", "Schild").kind("Gleiten").unlimited(False).draw_mode("nur das angeklickte").mark(0, 1)
    ed.start_squares("a2", "b2", "c2", "c1")
    ed.save()
    assert select(user.page, "b1") == {"a3", "c3", "d2"}


def test_nur_ziehen_und_nur_schlagen(make_user):
    """Ziehen/Schlagen getrennt: geradeaus nur ziehen, schräg nur schlagen (4×4)."""
    user = make_user()
    ed = Editor(user).name(f"Fußvolk {new_name()}").size(4)
    ed.add_piece("Fußvolk", "Schwert").kind("Gleiten").unlimited(False)
    ed.allowed("Nur ziehen").draw_mode("nur das angeklickte").mark(0, 1)
    ed.allowed("Nur schlagen").draw_mode("auch links").mark(1, 1)
    ed.start_squares("a1", "b2", "c2")
    ed.save()
    page = user.page
    # Schwarz steht gespiegelt auf a4, b3, c3
    assert "(Schwarz)" in piece_at(page, "b3")
    # b2: geradeaus besetzt (kein Ziehen), schräg c3 Gegner (Schlagen), a3 leer (kein Schlagen)
    assert select(page, "b2") == {"c3"}
    # a1: geradeaus frei, schräg b2 eigene Figur
    assert select(page, "a1") == {"a2"}


def test_koenig_darf_nie_ins_schach_ziehen(make_user):
    """5×5: Weiß König a1, Turm e4 – gespiegelt Schwarz König a5, Turm e2 bedroht die 2. Reihe."""
    user = make_user()
    ed = Editor(user).name(f"Schach {new_name()}").size(5)
    ed.king("König", "a1")
    ed.rook("Turm", "e4")
    ed.save()
    page = user.page
    assert "Turm (Schwarz)" in piece_at(page, "e2")
    assert select(page, "a1") == {"b1"}


def test_rochade_mit_eigener_figur(make_user):
    user = make_user()
    ed = Editor(user).name(f"Rochade {new_name()}").size(8, 3)
    ed.king("König", "e1")
    ed.rook("Turm", "h1", castle=True)
    ed.save()
    page = user.page
    assert "g1" in select(page, "e1")
    move(page, "e1", "g1")
    assert "König (Weiß)" in piece_at(page, "g1")
    assert "Turm (Weiß)" in piece_at(page, "f1")


def test_rochade_weite_einstellbar(make_user):
    """Rochade mit 3 Feldern: König e1 → b1, Partner a1 springt daneben auf c1."""
    user = make_user()
    ed = Editor(user).name(f"Rochade3 {new_name()}").size(8, 3).castling_distance(3)
    ed.king("König", "e1")
    ed.rook("Turm", "a1", castle=True)
    ed.save()
    page = user.page
    move(page, "e1", "b1")
    assert "König (Weiß)" in piece_at(page, "b1")
    assert "Turm (Weiß)" in piece_at(page, "c1")
    assert "Turm" not in piece_at(page, "a1")


def test_keine_rochade_ohne_rochade_einstellung(make_user):
    user = make_user()
    ed = Editor(user).name(f"OhneRochade {new_name()}").size(8, 3)
    ed.king("König", "e1")
    ed.rook("Turm", "h1", castle=False)
    ed.save()
    assert "g1" not in select(user.page, "e1")


def test_promotion_nur_in_andere_figuren(make_user):
    """Bauer mit Promotion: auf der letzten Reihe wählbar ist jede Figur außer König und Bauer."""
    user = make_user()
    ed = Editor(user).name(f"Promotion {new_name()}").size(4)
    ed.king("König", "d1")
    ed.add_piece("Fußvolk", "Bauer").rule("Bauer").rule("Promotion")
    ed.kind("Gleiten").unlimited(False).allowed("Nur ziehen").draw_mode("nur das angeklickte").mark(0, 1)
    ed.allowed("Nur schlagen").draw_mode("auch links").mark(1, 1)
    ed.start_squares("a3")
    ed.add_piece("Zauberer", "Zauberer").kind("Springen").draw_mode("in alle Richtungen").mark(1, 2)
    ed.start_squares("b1")
    ed.add_piece("Kanone", "Kanone").kind("Springen").draw_mode("in alle Richtungen").mark(0, 2)
    ed.start_squares("c1")
    ed.save()
    page = user.page
    square(page, "a3").click()
    square(page, "a4").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("button", name=re.compile("Zauberer"))).to_be_visible()
    expect(dialog.get_by_role("button", name=re.compile("Kanone"))).to_be_visible()
    expect(dialog.get_by_role("button", name=re.compile("König"))).to_have_count(0)
    expect(dialog.get_by_role("button", name=re.compile("Fußvolk"))).to_have_count(0)
    dialog.get_by_role("button", name=re.compile("Zauberer")).click()
    expect(square(page, "a4")).to_have_accessible_name(re.compile(r"Zauberer \(Weiß\)"))


def _pawn_game(user, name):
    """5 breit, 8 hoch: Weiß Fußvolk b2, c2, König e1 – Schwarz gespiegelt auf b7, c7, e8."""
    ed = Editor(user).name(name).size(5, 8)
    ed.king("König", "e1")
    ed.add_piece("Fußvolk", "Bauer").rule("Bauer").rule("Doppelschritt vom Start").rule("En passant")
    ed.kind("Gleiten").unlimited(False).allowed("Nur ziehen").draw_mode("nur das angeklickte").mark(0, 1)
    ed.allowed("Nur schlagen").draw_mode("auch links").mark(1, 1)
    ed.start_squares("b2", "c2")
    return ed.save()


def test_doppelschritt_nur_solange_nie_gezogen(make_user):
    user = make_user()
    _pawn_game(user, f"Doppel {new_name()}")
    page = user.page
    assert select(page, "b2") == {"b3", "b4"}
    move(page, "b2", "b3")
    move(page, "e8", "d8")
    assert select(page, "b3") == {"b4"}


def test_doppelschritt_braucht_beide_felder_frei(make_user):
    user = make_user()
    _pawn_game(user, f"Doppel2 {new_name()}")
    page = user.page
    move(page, "e1", "d1")
    move(page, "c7", "c5")
    move(page, "d1", "e1")
    move(page, "c5", "c4")
    move(page, "e1", "d1")
    move(page, "c4", "c3")           # steht jetzt direkt vor c2
    # c3 besetzt: weder Schritt noch Doppelschritt (Schräg-Felder b3/d3 sind leer)
    assert select(page, "c2", expect_any=False) == set()


def test_en_passant_direkt_nach_doppelschritt(make_user):
    user = make_user()
    _pawn_game(user, f"EnPassant {new_name()}")
    page = user.page
    for frm, to in (("b2", "b4"), ("e8", "d8"), ("b4", "b5"), ("c7", "c5")):
        move(page, frm, to)
    assert "c6" in select(page, "b5")
    move(page, "b5", "c6")           # schlägt en passant auf das übersprungene Feld
    assert "Fußvolk (Weiß)" in piece_at(page, "c6")
    assert "(Schwarz)" not in piece_at(page, "c5"), "der übersprungene Bauer wurde nicht geschlagen"


def test_en_passant_nur_im_naechsten_zug(make_user):
    user = make_user()
    _pawn_game(user, f"EnPassant2 {new_name()}")
    page = user.page
    for frm, to in (("b2", "b4"), ("e8", "d8"), ("b4", "b5"), ("c7", "c5"), ("e1", "d1"), ("d8", "e8")):
        move(page, frm, to)
    assert select(page, "b5") == {"b6"}


# --------------------------------------------------------------------------- Ausprobieren

def test_ausprobieren_mit_beiden_farben_und_zug_zurueck(server, make_user):
    user = make_user()
    open_game(user.page, server, "Standardschach")
    page = user.page
    expect(sandbox_status(page)).to_contain_text("Weiß ist am Zug")
    move(page, "e2", "e4")
    expect(sandbox_status(page)).to_contain_text("Schwarz ist am Zug")
    move(page, "e7", "e5")
    page.get_by_role("button", name="Zug zurück").click()
    expect(square(page, "e7")).to_have_accessible_name(re.compile(r"Bauer \(Schwarz\)"))
    page.get_by_role("button", name="Neu beginnen").click()
    expect(square(page, "e2")).to_have_accessible_name(re.compile(r"Bauer \(Weiß\)"))
    assert elo(user) == 1000


@pytest.mark.slow
def test_insgesamt_hoechstens_60_spiele(make_server, make_user):
    srv = make_server()
    for _ in range(20):
        user = make_user(srv)
        for i in range(3):
            create_simple_game(user, f"Voll{i} {new_name()}")
    expect(user.page.get_by_text(re.compile(r"insgesamt gespeichert: 60 / 60|Insgesamt: 60 von 60"))).to_be_visible()
    late = make_user(srv)
    ed = Editor(late).name(f"Zuviel {new_name()}")
    ed.king("König", "e1")
    ed.save(expect_ok=False)
    late.page.wait_for_timeout(800)
    assert not re.search(r"/variants\?id=\d+", late.page.url), "61. Spiel wurde gespeichert"
