#!/usr/bin/env python3
"""Ist alles uebersetzt? Deutsch ist die Quelle, dazu gehoert fuer English (und
Levy) zu jedem Satz ein Eintrag in static/lang-en.js. Geprueft werden

  1. alle t('...') in den Skripten,
  2. alle festen Texte und Hinweise im HTML,
  3. deutsche Saetze in den Skripten, die nicht durch t() laufen,
  4. alle Meldungen, die der Server an den Browser schicken kann.

Braucht keinen Server:  python3 tests/test_i18n.py  (-v zeigt Beispiele)
"""
from __future__ import annotations

import ast
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
PAGES = sorted(p for p in STATIC.glob("*.html") if p.name not in ("admin.html", "admin-stats.html"))   # Admin bleibt deutsch
SCRIPTS = [STATIC / n for n in ("site.js", "board.js", "pieceinfo.js", "levy.js", "i18n.js")]

# Sieht deutsch aus: Umlaute oder haeufige deutsche Woerter.
GERMAN = re.compile(r"[äöüÄÖÜß]|\b(der|die|das|und|oder|nicht|noch|kein|keine|du|dein|deine|ist|wird|mit|für|auf|"
                    r"zu|ein|eine|Partie|Zug|Figur|Feld|Felder|Spiel|Seite|Konto)\b")
# Mit Absicht deutsch in den Skripten: Schluessel, Namen, Muster.
KEPT_IN_CODE = {
    "Standardschach",                     # so heisst das eingebaute Spiel auf dem Server
    " (eigene Figur)", " (Rochade)",      # so schreibt der Server die Zugliste (i18n.js)
    "König|Dame|Turm|Läufer|Springer|Bauer",
    "Sprache / Language", "Deutsch",
}
SAME_IN_BOTH = {"Feedback", "About me", "ToMateTo", "To", "Mate", "Elo", "en passant"}
# Meldungen, die nur der Betreiber sieht (Start, Kommandozeile, Admin-Seite, Protokoll).
OPERATOR_ONLY = re.compile(
    r"beschaedigt|passt nicht zur Datenbank|engine\.json|laesst sich nicht starten: \{error\}|^ - |^Engine \{|"
    r"keine Antwort auf|Prozess nimmt|Prozess hat sich|illegaler Testzug|unbekannte Version|Aktivierung fehlgeschlagen|"
    r"noch beschaeftigt|unbekannter Fehler|PayPal|gleichzeitige Engine-Suchen|alten Website|Zuggenerator fehlt|"
    r"muss eine ganze Zahl sein|Anmeldung erforderlich|eigenes Spiel oder Standardschach|^nicht gespielt$|"
    r"^Konto noch zu neu$|^eigenes Spiel: |^\{LEVELS|Partien aus|AND status")

problems: list[str] = []


def load_dictionary():
    text = (STATIC / "lang-en.js").read_text(encoding="utf-8")
    parts = {}
    for name in ("LANG_EN", "LANG_EN_PATTERNS", "LEVY_TEXT"):
        match = re.search(r"window\.%s = (\{.*?\n\}|\[.*?\n\]);\n" % name, text, re.S)
        if not match:
            sys.exit(f"lang-en.js: window.{name} nicht gefunden")

        def unique(pairs):
            keys = [k for k, _ in pairs]
            for key in sorted({k for k in keys if keys.count(k) > 1}):
                problems.append(f"lang-en.js {name}: doppelter Eintrag {key!r}")
            return dict(pairs)

        parts[name] = json.loads(match.group(1), object_pairs_hook=unique)
    return parts["LANG_EN"], parts["LANG_EN_PATTERNS"], parts["LEVY_TEXT"]


def tidy(text: str) -> str:
    return " ".join(text.split())


