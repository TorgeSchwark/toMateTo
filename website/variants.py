"""Eigene Spiele: pruefen, in das Format des Zuggenerators uebersetzen.

Format einer Variante (JSON):
  {"name": str, "width": 3..20, "height": 3..20, "castle_step": 2..7,
   "pieces": [{"name": str, "image": 0..21,
               "slides": [[ziehen, schlagen] x 8],   # N,NO,O,SO,S,SW,W,NW
                                                     # Weite; 0 = nicht, -1 = unbegrenzt
               "jumps": [[dx, dy, ziehen, schlagen]],
               "royal": bool, "castle_partner": bool, "pawn": bool,
               "double_step": bool, "en_passant": bool, "promotion": bool,
               "start": [[x, y]]}]}                  # Weiss; y=0 ist unten

Erweiterte Regeln (im Editor hinter dem Regler "Erweiterte Regeln"). Die
Schluessel stehen nur dann in einer Figur, wenn sie benutzt werden:
  "capture_own": true                       darf eigene Figuren schlagen
  "transform_capture": {"to": i, "forced": bool}   beim Schlagen zu Figur i
  "transform_move":    {"to": i, "forced": bool}   bei jedem Zug zu Figur i
  "evolve":            {"to": i}                   statt zu ziehen zu Figur i werden
        statt i auch "any": die neue Figur wird beim Zug gewaehlt (wie bei der
        Umwandlung) - weder Koenig noch Bauer noch sie selbst und keine, die
        ueber ihre Verwandlungen wieder frei waehlen duerfte
  "blocks": [[dx, dy]]                      Sperrfelder (leer: zu fuer beide Teams)
  "wards":  [[dx, dy]]                      Abwehrfelder (leer: zu nur fuer Gegner)
        Figuren gleiten durch die leeren Felder (duerfen aber nicht darauf);
        noch ohne Knopf im Editor
Verwandlungen fuehren nie zurueck, und ein Koenig verwandelt sich nie (auch
wird keine Figur zum Koenig).

Richtungen, Spruenge und Sperrfelder gelten aus Sicht der Figur (+y =
vorwaerts). Schwarz ist die Spiegelung von Weiss: Startfeld (x, hoehe-1-y),
Zugrichtung gedreht.
"""

from __future__ import annotations

import copy
import functools
import json
import random

from movegen import Movegen

MIN_SIZE, MAX_SIZE = 3, 20
MAX_TYPES = 20
IMAGE_COUNT = 22
MAX_ROYALS = 4
MAX_SLIDE = MAX_SIZE - 1
UNLIMITED = -1
FLAGS = ("royal", "castle_partner", "pawn", "double_step", "en_passant", "promotion")
TRANSFORMS = ("transform_capture", "transform_move", "evolve")
# "extend"-Abschnitt des Zuggenerators; Abwehrfelder haben einen eigenen
EXTEND_SECTION = ("capture_own", *TRANSFORMS, "blocks")
EXTENDED = (*EXTEND_SECTION, "wards")
ANY = "any"        # Verwandlung "beliebig"
ANY_CODE = -2      # so heisst sie fuer vmg_cli
MATE_CHECK_MOVES = 80  # so viele erste Zuege prueft der Aufbau-Check hoechstens
MAX_BLOCKS = (2 * MAX_SLIDE + 1) ** 2 - 1


class VariantError(ValueError):
    """Fehlermeldung, die der Spieler lesen soll."""


