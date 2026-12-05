# Mitmachen bei ToMateTo

Schön, dass du helfen willst! *(Short version in English: fork, create a branch, open a pull request against `main`. Contributions are licensed under GPL-3.0.)*

## Was ist ToMateTo?

ToMateTo („to check mate Torge“) begann als selbst geschriebene Schach-Engine in C++. Daraus ist eine Website für Schach **und eigene Schachvarianten** geworden ([tomateto.win](https://tomateto.win)): Man baut im Editor Spiele mit eigenen Figuren und Regeln, spielt sie gegen Menschen oder gegen eine Engine, die jedes Spiel per Self-Play lernt, und bewertet sie.

| Ordner | Inhalt |
|---|---|
| `toMateTo_engine/` | die ursprüngliche Bitboard-Engine (Zuggenerator, Tabellen, Suche) |
| `variant_movegen/` | allgemeiner Zuggenerator für Varianten (Brett 3×3 bis 20×20, bis zu 20 Figurenarten) |
| `nnue-chess/` | NNUE-Netz, Suche und Training für normales Schach |
| `nnue-chess/generalized/` | ein NNUE für beliebige Varianten, mit Self-Play-Training |
| `website/` | die Website: Python-Standardbibliothek, ohne Web-Framework |
| `engine_server/`, `chess_gui/` | ältere Oberflächen |

Mehr steht in den READMEs der Ordner.

## Loslegen

Gebraucht werden Linux (oder WSL), `git`, `cmake` ≥ 3.16, ein C++-Compiler und Python ≥ 3.10. Die alte grafische Oberfläche im Wurzelverzeichnis braucht zusätzlich SFML 2.5.

Website lokal starten:

```bash
cd website
python3 deploy_engine.py movegen              # Zuggenerator bauen
python3 deploy_engine.py classic --activate   # klassische Engine bauen
python3 deploy_engine.py variants             # Computergegner für eigene Spiele
python3 server.py                             # läuft auf http://localhost:8080
```

Tests:

```bash
python3 website/tests/test_website.py         # alles (einige Minuten)
python3 website/tests/test_i18n.py            # fehlt eine Übersetzung?
website/tests/run_e2e.sh                      # Klick-Tests im Browser

cmake -S variant_movegen -B variant_movegen/build && cmake --build variant_movegen/build -j
variant_movegen/build/test_movegen

cmake -S nnue-chess/generalized -B nnue-chess/generalized/build && cmake --build nnue-chess/generalized/build -j
nnue-chess/generalized/build/test_gnn
```

## So kommt deine Änderung ins Projekt

1. Repository **forken** und den Fork klonen.
2. Für jede Sache einen eigenen Branch anlegen: `git switch -c kurze-beschreibung`.
3. Ändern, passende Tests laufen lassen, committen.
4. Den Branch in deinen Fork pushen und einen **Pull Request** gegen `main` öffnen. Beschreibe, was sich ändert, warum, und wie du es geprüft hast.

Über jeden Pull Request entscheidet der Maintainer ([@TorgeSchwark](https://github.com/TorgeSchwark)); nur er schreibt in `main`. Bei größeren Vorhaben bitte vorher ein Issue aufmachen, damit nichts umsonst gebaut wird.

## Ein paar Regeln

* Kleine, abgeschlossene Pull Requests werden am schnellsten angenommen.
* Texte der Website sind deutsch; jede neue Meldung braucht auch die englische Fassung in `website/static/lang-en.js`.
* Neue Zugregeln gehören in `variant_movegen/` **und** in die unabhängige Vergleichsumsetzung `variant_movegen/tests/test_extended_rules.py`.
* Änderungen an der Spielstärke bitte mit Messung belegen (Partien gegen die vorige Fassung).
* Keine großen Dateien (Trainingsdaten, Videos, Programme) und keine Passwörter, Schlüssel oder persönlichen Daten committen.
* Die Website sammelt keine Daten, die auf einzelne Personen schließen lassen. Das soll so bleiben.
* Sicherheitslücken bitte nicht als öffentliches Issue melden, sondern privat über GitHub oder den Feedback-Knopf der Website.

## Lizenz

ToMateTo steht unter der [GPL-3.0](LICENSE). Mit einem Pull Request erklärst du, dass du den Beitrag selbst geschrieben hast (oder weitergeben darfst) und dass er unter derselben Lizenz veröffentlicht wird. Fremder Code in `nnue-chess/third_party/` behält seine eigene Lizenz.