class PageTexts(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.texts: list[str] = []
        self.scripts: list[str] = []
        self.inside = None

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.inside = tag
        for name, value in attrs:
            if name in ("title", "placeholder", "aria-label", "alt") and value:
                self.texts.append(value)

    def handle_endtag(self, tag):
        if tag == self.inside:
            self.inside = None

    def handle_data(self, data):
        if self.inside == "script":
            self.scripts.append(data)
        elif self.inside is None:
            self.texts.append(data)


def strings_of(code: str):
    """(Text, steht direkt in t(...)) fuer jede Zeichenkette in JavaScript."""
    found, i, before = [], 0, ""
    while i < len(code):
        c = code[i]
        if code.startswith("//", i):
            i = code.find("\n", i)
            i = len(code) if i < 0 else i
            continue
        if code.startswith("/*", i):
            i = code.index("*/", i) + 2
            continue
        word = before.rstrip()
        if c == "/" and (not word or word[-1] in "(,=:[!&|?{};+" or word.endswith("return")):   # Regex
            j, in_class = i + 1, False
            while code[j] != "/" or in_class:
                if code[j] == "\\":
                    j += 1
                elif code[j] == "[":
                    in_class = True
                elif code[j] == "]":
                    in_class = False
                j += 1
            before += "r"
            i = j + 1
            continue
        if c in "'\"`":
            j, value = i + 1, ""
            while code[j] != c:
                if code[j] == "\\":
                    value += {"n": "\n", "t": "\t"}.get(code[j + 1], code[j + 1])
                    j += 2
                else:
                    value += code[j]
                    j += 1
            found.append((value, bool(re.search(r"(?<![\w$])t\($", before.rstrip()))))
            before += "s"
            i = j + 1
            continue
        # ein Leerzeichen bleibt stehen: "return t(" ist nicht "returnt("
        if not c.isspace():
            before = (before + c)[-40:]
        elif before and before[-1] != " ":
            before += " "
        i += 1
    return found


def check_scripts_and_pages(english, levy):
    used = set()
    code_of = {}
    for page in PAGES:
        parser = PageTexts()
        parser.feed(page.read_text(encoding="utf-8"))
        code_of[page.name] = "\n".join(parser.scripts)
        for raw in parser.texts:
            text = tidy(raw)
            if not re.search(r"[A-Za-zÄÖÜäöü]{2}", text) or text in SAME_IN_BOTH:
                continue
            used.add(text)
            if text not in english:
                problems.append(f"{page.name}: fester Text ohne Uebersetzung: {text!r}")
    for script in SCRIPTS:
        code_of[script.name] = script.read_text(encoding="utf-8")

    for name, code in code_of.items():
        for value, wrapped in strings_of(code):
            if wrapped:
                used.add(value)
                if value not in english:
                    problems.append(f"{name}: t() ohne Uebersetzung: {value!r}")
            elif name != "levy.js" and value not in KEPT_IN_CODE and GERMAN.search(value):
                problems.append(f"{name}: deutscher Text ohne t(): {value!r}")

    # Namen, die erst zur Laufzeit durch t() laufen
    pieces = (STATIC / "pieces.js").read_text(encoding="utf-8")
    names = re.findall(r"^\s*\['([^']+)', '<", pieces, re.M)
    if len(names) < 20:
        problems.append(f"pieces.js: nur {len(names)} Figurennamen gefunden")
    for value in names + ["Standardschach"]:
        used.add(value)
        if value not in english:
            problems.append(f"pieces.js: Name ohne Uebersetzung: {value!r}")
    return used


def translator(english, patterns):
    """Dasselbe wie translated() in i18n.js."""
    compiled = [(re.compile(source), into) for source, into in patterns]

    def translated(message):
        if message in english:
            return english[message]
        for pattern, into in compiled:
            match = pattern.search(message)
            if match:
                def put(m):
                    group = match.group(int(m.group(2))) or ""
                    if m.group(1) == "$":
                        return group
                    found = translated(group)
                    return group if found is None else found
                return re.sub(r"([$~])(\d)", put, into)
        colon = message.find(": ")
        if colon > 0:
            head, rest = message[:colon], translated(message[colon + 2:])
            if rest is not None:
                found = translated(head)
                return (head if found is None else found) + ": " + rest
        return None

    return translated


# Beispielwerte fuer die {...} in f-Strings des Servers
def sample(expression: str) -> str:
    if re.search(r"piece_name|piece\['name'\]|^name$", expression):
        return "Springinsfeld"
    if re.search(r"waiting\['name'\]", expression):
        return "Erika"
    if expression == "what":
        return "Sperrfeld"
    if expression == "names":
        return "A → B → A"
    if expression == "level":
        return "x"
    if "occupied" in expression:
        return "Springinsfeld"
    if re.search(r"rounds|label|LEVELS|engine", expression):
        return "5"
    if expression in ("flag",):
        return "royal"
    return "5"


def server_messages():
    """Alle Texte der Server-Dateien, die wie Saetze fuer Menschen aussehen."""
    for path in sorted(ROOT.glob("*.py")):
        # Betriebsprogramme: ihre Ausgaben sieht nur der Betreiber (backups.py:
        # die Anleitung in der heruntergeladenen Sicherung). preview_gate.py: die Anmeldung einer
        # Vorschau ist eine eigene Seite vor der Website, Deutsch und Englisch stehen darin nebeneinander.
        if path.name in ("deploy_engine.py", "export_top.py", "serve.py", "deploy_site.py", "releases.py",
                         "admin_password.py", "backups.py", "tournament_build.py", "load_control.py",
                         "preview_password.py", "preview_gate.py"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        skip = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
                first = node.body[0]
                if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                    skip.add(id(first.value))
            if isinstance(node, ast.JoinedStr):
                skip.update(id(part) for part in node.values)
            if isinstance(node, ast.Call):
                called = ast.unparse(node.func).split(".")[-1]
                if called in ("log", "print", "exit", "add_argument", "ArgumentParser", "execute", "executescript"):
                    skip.update(id(sub) for sub in ast.walk(node))
        for node in ast.walk(tree):
            if id(node) in skip:
                continue
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                shown = filled = node.value
            elif isinstance(node, ast.JoinedStr):
                shown = filled = ""
                for part in node.values:
                    if isinstance(part, ast.Constant):
                        shown += part.value
                        filled += part.value
                    else:
                        expression = ast.unparse(part.value)
                        shown += "{" + expression + "}"
                        filled += sample(expression)
            else:
                continue
            # nur ganze Saetze: Fragmente wie "ä" oder SQL zaehlen nicht
            if " " not in shown.strip() or not GERMAN.search(shown) or OPERATOR_ONLY.search(shown):
                continue
            if shown.lstrip().startswith(("SELECT", "UPDATE", "INSERT", "DELETE", "CREATE", "ALTER", "TEXT ", "--")):
                continue
            yield path.name, node.lineno, shown, filled


def main() -> int:
    english, patterns, levy = load_dictionary()
    used = check_scripts_and_pages(english, levy)
    for key in levy:
        if key not in english:
            problems.append(f"LEVY_TEXT: {key!r} gibt es in LANG_EN nicht")

    translated = translator(english, patterns)
    count = 0
    for name, line, shown, filled in server_messages():
        # So schreibt der Server in die Zugliste; das uebersetzt I18N.moveText
        if shown == " (eigene Figur)":
            continue
        count += 1
        result = translated(filled)
        if result is None:
            problems.append(f"{name}:{line}: Server-Meldung ohne Uebersetzung: {shown!r}   (Beispiel: {filled!r})")
        elif "-v" in sys.argv:
            print(f"  {filled!r} -> {result!r}")

    # Platzhalter muessen in beiden Sprachen dieselben sein
    for table, label in ((english, "LANG_EN"), (levy, "LEVY_TEXT")):
        for german, other in table.items():
            wanted, got = set(re.findall(r"\{\w+\}", german)), set(re.findall(r"\{\w+\}", other))
            if wanted != got:
                problems.append(f"{label}: andere Platzhalter bei {german!r}: {other!r}")

    for problem in problems:
        print(problem)
    print(f"{len(english)} Saetze, {len(patterns)} Muster, {len(levy)} Levy-Saetze; "
          f"{len(used)} Texte der Seiten und {count} Server-Meldungen geprueft: {len(problems)} Probleme")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