def _integer(value: object, low: int, high: int, what: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise VariantError(f"{what}: ganze Zahl von {low} bis {high} erwartet.")
    return value


def _flag(value: object, what: str) -> bool:
    if value in (True, False, 0, 1):
        return bool(value)
    raise VariantError(f"{what}: ja oder nein erwartet.")


def _text(value: object, limit: int, what: str) -> str:
    if not isinstance(value, str):
        raise VariantError(f"{what} fehlt.")
    text = " ".join(value.split())
    if not text or len(text) > limit or not text.isprintable():
        raise VariantError(f"{what}: 1 bis {limit} Zeichen.")
    return text


def _list(value: object, longest: int, what: str) -> list:
    if not isinstance(value, list) or len(value) > longest:
        raise VariantError(f"{what}: ungueltige Liste.")
    return value


def normalize(data: object, one_king: bool = False) -> dict:
    """Prueft alles und gibt eine saubere Kopie zurueck (unbekannte Felder
    werden verworfen)."""
    if not isinstance(data, dict):
        raise VariantError("Ungueltige Spielbeschreibung.")
    name = _text(data.get("name"), 40, "Name des Spiels")
    width = _integer(data.get("width"), MIN_SIZE, MAX_SIZE, "Brettbreite")
    height = _integer(data.get("height"), MIN_SIZE, MAX_SIZE, "Bretthoehe")
    castle_step = _integer(data.get("castle_step", 2), 2, 7, "Rochade-Schrittweite")

    raw_pieces = _list(data.get("pieces"), MAX_TYPES, "Figuren")
    if not raw_pieces:
        raise VariantError("Das Spiel braucht mindestens eine Figur.")

    pieces, images, names, occupied = [], set(), set(), {}
    royals = placements = 0
    for number, raw in enumerate(raw_pieces, 1):
        if not isinstance(raw, dict):
            raise VariantError(f"Figur {number} ist ungueltig.")
        piece_name = _text(raw.get("name"), 24, f"Name von Figur {number}")
        if piece_name.casefold() in names:
            raise VariantError(f"Der Figurenname '{piece_name}' ist doppelt.")
        names.add(piece_name.casefold())
        image = _integer(raw.get("image"), 0, IMAGE_COUNT - 1, f"{piece_name}: Figurenbild")
        if image in images:
            raise VariantError(f"{piece_name}: Dieses Bild benutzt schon eine andere Figur.")
        images.add(image)

        flags = {flag: _flag(raw.get(flag, False), f"{piece_name}: {flag}") for flag in FLAGS}
        if flags["royal"] and flags["castle_partner"]:
            raise VariantError(f"{piece_name}: Eine Figur kann nicht König und Rochade-Partner zugleich sein.")
        if flags["royal"] and flags["pawn"]:
            raise VariantError(f"{piece_name}: Eine Figur kann nicht König und Bauer zugleich sein.")
        if not flags["pawn"]:
            flags["double_step"] = flags["en_passant"] = flags["promotion"] = False

        slides = _list(raw.get("slides"), 8, f"{piece_name}: Gleitrichtungen")
        if len(slides) != 8 or any(not isinstance(s, list) or len(s) != 2 for s in slides):
            raise VariantError(f"{piece_name}: Für alle 8 Richtungen werden zwei Weiten erwartet.")
        slides = [[_integer(value, UNLIMITED, MAX_SLIDE, f"{piece_name}: Gleitweite") for value in pair]
                  for pair in slides]

        jumps, seen_jumps = [], set()
        for jump in _list(raw.get("jumps", []), (2 * MAX_SLIDE + 1) ** 2 - 1, f"{piece_name}: Sprungfelder"):
            if not isinstance(jump, list) or len(jump) != 4:
                raise VariantError(f"{piece_name}: ungültiges Sprungfeld.")
            dx = _integer(jump[0], -MAX_SLIDE, MAX_SLIDE, f"{piece_name}: Sprungweite")
            dy = _integer(jump[1], -MAX_SLIDE, MAX_SLIDE, f"{piece_name}: Sprungweite")
            move = _flag(jump[2], f"{piece_name}: Sprung")
            capture = _flag(jump[3], f"{piece_name}: Sprung")
            if (dx, dy) == (0, 0) or (dx, dy) in seen_jumps:
                raise VariantError(f"{piece_name}: ungültiges oder doppeltes Sprungfeld.")
            seen_jumps.add((dx, dy))
            if move or capture:
                jumps.append([dx, dy, int(move), int(capture)])

        start = []
        for square in _list(raw.get("start", []), MAX_SIZE * MAX_SIZE, f"{piece_name}: Startfelder"):
            if not isinstance(square, list) or len(square) != 2:
                raise VariantError(f"{piece_name}: ungültiges Startfeld.")
            x = _integer(square[0], 0, width - 1, f"{piece_name}: Startfeld (Linie)")
            y = _integer(square[1], 0, height - 1, f"{piece_name}: Startfeld (Reihe)")
            for occupied_square in ((x, y), (x, height - 1 - y)):
                if occupied_square in occupied:
                    raise VariantError(
                        f"{piece_name}: Das Startfeld überschneidet sich (auch gespiegelt für Schwarz) "
                        f"mit {occupied[occupied_square]}.")
            if y == height - 1 - y:
                raise VariantError(f"{piece_name}: In der mittleren Reihe fielen Weiß und Schwarz aufeinander.")
            occupied[(x, y)] = piece_name
            occupied[(x, height - 1 - y)] = piece_name
            start.append([x, y])
        placements += len(start)
        if flags["royal"]:
            royals += len(start)

        pieces.append({"name": piece_name, "image": image, "slides": slides, "jumps": jumps, **flags,
                       "start": start, **_extended(raw, piece_name, len(raw_pieces))})

    _check_transforms(pieces)
    if placements == 0:
        raise VariantError("Keine Figur steht am Anfang auf dem Brett - bitte Startfelder wählen.")
    if one_king and (royals != 1 or sum(p["royal"] for p in pieces) != 1):
        raise VariantError("Es muss genau einen König geben: eine Figur mit „König“, auf genau einem Startfeld.")
    if royals > MAX_ROYALS:
        raise VariantError(f"Höchstens {MAX_ROYALS} Könige pro Seite.")
    if any(p["promotion"] for p in pieces) and all(p["royal"] or p["pawn"] for p in pieces):
        raise VariantError("Zum Umwandeln braucht es eine Figur, die weder König noch Bauer ist.")

    return {"name": name, "width": width, "height": height, "castle_step": castle_step, "pieces": pieces}


def _extended(raw: dict, name: str, piece_count: int) -> dict:
    """Die erweiterten Regeln einer Figur - nur die benutzten."""
    out = {}
    if _flag(raw.get("capture_own", False), f"{name}: eigene Figuren schlagen"):
        out["capture_own"] = True
    for key, what in zip(TRANSFORMS, ("Verwandlung beim Schlagen", "Verwandlung beim Ziehen", "Evolution")):
        change = raw.get(key)
        if change is None:
            continue
        if not isinstance(change, dict):
            raise VariantError(f"{name}: {what} ist ungültig.")
        to = change.get("to")
        if to != ANY:
            to = _integer(to, 0, piece_count - 1, f"{name}: {what} (Zielfigur)")
        forced = _flag(change.get("forced", False), f"{name}: {what}")
        out[key] = {"to": to, "forced": forced and key != "evolve"}  # Evolution ist nie Pflicht
    for key, many, one in (("blocks", "Sperrfelder", "Sperrfeld"), ("wards", "Abwehrfelder", "Abwehrfeld")):
        offsets, seen = [], set()
        for offset in _list(raw.get(key, []), MAX_BLOCKS, f"{name}: {many}"):
            if not isinstance(offset, list) or len(offset) != 2:
                raise VariantError(f"{name}: ungültiges {one}.")
            dx = _integer(offset[0], -MAX_SLIDE, MAX_SLIDE, f"{name}: {one}")
            dy = _integer(offset[1], -MAX_SLIDE, MAX_SLIDE, f"{name}: {one}")
            if (dx, dy) == (0, 0) or (dx, dy) in seen:
                raise VariantError(f"{name}: ungültiges oder doppeltes {one}.")
            seen.add((dx, dy))
            offsets.append([dx, dy])
        if offsets:
            out[key] = offsets
    return out


def _chooses_freely(piece: dict) -> bool:
    return any(piece.get(key, {}).get("to") == ANY for key in TRANSFORMS)


def free_choices(pieces: list, number: int) -> list:
    """Was Figur `number` bei "beliebig" waehlen darf (wie im Zuggenerator)."""
    leads = [_chooses_freely(piece) for piece in pieces]
    for _ in pieces:
        for i, piece in enumerate(pieces):
            if any(piece.get(key) and piece[key]["to"] != ANY and leads[piece[key]["to"]] for key in TRANSFORMS):
                leads[i] = True
    return [i for i, piece in enumerate(pieces)
            if i != number and not piece["royal"] and not piece["pawn"] and not leads[i]]


def _check_transforms(pieces: list) -> None:
    """Regeln, die erst mit allen Figuren pruefbar sind."""
    edges = {}
    for number, piece in enumerate(pieces):
        for key in TRANSFORMS:
            if key not in piece:
                continue
            if piece["royal"]:
                raise VariantError(f"{piece['name']}: Ein König kann sich nicht verwandeln.")
            to = piece[key]["to"]
            if to == ANY:
                targets = free_choices(pieces, number)
                if not targets:
                    raise VariantError(f"{piece['name']}: Für „beliebig“ braucht es eine Figur zur Wahl – weder König "
                                       "noch Bauer noch eine, die selbst beliebig wählt.")
            elif pieces[to]["royal"]:
                raise VariantError(f"{piece['name']}: Keine Figur kann sich in einen König verwandeln.")
            else:
                targets = [to]
            edges.setdefault(number, []).extend(targets)
    done = set()

    def walk(number: int, path: list) -> None:
        if number in path:
            names = " → ".join(pieces[i]["name"] for i in [*path[path.index(number):], number])
            raise VariantError(f"Verwandlungen dürfen nicht zurückführen: {names}.")
        if number in done:
            return
        for target in edges.get(number, []):
            walk(target, [*path, number])
        done.add(number)

    for number in edges:
        walk(number, [])


def uses_extended_rules(variant: dict) -> bool:
    return any(key in piece for piece in variant["pieces"] for key in EXTENDED)


def to_protocol(variant: dict) -> str:
    """Textformat fuer vmg_cli. Enthaelt nur Zahlen - keine Namen. Ohne
    erweiterte Regeln ist es genau das alte Format (an ihm haengen auch die
    trainierten Netze, siehe variant_engine.rules_key)."""
    words = ["variant", variant["width"], variant["height"], variant["castle_step"], len(variant["pieces"])]
    for piece in variant["pieces"]:
        words.append("type")
        words += [int(piece[flag]) for flag in FLAGS]
        for index in (0, 1):
            words += [MAX_SLIDE if pair[index] == UNLIMITED else pair[index] for pair in piece["slides"]]
        words.append(len(piece["jumps"]))
        for jump in piece["jumps"]:
            words += jump
    starts = [(number, x, y) for number, piece in enumerate(variant["pieces"]) for x, y in piece["start"]]
    words += ["start", len(starts)]
    for entry in starts:
        words += entry
    extended = [(number, piece) for number, piece in enumerate(variant["pieces"])
                if any(key in piece for key in EXTEND_SECTION)]
    if extended:
        words += ["extend", len(extended)]
        for number, piece in extended:
            words += [number, int(piece.get("capture_own", False))]
            for key in TRANSFORMS[:2]:
                change = piece.get(key)
                words += ([(2 if change["forced"] else 1), ANY_CODE if change["to"] == ANY else change["to"]]
                          if change else [0, -1])
            words.append(len(piece.get("blocks", [])))
            for offset in piece.get("blocks", []):
                words += offset
    warding = [(number, piece) for number, piece in enumerate(variant["pieces"]) if piece.get("wards")]
    if warding:
        words += ["ward", len(warding)]
        for number, piece in warding:
            words += [number, len(piece["wards"])]
            for offset in piece["wards"]:
                words += offset
    evolving = [(number, piece["evolve"]["to"]) for number, piece in enumerate(variant["pieces"]) if piece.get("evolve")]
    if evolving:
        words += ["evolve", len(evolving)]
        for number, to in evolving:
            words += [number, ANY_CODE if to == ANY else to]
    return " ".join(map(str, words))


@functools.lru_cache(maxsize=64)
def protocol_of(definition: str) -> str:
    """to_protocol fuer die gespeicherte Beschreibung (JSON-Text): Partien fragen sie
    bei jeder Ansicht - fuer dieselbe wird nur einmal gerechnet."""
    return to_protocol(json.loads(definition))


def _square(variant: dict, index: int) -> str:
    return chr(ord("a") + index % variant["width"]) + str(index // variant["width"] + 1)


def _start_problem(variant: dict, state: dict) -> str | None:
    """Was die Startstellung ungueltig macht - oder None."""
    pieces = variant["pieces"]
    if state["check_w"] or state["check_b"]:
        kings = {sq for sq, cell in enumerate(state["cells"]) if cell and cell[1] == 1 and pieces[cell[0]]["royal"]}
        # Welche weisse Figur greift den schwarzen Koenig an? Aus den
        # Angriffsfeldern: als erlaubter Zug steht das oft nicht da, weil durch
        # die Spiegelung auch der weisse Koenig angegriffen ist.
        for source, targets in sorted(state["attacks"].items(), key=lambda item: int(item[0])):
            cell = state["cells"][int(source)]
            if cell and cell[1] == 0 and kings.intersection(targets):
                return (f"In der Startstellung steht ein König im Schach: {pieces[cell[0]]['name']} auf "
                        f"{_square(variant, int(source))} könnte ihn sofort schlagen (für Schwarz gilt das gespiegelt).")
        return "In der Startstellung steht ein König im Schach."
    if state["status"] != "ongoing":
        return "In der Startstellung hat Weiß keinen Zug."
    return None


def check_start(movegen: Movegen, variant: dict) -> None:
    """Regeln, die man erst mit dem Zuggenerator pruefen kann."""
    problem = _start_problem(variant, movegen.variant_state(to_protocol(variant), []))
    if problem:
        raise VariantError(problem)


def inspect_start(movegen: Movegen, variant: dict) -> dict:
    """Fuer den Editor: was die Startstellung ungueltig macht, und Hinweise."""
    protocol = to_protocol(variant)
    state = movegen.variant_state(protocol, [])
    problem = _start_problem(variant, state)
    if problem:
        return {"problems": [problem], "hints": []}
    pieces, hints = variant["pieces"], []
    if all(pieces[cell[0]]["royal"] for cell in state["cells"] if cell):
        hints.append("Außer den Königen steht keine Figur auf dem Brett – so kann niemand gewinnen.")
    # Matt im ersten Zug? (auf sehr grossen Brettern zu teuer)
    if variant["width"] * variant["height"] <= 144 and len(state["legal"]) <= MATE_CHECK_MOVES:
        for move in state["legal"]:
            if movegen.variant_state(protocol, [move[:4]])["status"] == "checkmate":
                piece = pieces[state["cells"][move[0]][0]]["name"]
                hints.append(f"Weiß kann schon im ersten Zug mattsetzen: {piece} "
                             f"{_square(variant, move[0])}–{_square(variant, move[1])}.")
                break
    return {"problems": [], "hints": hints}


def standard_chess() -> dict:
    """Standardschach als eingebaute Variante (und Vorlage fuer eigene)."""
    u = UNLIMITED

    def piece(name, image, start, directions=(), reach=u, jumps=(), **flags):
        slides = [[reach, reach] if d in directions else [0, 0] for d in range(8)]
        entry = {"name": name, "image": image, "slides": slides, "jumps": [list(j) for j in jumps],
                 "start": [list(s) for s in start]}
        entry.update({flag: flags.get(flag, False) for flag in FLAGS})
        return entry

    knight = [(dx, dy, 1, 1) for dx, dy in
              ((1, 2), (2, 1), (2, -1), (1, -2), (-1, -2), (-2, -1), (-2, 1), (-1, 2))]
    pawn = piece("Bauer", 5, [(x, 1) for x in range(8)], pawn=True, double_step=True, en_passant=True,
                 promotion=True)
    pawn["slides"][0] = [1, 0]                       # vorwaerts nur ziehen
    pawn["slides"][1] = pawn["slides"][7] = [0, 1]   # schraeg nur schlagen
    return {"name": "Standardschach", "width": 8, "height": 8, "castle_step": 2, "pieces": [
        piece("König", 0, [(4, 0)], directions=range(8), reach=1, royal=True),
        piece("Dame", 1, [(3, 0)], directions=range(8)),
        piece("Turm", 2, [(0, 0), (7, 0)], directions=(0, 2, 4, 6), castle_partner=True),
        piece("Läufer", 3, [(2, 0), (5, 0)], directions=(1, 3, 5, 7)),
        piece("Springer", 4, [(1, 0), (6, 0)], jumps=knight),
        pawn,
    ]}


# ---------------------------------------------------------------- 960 fuer jedes Spiel

def _color_bound(piece: dict) -> bool:
    """Erreicht die Figur nur Felder einer Farbe (wie der Laeufer)? Dann bleibt
    sie beim Mischen auf ihrer Feldfarbe."""
    if any(pair[0] or pair[1] for direction, pair in enumerate(piece["slides"]) if direction % 2 == 0):
        return False
    return all((jump[0] + jump[1]) % 2 == 0 for jump in piece["jumps"])


def chess960(definition: dict, movegen: Movegen | None = None, rng=None) -> dict:
    """Dasselbe Spiel mit gemischter Grundaufstellung (wie Chess960, fuer jedes Spiel):
    Die Figuren ausser den Bauern tauschen ihre Startfelder innerhalb derselben Reihe,
    Schwarz bekommt wie immer das Spiegelbild. Figuren, die nur Felder einer Farbe
    erreichen, bleiben auf ihrer Feldfarbe. Rochade gibt es nicht. Die urspruengliche
    Aufstellung steht unter "chess960" (fuer das trainierte Netz, siehe base_definition)."""
    rng = rng or random.SystemRandom()
    base = copy.deepcopy(base_definition(definition))
    original = {"starts": [piece["start"] for piece in base["pieces"]],
                "castle": [bool(piece.get("castle_partner")) for piece in base["pieces"]]}
    rows: dict = {}
    for number, piece in enumerate(base["pieces"]):
        if not piece.get("pawn"):
            for x, y in piece["start"]:
                rows.setdefault(y, []).append((number, x))
    fallback = None
    for _ in range(80):
        result = copy.deepcopy(base)
        for piece in result["pieces"]:
            piece["castle_partner"] = False
            if not piece.get("pawn"):
                piece["start"] = []
        fits = True
        for y, entries in sorted(rows.items()):
            numbers = [number for number, _ in entries]
            rng.shuffle(numbers)
            for number in set(numbers):
                if _color_bound(base["pieces"][number]):
                    before = sorted((x + y) % 2 for n, x in entries if n == number)
                    after = sorted((x + y) % 2 for n, (_, x) in zip(numbers, entries) if n == number)
                    fits = fits and before == after
            for number, (_, x) in zip(numbers, entries):
                result["pieces"][number]["start"].append([x, y])
        if not fits:
            continue
        result["chess960"] = original
        if movegen is not None and _start_problem(result, movegen.variant_state(to_protocol(result), [])):
            continue
        fallback = fallback or result
        # moeglichst nicht die alte Aufstellung (bei sehr wenigen Figuren kann es nicht anders sein)
        if [piece["start"] for piece in result["pieces"]] != original["starts"]:
            return result
    if fallback is None:
        fallback = copy.deepcopy(base)
        for piece in fallback["pieces"]:
            piece["castle_partner"] = False
        fallback["chess960"] = original
    return fallback


def base_definition(definition: dict) -> dict:
    """Die Regeln mit der urspruenglichen Aufstellung (ohne 960). An ihr haengt das
    trainierte Netz des Spiels."""
    original = definition.get("chess960")
    if not isinstance(original, dict):
        return definition
    base = copy.deepcopy(definition)
    del base["chess960"]
    for piece, start, castle in zip(base["pieces"], original.get("starts", []), original.get("castle", [])):
        piece["start"] = start
        piece["castle_partner"] = castle
    return base
