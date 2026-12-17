"""Rätsel: Feedback-Knopf führt zu einer eigenen Seite, abgeschickt landet es im Admin-Bereich."""
from playwright.sync_api import expect

from ui import ADMIN_PASSWORD


def test_raetsel_feedback_geht_in_den_adminbereich(server, make_user, new_page):
    user = make_user()
    page = user.page
    fehler = []
    page.on("pageerror", lambda e: fehler.append(str(e)))
    page.on("response", lambda r: fehler.append(f"{r.status} {r.url}") if r.status >= 400 else None)
    page.goto(server.url("/puzzles"))
    knopf = page.locator("#reportBtn")
    expect(knopf).to_be_visible()
    knopf.click()
    expect(page).to_have_url(__import__("re").compile(r"/puzzle-feedback\?puzzle=\d+"))
    expect(page.locator("#board .cell").first).to_be_visible()          # das Rätsel ist zu sehen
    text = "Test: die Lösung stimmt nicht, es gibt noch ein zweites Matt"
    page.fill("#text", text)
    page.click("#send")
    page.wait_for_timeout(1500)
    assert not page.inner_text("#error"), "Fehler: " + page.inner_text("#error")
    assert page.url.endswith("/puzzles"), "keine Weiterleitung: " + repr(fehler) + page.url
    expect(page).to_have_url(server.url("/puzzles"))                      # zurück zu den Rätseln

    admin = new_page(http_credentials={"username": "admin", "password": ADMIN_PASSWORD})
    admin.goto(server.url("/admin"))
    eintrag = admin.locator("#feedbackList").get_by_text(text)
    expect(eintrag).to_be_visible()
    expect(admin.locator("#feedbackList").get_by_text("Rätsel", exact=False).first).to_be_visible()
    expect(admin.get_by_role("link", name="Rätsel ansehen").first).to_be_visible()
