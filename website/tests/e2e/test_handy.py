"""Handy-Ansicht: Auf kleinen Bildschirmen muss alles erreichbar sein (Scrollen) und nichts darf seitlich überlaufen."""
import pytest

SEITEN = ["/", "/chess", "/play", "/lobby", "/puzzles", "/rush", "/top", "/friends", "/account", "/info"]

# Findet Elemente, die unter dem Bildschirmrand liegen und die man nicht erreichen kann:
# weder scrollt die Seite selbst, noch steckt das Element in einem scrollbaren Bereich.
UNERREICHBAR = """
() => {
  const h = innerHeight;
  const scrolls = el => { const s = getComputedStyle(el); return /(auto|scroll)/.test(s.overflowY) && el.scrollHeight > el.clientHeight + 1; };
  const docHidden = /hidden|clip/.test(getComputedStyle(document.body).overflowY) || /hidden|clip/.test(getComputedStyle(document.documentElement).overflowY);
  const docScrolls = !docHidden && document.documentElement.scrollHeight > h + 1;
  const bad = [];
  for (const el of document.querySelectorAll('body *')) {
    if (!el.offsetParent && getComputedStyle(el).position !== 'fixed') continue;
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height || el.children.length) continue;
    if (getComputedStyle(el).position === 'fixed') continue;
    // oberhalb einer Scrollfläche gilt: erreichbar, wenn irgendein Vorfahre scrollt
    let reachable = docScrolls, p = el.parentElement;
    while (!reachable && p && p !== document.body) { if (scrolls(p)) reachable = true; p = p.parentElement; }
    const clipped = (() => { let q = el.parentElement; while (q && q !== document.body) { const o = getComputedStyle(q).overflowY; if (/hidden|clip/.test(o) && q.getBoundingClientRect().bottom < r.bottom - 1) return true; q = q.parentElement; } return false; })();
    if ((r.bottom > h + 2 && !reachable) || clipped) bad.push((el.id || el.className || el.tagName) + ' @' + Math.round(r.bottom));
  }
  return { bad: bad.slice(0, 8), seitlich: document.documentElement.scrollWidth - innerWidth };
}
"""


@pytest.mark.parametrize("pfad", SEITEN)
def test_handy_alles_erreichbar(pfad, make_user, server):
    user = make_user()
    page = user.page
    page.set_viewport_size({"width": 360, "height": 640})
    page.goto(server.url(pfad))
    page.wait_for_timeout(2500)   # Seite fertig aufgebaut (Brett, Listen)
    result = page.evaluate(UNERREICHBAR)
    assert not result["bad"], f"{pfad}: auf dem Handy nicht erreichbar: {result['bad']}"
    assert result["seitlich"] <= 2, f"{pfad}: Seite läuft seitlich über ({result['seitlich']} px)"


def test_raetsel_starten_nicht_im_vollbild(make_user, server):
    user = make_user()
    page = user.page
    page.set_viewport_size({"width": 360, "height": 640})
    page.goto(server.url("/puzzles"))
    page.evaluate("localStorage.setItem(\"tomateto.puzzlefs\", \"1\")")   # selbst ein früher gemerktes Vollbild gilt nicht
    page.goto(server.url("/puzzles"))
    page.wait_for_timeout(1500)
    assert not page.evaluate("document.documentElement.classList.contains(\"fs\")"), "Rätsel starten im Vollbild"
    assert page.locator("header.top").is_visible(), "Menüleiste fehlt"
