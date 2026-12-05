"""Schachregeln von Standardschach, geprüft im Ausprobieren-Modus (beide Farben an einem Gerät)."""
import re

import pytest
from playwright.sync_api import expect

from ui import move, open_game, piece_at, sandbox_status, select, square, wait_sandbox_ready


@pytest.fixture
def board(server, new_page):
    page = new_page()
    open_game(page, server, "Standardschach")
    return page


def play(page, moves: str):
    for mv in moves.split():
        frm, to = mv.split("-")
        move(page, frm, to)


def test_grundstellung(board):
    assert "König (Weiß)" in piece_at(board, "e1")
    assert "Dame (Schwarz)" in piece_at(board, "d8")
    assert select(board, "e2") == {"e3", "e4"}
    assert select(board, "b1") == {"a3", "c3"}


def test_kurze_rochade(board):
    play(board, "e2-e4 e7-e5 g1-f3 b8-c6 f1-c4 f8-c5")
    assert "g1" in select(board, "e1")
    move(board, "e1", "g1")
    assert "König (Weiß)" in piece_at(board, "g1")
    assert "Turm (Weiß)" in piece_at(board, "f1")
    assert "Turm" not in piece_at(board, "h1")


def test_keine_rochade_ueber_bedrohtes_feld(board):
    # Läufer a6 bedroht f1 (Diagonale a6–f1 ist frei)
    play(board, "e2-e4 b7-b6 g2-g3 c8-a6 f1-h3 e7-e6 g1-f3 d7-d6")
    assert "g1" not in select(board, "e1", expect_any=False)


def test_en_passant(board):
    play(board, "e2-e4 a7-a6 e4-e5 d7-d5")
    assert "d6" in select(board, "e5")
    move(board, "e5", "d6")
    assert "Bauer (Weiß)" in piece_at(board, "d6")
    assert "Bauer" not in piece_at(board, "d5")


def test_en_passant_nur_sofort(board):
    play(board, "e2-e4 a7-a6 e4-e5 d7-d5 h2-h3 h7-h6")
    assert "d6" not in select(board, "e5")


def test_umwandlung_in_springer(board):
    play(board, "h2-h4 g7-g5 h4-g5 h7-h6 g5-h6 f8-g7 h6-g7 g8-f6")
    square(board, "g7").click()
    square(board, "g8").click()
    dialog = board.get_by_role("dialog")
    for allowed in ("Dame", "Turm", "Läufer", "Springer"):
        expect(dialog.get_by_role("button", name=re.compile(allowed))).to_have_count(1)
    expect(dialog.get_by_role("button", name=re.compile("König|Bauer"))).to_have_count(0)
    dialog.get_by_role("button", name=re.compile("Springer")).click()
    expect(square(board, "g8")).to_have_accessible_name(re.compile(r"Springer \(Weiß\)"))


def test_im_schach_nur_zuege_die_es_aufheben(board):
    play(board, "e2-e4 f7-f6 d1-h5")
    assert select(board, "a7", expect_any=False) == set()
    assert select(board, "g7") == {"g6"}


def test_schachmatt(board):
    play(board, "f2-f3 e7-e5 g2-g4 d8-h4")
    expect(sandbox_status(board)).to_contain_text(re.compile("matt", re.I))
    assert select(board, "e2", expect_any=False) == set()


def test_patt(board):
    # kürzestes bekanntes Patt (Sam Loyd)
    play(board, "e2-e3 a7-a5 d1-h5 a8-a6 h5-a5 h7-h5 h2-h4 a6-h6 a5-c7 f7-f6 c7-d7 e8-f7 "
                "d7-b7 d8-d3 b7-b8 d3-h7 b8-c8 f7-g6 c8-e6")
    expect(sandbox_status(board)).to_contain_text(re.compile("Patt|Remis", re.I))
