#!/usr/bin/env python3
"""Prueft die Pruefung der Raetsel selbst (nnue-chess/generalized/src/puzzles.cpp, `puzzles --validate`).

Material-Raetsel: gemeldete falsche Raetsel (der Gegner schlaegt zurueck - Turm gegen gedeckten Turm ist kein Gewinn)
muessen durchfallen, gute bestehen; die schnelle und die einfache Pruefung (--slow) muessen dasselbe urteilen.
Matt-Raetsel (--validate-mate): ein zweiter erster Zug, der ebenfalls matt setzt, macht das Raetsel durchfallen.

Das Programm muss gebaut sein (cmake --build nnue-chess/generalized/build --target puzzles); fehlt es, wird
uebersprungen. Aufruf: python3 tests/test_puzzle_checks.py [programm]
"""
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import variants  # noqa: E402

failures = []


def check(condition: bool, message: str) -> None:
    print(("ok   " if condition else "FAIL ") + message, flush=True)
    if not condition:
        failures.append(message)


def line_text(start: list, line: list, alts=None) -> str:
    moves = start + line
    extra = ""
    if alts is not None:
        extra = " unique 1 allow %d %s" % (len(alts), " ".join(" ".join(str(n) for n in a[0][:4]) for a in alts))
    return "history %d %s line %d%s" % (len(moves), " ".join(" ".join(str(n) for n in m[:4]) for m in moves), len(line), extra)


def run(tool: str, items: list, flags: list) -> list:
    """Urteil je Raetsel (Hauptloesung): {"ok": bool, "reason": ...}"""
    results = []
    for item in items:   # ein Raetsel je Aufruf: jedes hat sein eigenes Spiel
        text = "\n".join([variants.to_protocol(item["definition"]),
                          line_text(item["start"], item["solution"], item["alternatives"])]) + "\n"
        out = subprocess.run([tool, *flags], input=text, capture_output=True, text=True, timeout=600).stdout.strip()
        results.append(json.loads(out.splitlines()[0]))
    return results


def main() -> None:
    tool = sys.argv[1] if len(sys.argv) > 1 else str(HERE.parents[1] / "nnue-chess" / "generalized" / "build" / "puzzles")
    if not Path(tool).exists():
        print(f"uebersprungen: {tool} ist nicht gebaut")
        return
    data = json.loads((HERE / "fixtures" / "puzzle_checks.json").read_text(encoding="utf-8"))
    bad = run(tool, data["bad"], ["--validate"])
    good = run(tool, data["good"], ["--validate"])
    for item, result in zip(data["bad"], bad):
        check(not result["ok"], f"falsches Material-Raetsel {item['id']} ({item['game']}) faellt durch: {result.get('reason')}")
    for item, result in zip(data["good"], good):
        check(result["ok"], f"gutes Material-Raetsel {item['id']} ({item['game']}) besteht: {result.get('reason')}")
    check(any(r.get("reason") == "recapture" for r in bad), "ein Rueckschlag wird als solcher erkannt (Turm gegen Turm)")
    slow_bad = run(tool, data["bad"], ["--validate", "--slow"])
    slow_good = run(tool, data["good"], ["--validate", "--slow"])
    check([r["ok"] for r in bad] == [r["ok"] for r in slow_bad] and [r["ok"] for r in good] == [r["ok"] for r in slow_good],
          "die schnelle und die einfache Pruefung urteilen gleich")
    for item, result in zip(data.get("mate_bad", []), run(tool, data.get("mate_bad", []), ["--validate-mate"])):
        check(not result["ok"], f"Matt-Raetsel mit zweitem Matt-Zug faellt durch: {result.get('reason')}")
    for item, result in zip(data.get("mate_good", []), run(tool, data.get("mate_good", []), ["--validate-mate"])):
        check(result["ok"], f"gutes Matt-Raetsel (Matt in {item['mate_in']}) besteht: {result.get('reason')}")
    # Motive der Matt-Raetsel: Erstickungsmatt, Grundreihenmatt, Doppelschach, Abzug (bei Matt in 1 ohne "Mit Schach")
    for item, result in zip(data.get("mate_themes", []), run(tool, data.get("mate_themes", []), ["--validate-mate"])):
        check(result["ok"] and result.get("themes") == item["expect"],
              f"Matt-Motive {item['game']} (Matt in {item['mate_in']}): {result.get('themes')} erwartet {item['expect']}")
    if failures:
        print(f"\n{len(failures)} Pruefung(en) fehlgeschlagen")
        sys.exit(1)
    print("\nalle Pruefungen bestanden")


if __name__ == "__main__":
    main()
