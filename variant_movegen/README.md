# Allgemeiner Zuggenerator

Zuggenerator für Schachvarianten: Brett 3×3 bis 20×20, bis zu 20
Figurentypen. Jede Regel ist Daten, keine ist fest auf Standardschach
verdrahtet. Standardschach ist nur eine der möglichen Beschreibungen
(`src/standard.cpp`).

```
src/variant.h      Beschreibung einer Variante
src/movegen.*      Zugerzeugung, Schachprüfung, Perft
src/standard.*     Standardschach, FEN, UCI-Notation
src/main.cpp       vmg_cli: Textprotokoll rein, JSON raus (Format im Dateikopf)
tests/             Perft gegen Referenzzahlen + Tests der Sonderregeln
```

```bash
cmake -S . -B build && cmake --build build -j
./build/test_movegen          # --quick lässt die tiefsten Perft-Stufen weg
echo "standard perft 5 go" | ./build/vmg_cli
```

Er ist auf Allgemeinheit ausgelegt, nicht auf Tempo: Brett als Feldliste,
Legalität durch Ausführen und Prüfen. Das reicht für die Website um
Größenordnungen, ersetzt aber nicht den Bitboard-Generator der Engine.

Zusatzregeln je Figurenart (Befehle `extend` und `ward`, Format im Kopf von `src/main.cpp`): eigene
Figuren schlagen, Verwandlung beim Ziehen oder Schlagen (auch „beliebig“, Ziel `-2`), Sperrfelder und
Abwehrfelder, Evolution (`evolve`, Zugart 4: Verwandlung ohne zu ziehen). Sperr- und Abwehrfelder wirken
nur, solange sie leer sind: dann sind sie Wände (weder hinein noch gleitend hindurch), Sperrfelder für alle
anderen Figuren, Abwehrfelder nur für den Gegner.

Die schnelle Schachprüfung (vom König aus) gilt nur ohne Sperr- und Abwehrfelder, sonst wird das Brett
vollständig durchsucht. `tests/test_extended_rules.py` vergleicht gegen eine unabhängige Umsetzung in
Python.

Die Regeln im Einzelnen stehen in `../website/README.md` unter *Eigene Spiele*.
