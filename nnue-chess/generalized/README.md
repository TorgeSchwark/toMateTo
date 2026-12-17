# Generalisiertes NNUE und Self-Play-Pipeline

Ein NNUE, dessen Gewichte aus den **Regeln** eines Spiels erzeugt werden (`src/model.h`). Es bewertet
deshalb auch Spiele und Figuren, die es noch nie gesehen hat. Dazu kommt ein ebenso aus den Regeln
erzeugtes **Fokus-Netz** (Policy-Netz, `src/policy.h`). Beide sind für **jedes neue Spiel sofort**
einsatzbereit. `pipeline.py` trainiert sie durch Self-Play auf **ein bestimmtes Spiel** weiter, und
das für jedes Spiel aus dem Editor.

## Aufbau

| Datei | Aufgabe |
|---|---|
| `src/encoding.*`, `src/model.h` | Merkmale aus den Regeln, Bewertungsnetz (RuleNNUE) |
| `src/tactics.*` | Angriffskarten und Abtauschbewertung (SEE) für beliebige Figuren |
| `src/search.*` | Alpha-Beta-Suche; jedes Beschneide-/Sortierverfahren einzeln schaltbar (`SearchOptions`) |
| `src/policy.*`, `src/policy_trainer.h` | Fokus-Netz: Merkmale je Zug, Tabellen je Spiel, Training |
| `src/levels.*` | Spielstufen Anfänger / Mittel / Stark |
| `src/insights.cpp` | Einblicke für die Info-Seite eines trainierten Spiels (`insights.json`) |
| `src/arena.cpp`, `src/players.*` | Messwerkzeug: Maßstäbe, Patzerquote, Suchtiefe |
| `tests/test_gnn.cpp` | Gradientenproben (beide Netze), Suche = Training, SEE, Suchvarianten, Stufen |
| `src/bench.cpp` | Tempo und Prüfsummen: eine reine Beschleunigung darf Züge, Werte und Knotenzahlen nicht ändern |
| `chess_elo.py` | Stärke in Standardschach gegen Stockfish (`UCI_Elo`), siehe [unten](#stärke-in-standardschach) |

## Benutzen

```bash
cd nnue-chess/generalized
python3 pipeline.py --list                          # Spiele auf der Website
python3 pipeline.py --site-game BlizzardChess       # Nummer oder Name
python3 pipeline.py --game meinspiel.txt            # Spieldatei im Format von vmg_cli
python3 pipeline.py --standard
python3 pipeline.py --watch                         # jedes Website-Spiel nacheinander, auch neue
python3 pipeline.py --status                        # Stand aller Läufe
```

Wichtige Optionen:

- `--iterations 10`: Runden je Aufruf (bei `--watch` das Ziel je Spiel)
- `--hours 2`: Zeitgrenze
- `--threads N`: Zahl der Threads
- `--quick`: winzige Probeläufe in einem eigenen Ordner `…-quick`

Anhalten geht mit Strg+C oder `pkill -f pipeline.py`. Derselbe Aufruf macht danach nach der letzten
fertigen Runde weiter. Mit `--watch`
trainiert die Pipeline jedes gespeicherte Spiel, das noch keine fertigen Runden hat, und schaut danach
alle 5 Minuten nach neuen.

## Eine Runde

| Schritt | Programm | Was passiert |
|---|---|---|
| Self-Play | `selfplay` | Das beste Netz spielt gegen sich selbst (Suche `classic`, 4000 Knoten – [warum](#womit-die-daten-erzeugt-werden)), mit zufälligen Eröffnungen und 5 % Zufallszügen. Gespeichert werden ruhige Stellungen mit Suchwert und Ergebnis, dazu je Partie 24 **Lehrerzüge** (Stellung + gewählter Zug). Jede 10. Partie ist nur zum Prüfen da. |
| Training | `train --init --keep-last 1` | Weitertraining mit den Partien der letzten 4 Runden, 8 Durchgänge, Lernziel zu 75 % Suchwert und 25 % Ergebnis ([warum](#lernziel-und-übernahme)). Ob die neue Fassung besser ist, entscheidet nur das Duell. |
| Fokus-Netz | `train_policy --init` | Lernt die Lehrerzüge. Es wird nur ersetzt, wenn es auf den Prüfpartien dieser Runde besser vorhersagt. |
| Duell | `match` | Das neue Netz ersetzt das beste nur mit mindestens 52 % aus 200 Partien (beide Seiten mit dem neuen Fokus-Netz). Nach `--patience` abgelehnten Runden in Folge hört die Pipeline mit diesem Spiel auf (Abbruchbedingung). |
| Messung | `match` | Fortschritt gegen die Bewertung „nach Regeln“ und gegen den Ausgangsstand (Startnetz + Start-Fokus-Netz), immer mit denselben Eröffnungen. |

Alle Partien laufen mit **fester Knotenzahl** je Zug. Die Ergebnisse hängen deshalb nicht davon ab, wie
ausgelastet der Rechner ist.

## Ergebnisse je Spiel: `runs/<Name>-<Regel-Hash>/`

- `best.gnn`, `best.pol`: das beste Netz und Fokus-Netz
- `history.csv`: je Runde Partien, Duell, Stärke mit 95 %-Bereich und Treffer des Fokus-Netzes
- `piece_values.txt`: gelernte Figurenwerte
- `log.txt`: Ausgaben aller Programme

Wird ein Spiel im Editor geändert, ändert sich der Hash. Dann beginnt ein neuer Lauf, der alte bleibt
erhalten. Läufe von früher bekommen beim nächsten Start das allgemeine Fokus-Netz und messen ihre Stärke
neu (die Suche hat sich geändert).

### Zwischen zwei Rechnern (Pi ↔ Laptop)

`website/deploy/train_top3.sh` und `push_to_pi.sh` legen einen Stand vom anderen Rechner unter
`runs/<Spiel>/incoming/` ab. Die Pipeline übernimmt ihn **vor jeder Runde**, wenn darin mehr Training
steckt (`trained_positions`), und trainiert von dort weiter. Die Website veröffentlicht ihn sofort
(`deploy_engine.py variants --nets-only`). Übertragen werden nur Netze, Verlauf und Regeln, keine
Partiedaten.

## Suche für Spiele mit vielen Zügen

Gemessen mit dem Startnetz auf 64 Stellungen aus BlizzardChess (76 erlaubte Züge im Schnitt),
Standardschach und 6 unbekannten Zufallsspielen (bis 108 Züge):

| Suchtiefe bei fester Knotenzahl | 4 000 | 20 000 | 100 000 |
|---|---|---|---|
| bisher (`classic`) – Schnitt | 3,0 | 4,4 | 5,7 |
| bisher – BlizzardChess | 2,0 | 3,0 | 4,6 |
| neu (`standard`) – Schnitt | 5,1 | 7,6 | 10,2 |
| neu – BlizzardChess | 3,5 | 6,1 | 8,4 |

Neu sind: Abtauschbewertung (SEE) zum Sortieren und Kürzen, besseres Zug-Gedächtnis (History mit Bonus
und Malus, Konterzug), logarithmische Reduktion später Züge, Auslassen später ruhiger Züge bei kleiner
Resttiefe, Nullzug, (Reverse) Futility Pruning. Ein Knoten kostet dadurch etwa 25 % mehr Zeit.
**Bei gleicher CPU-Zeit (30 ms je Zug, 192 Partien auf 8 Spielen) gewinnt die neue Suche mit +77 Elo
(95 %: +46 bis +109)**; im Schnitt Tiefe 5,7 statt 4,3, in keinem Spiel schlechter.
Mit `--search classic` rechnet `match` bitgenau wie die alte Fassung.

### Suche und Tempo, Stand 29.11.

**Tempo.** Zugerzeugung, Schachprüfung, Abtauschbewertung, Zugsortierung und Netzberechnung sind
beschleunigt (Nachschlagetabellen statt Division und Brett-Scans, Schachprüfung vom König aus,
Legalitätsprüfung nur wenn nötig, Netz mit Vektorbefehlen, Bewertung in der Merktabelle). **Die Ergebnisse
sind dabei bitgenau gleich geblieben** (`bench`: gleiche Prüfsummen für 37 Spiele). Gemessen auf dem
voll ausgelasteten PC: etwa 40 % mehr Stellungen je Sekunde, mit Netz inklusive Merktabelle mehr.

**Neue Techniken**, jede einzeln gegen die vorige Suche gemessen (600 Partien auf 100 Zufallsspielen,
12 000 Knoten, Regel-Bewertung):

| Technik (`--search standard,…`) | Elo (95 %) | |
|---|---|---|
| `corr` Correction History (Bewertung aus den Suchergebnissen der Partie korrigieren) | +26 (+9 … +42) | übernommen |
| `asp` Aspirationsfenster an der Wurzel | +23 (+7 … +39) | übernommen |
| `iir` ohne Zug aus der Tabelle eine Tiefe weniger | +6 (−11 … +22) | übernommen (siehe unten) |
| `qtt` Merktabelle in der Ruhesuche | +2 (−14 … +18) | verworfen |
| `improving` | −1 (−17 … +15) | verworfen |
| **`corr,asp,iir` zusammen**, Zufallsspiele | **+35** (+18 … +52) | |
| **`corr,asp,iir` zusammen**, Standardschach mit Self-Play-Netz | **+108** (+83 … +134) | |

Pro Knoten kosten sie keine messbare Zeit. Die alte Suche gibt es weiter: `standard,-corr,-asp,-iir`.

## Lernziel und Übernahme

In den Runden 3 und 4 von Standardschach hatte keine Trainingsfassung einen kleineren Fehler auf den
Prüfpartien als das alte Netz – die Pipeline spielte deshalb gar kein Duell. Gemessen (Weitertraining ab
dem Netz von Runde 2 mit den Partien der Runden 2–4, letzte Fassung, je 400 Partien Standardschach
gegen das Netz von Runde 2, 4000 Knoten):

| Anteil Suchwert, Lernrate, Durchgänge | Elo gegen Runde 2 |
|---|---|
| 0,5 · 3e-4 · 6 (wie bisher) | +94 (+63 … +127) |
| 0,75 · 3e-4 · 8 | +118 (+87 … +151) |
| 0,9 · 3e-4 · 8 | +120 (+89 … +154) |
| 1,0 · 3e-4 · 8 | +115 (+84 … +148) |
| 0,9 · 1e-3 · 16 | +123 (+92 … +157) |

**Der Prüffehler sagt die Spielstärke also schlecht voraus.** Seitdem speichert `train` mit
`--keep-last 1` die letzte Fassung, und nur das Duell entscheidet. Als Lernziel zählen jetzt 75 %
Suchwert (`--target-share`).

## Das Fokus-Netz

Bei Spielen mit etwa 100 möglichen Zügen entscheidet die Zugreihenfolge, welche Züge überhaupt tief
angesehen werden. Das Fokus-Netz bewertet jeden Zug **aus den Regeln**: Typ-Netz → 12 Zahlen je Figurenart;
daraus Tabellen je Zielfeld, Startfeld und geschlagener Figur (je Spiel einmal berechnet); dazu 28 Merkmale
des Zuges in der Stellung (Schlag, Zielfeld bedroht/gedeckt, Schach, Drohung/Gabel, Flucht, Feldbonus …).
Wert = kleines Netz mit 16 Neuronen plus ein linearer Anteil. Gelernt wird der Zug, den die Suche wählt
(`gen_data --moves`, `selfplay --moves`, `train_policy`).

Das allgemeine Netz `nets/start.pol` lernte aus 188 000 Stellungen von 971 Zufallsspielen. Auf 20 300
Stellungen aus **nie gesehenen** Spielen (im Schnitt 23 erlaubte Züge):

| Platz des Lehrerzugs | Fokus-Netz | Vergleich |
|---|---|---|
| alle Züge, im Schnitt | **4,74** (1. Platz 31 %, Top 3 59 %) | „Schläge zuerst“: 10,69 |
| nur ruhige Züge (86 % der Stellungen) | **5,05** (Top 3 55 %) | Zufall 11,58 · Faustregel 7,36 (Top 3 62 %) |

In der Suche rechnet es **stufenweise**: erst wenn Tabellenzug, gute Schläge und Killerzüge den Knoten
nicht beendet haben (`pmin` legt die Mindest-Resttiefe fest). Ein Aufruf kostet auf BlizzardChess etwa
40 µs, so viel wie 4–5 Netzbewertungen; das Netz selbst sind davon nur 8 µs, der Rest sind die Merkmale.

Was gemessen wurde (Startnetz, gegen die Suche **ohne** Fokus-Netz mit Sortieren und Kürzen aus der
Tabelle oben, 30 ms CPU-Zeit je Zug auf 8 Spielen):

| Einbau | Ergebnis |
|---|---|
| sortiert und kürzt ab Resttiefe 3, vorsichtige Schwellen (`pmin=3`) | +2 Elo (±33, 192 Partien) – nichts |
| reine Sortierung ohne jedes Kürzen (Tiefe 5, Knotenzahl) | 6–9 % weniger Knoten, Rechenzeit etwa gleich |
| **Fokus** (Voreinstellung): ab Tiefe 1, vom Netz sortiert nur halb so viele ruhige Züge | Auswahl: +22 Elo (±32, 192 Partien). Unabhängige Bestätigung mit neuen Eröffnungen: **+13 Elo (95 %: −5 bis +31, 576 Partien)** |

**Ehrlich eingeordnet:** Die Fokus-Variante liegt vorn, der Vorteil ist aber klein und statistisch noch
nicht gesichert. In der laufenden Suche kennt das Gedächtnis für gute Züge (History, Killer) genau diese
Stellung – es sortiert fast so gut wie das Netz und kostet nichts. Die Merkmale je Zug sind im Verhältnis
zur Bewertung teuer. Aussichtsreich wären billigere Merkmale (inkrementelle Angriffskarten), ein Lehrer
mit tieferer Suche, deutlich mehr Training je Spiel als im [Versuch unten](#womit-die-daten-erzeugt-werden)
(die Pipeline trainiert es in jeder Runde weiter) und längere Bedenkzeiten (dort wiegen die Kosten
weniger).

## Womit die Daten erzeugt werden

Die neue Suche spielt stärker (+77 Elo). Als **Lehrer** für das Bewertungsnetz ist sie aber
schlechter. Gemessen auf zwei Zufallsspielen (Seeds 1000000103 und 1000000111) mit je einer Runde
von rund 20 000 Stellungen ab dem Startnetz, bei etwa gleicher Rechenzeit: `classic`
mit 4000 Knoten gegen `standard` + allgemeines Fokus-Netz mit 3000 Knoten. Die Vergleichspartien
spielen beide Seiten mit `standard`, 4000 Knoten, Elo mit 95 %-Bereich:

| | Spiel A (9×8, 8 Figurenarten) | Spiel B (8×8, 6 Figurenarten) |
|---|---|---|
| Netz aus `classic`-Daten gegen Startnetz | **+70** (+9 … +136), 100 Partien | **+65** (+23 … +109), 200 Partien |
| Netz aus `standard`-Daten gegen Startnetz | +7 (−54 … +68), 100 Partien | +23 (−21 … +66), 200 Partien |
| `standard`-Netz gegen `classic`-Netz | −76 (−123 … −32), 200 Partien | −19 (−61 … +22), 200 Partien |
| Fokus-Netz aus `classic`- gegen aus `standard`-Daten | – | ±0 (±42), 200 Partien |
| Fokus-Netz aus `classic`-Daten gegen das allgemeine | – | −10 (−54 … +33), 200 Partien |

Deshalb erzeugt die Pipeline ihre Daten mit `classic` (`--selfplay-search classic`, Voreinstellung);
gespielt wird weiter mit `standard`. In beiden Spielen sagte schon das Startnetz die `standard`-Daten
besser voraus (Fehler vor dem Training 0,039 gegen 0,042 und 0,024 gegen 0,028), das Training
fand darin wenig Neues. **Warum** die beschneidende Suche schwächere Lernziele liefert, ist nicht
untersucht, ebenso nicht, ob sie mit viel mehr Knoten aufholt. Das je Spiel weitertrainierte
Fokus-Netz war nach einer Runde **nicht messbar besser** als das allgemeine.

### Entschiedene Partien

Eine Self-Play-Partie wird gewertet statt ausgespielt, sobald 5 Halbzüge lang |Wert| über der Schwelle
`--adjudicate` liegt. Gemessen auf 12×12 „madness“ mit trainiertem Netz: je 100.000 Stellungen mit
Schwelle 2500 und 1000, beide Male vom selben Netz aus 8 Epochen trainiert. Die Daten mit 1000 waren in
**26 % weniger Zeit** erzeugt (Partien im Schnitt 110 statt 147 Halbzüge), das Netz daraus holte gegen
das andere **+8 Elo** (95 %: −8 … +25, 1200 Partien, 4000 Knoten). Die Pipeline nimmt deshalb 1000
(`--adjudicate 2500` stellt den alten Wert ein); mit der Regel-Bewertung bleibt es bei 2500. Es ist
**eine** Runde auf **einem** Spiel – über viele Runden ist die Wirkung nicht gemessen. Auf ElonsGame
(20×20) spart die Schwelle nur rund 8 %.

## Sofort-Gegner und Spielstufen

Jedes neue Spiel ist **sofort** spielbar: Die Regel-Bewertung (aus Beweglichkeit und Sonderregeln, `src/encoding.cpp`)
und die Tabellen des Fokus-Netzes entstehen in Millisekunden aus den Regeln, ein Training ist nicht nötig.

**Warum nicht mehr das allgemeine Startnetz?** Gemessen auf 16 Spielen (256 Partien): Bei gleicher
Knotenzahl ist es genauso gut wie die Regel-Bewertung (−3 Elo, je Spiel +112 bis −293). Es rechnet aber
nur halb so schnell, und **bei gleicher Zeit (30 ms je Zug) ist es 72 Elo schwächer** (95 %: −102 bis
−43; auf BlizzardChess −221). Neue Spiele spielen deshalb ohne Netz (`play --net hand`), mit dem
allgemeinen Fokus-Netz. Das Startnetz bleibt der Ausgangspunkt fürs Training. Ein **trainiertes** Netz
wird erst veröffentlicht, wenn es bei gleicher Knotenzahl mindestens +70 Elo gegen die Regel-Bewertung
mit demselben Fokus-Netz holt (`pipeline.net_worth_publishing`); bis dahin spielt die Website mit
Regel-Bewertung und dem trainierten Fokus-Netz.

Für neue Spiele gibt es keine Elo. Maßstäbe (`arena`), gemessen auf Standardschach, BlizzardChess und 6
unbekannten Zufallsspielen, je Gegner 48 Partien (Punkte: Sieg 1, Remis ½; bis 200 Halbzüge). **Patzer**:
Anteil von 136 Stellungen, in denen der Zug laut einem viel tiefer rechnenden Schiedsrichter (60 000
Knoten, Regel-Bewertung) mindestens 2 Bauern verschenkt („grob“: 5 Bauern).

| | Patzer (grob) | gegen Zufall | gegen „schlägt gierig“ | gegen flache Materialsuche (Tiefe 2) | Zeit je Zug (PC) |
|---|---|---|---|---|---|
| bisher: Startnetz, alte Suche, ~0,1 s | 2,2 % (0 %) | 95 % | 92 % | 84 % | ~60 ms |
| **Anfänger** | 11,8 % (1,5 %) | 81 % | 75 % | 18 % | ~1 ms |
| **Mittel** (Voreinstellung) | 2,2 % (0 %) | 94 % | 88 % | 69 % | ~40 ms |
| **Stark** (hier 10 000 Knoten) | 0,0 % (0 %) | 94 % | 94 % | 83 % | volle Bedenkzeit |

* **Anfänger** (`src/levels.cpp`): sieht jeden Zug einen Halbzug weit samt Schlagfolgen und wählt mit viel
  Zufall unter den ordentlichen Zügen. Gewinnt gegen Zufall und Gierige, verliert gegen jemanden, der
  einen Zug vorausdenkt.
* **Mittel**: drei Halbzüge weit, wenig Zufall. Schlägt die flache Materialsuche meist, patzt selten.
* **Stark**: volle Suche in der Bedenkzeit; in den ersten Zügen Abwechslung unter fast gleich guten Zügen.

Gegen die drei schwachen Maßstäbe sind „bisher“ und „Stark“ beide fast am Anschlag (ein Spiel davon endet
immer remis); den Unterschied zeigen Patzerquote und direkte Partien. Der Schiedsrichter rechnet mit der
Regel-Bewertung und ist deshalb mit Spielern ohne Netz eher einig – die Patzerquoten von Anfänger bis
Stark sind darum eher günstig. Gemessen ist das gegen Programme, nicht gegen Menschen.

### Messen: `arena`

```bash
build/arena match    --a "hand level=mittel policy=nets/start.pol" --b "material depth=2" \
                     --game games/2_BlizzardChess.txt --variants 6 --first-seed 1000000100 --pairs 3 --threads 3
build/arena blunders --a "net=nets/round1.gnn nodes=10000" --positions 160
build/arena depth    --a "hand nodes=20000 search=standard"
```

Spieler: `random`, `greedy`, `material depth=D`, `hand`, `net=…`, dazu `policy=…`, `search=classic|standard|…`,
`level=…`. Grenzen: `nodes=` (reproduzierbar) oder `cpu=ms` (Rechenzeit des Threads, so sind Zeitvergleiche
auch auf einem voll ausgelasteten Rechner fair).

## Auf der Webseite dagegen spielen

Unter „Eigene Spiele“ ein Spiel wählen und auf „Gegen den Computer spielen“ klicken, dann die Spielstufe
wählen. Das geht mit jedem Spiel sofort.

- Computergegner installieren: `python3 website/deploy_engine.py variants`
- Nur neu trainierte Netze veröffentlichen: mit `--nets-only`, ohne Neustart der Webseite
- Direkt nach dem Training veröffentlichen: `pipeline.py … --publish`

## Erweiterte Regeln in der Bewertung

Die **Suche** beherrscht alle Regeln des Editors, weil sie denselben Zuggenerator wie die Website nutzt.
Auch die **Regel-Bewertung** und die Eingaben beider Netze kennen die Zusatzregeln (`apply_extended_rules`
in `src/encoding.cpp`). Sie verändern den geschätzten Wert einer Figur. Die Faktoren sind gesetzte
Schätzungen, nicht gemessen:

| Regel | Wirkung auf den Figurenwert (Δ = Wert der neuen Figur minus eigener Wert) |
|---|---|
| Verwandlung beim Ziehen, erzwungen / freiwillig | +0,65 · Δ / +0,6 · max(0, Δ) |
| Verwandlung beim Schlagen, erzwungen / freiwillig | +0,4 · Δ / +0,35 · max(0, Δ) |
| „beliebig“ | es zählt das beste mögliche Ziel |
| darf eigene Figuren schlagen | +4 % des Werts + 5 |
| Sperrfelder / Abwehrfelder | +20 · bzw. +35 · √(Zahl der Felder im Schnitt) |
| Evolution | +0,5 · max(0, Δ) |

Läufe, die vor diesen Eingaben trainiert wurden (163 Eingaben je Figurenart), werden weiter gelesen. Die
neuen Eingaben haben dort Gewicht null. Spiele ohne Zusatzregeln werden bitgenau wie vorher berechnet.

**Beweglichkeit in Spielen mit Sperr- oder Abwehrfeldern (`rules_eval`).** Die Bewertung des Computers *ohne*
Netz (`HandEvaluator`, „Stark ohne Training“, Spiele ohne trainiertes Netz) zählt zusätzlich, wie viele Züge die
eigenen Figuren mehr haben als die gegnerischen: 10 Centibauern je Zug (`VariantTables::wall_mobility`; Bauern
und König zählen nicht). Sperr- und Abwehrfelder nehmen genau solche Züge weg, die Zugerzeugung kennt sie. Der
Vorgabewert der Netze (`handcrafted_eval`) bleibt unverändert, sonst passten die trainierten Netze nicht mehr.
Gemessen auf dem 10x10 mit starkem Schild (120 Partien je Wert, 100 ms je Zug, neue gegen alte Bewertung,
`match --net hand --against hand --walls MOB,PROT --other-walls 0,0`): Gewicht 4 → +67 Elo, 8 → +95, 12 → +114,
16 → +86; mit anderen Eröffnungen noch einmal 8 → +92. Ein Zuschlag für Figuren *auf* gesperrten Feldern
(`wall_protect`) war schlechter (−47 Elo) und ist aus. In 40 zufälligen Spielen mit Zusatzregeln gab Gewicht 4
−11 Elo (±37), also kein Unterschied. Spiele ohne solche Felder sind unverändert (`test_rules_eval`).

## Einblicke (`insights.json`)

Nach dem Training berechnet `insights` aus dem besten Netz und den Partien der letzten Runden:

- gelernte Figurenwerte insgesamt und für Eröffnung (Material über 75 %), Mittelspiel und Endspiel
  (höchstens 35 %);
- je Figur und Phase eine Feld-Karte: wie viel besser das Netz die Figur dort bewertet als im
  Durchschnitt aller Felder, dazu wie oft sie dort stand;
- Beweglichkeit und Zahl je Figur, Materialvorsprung → erzielte Punkte, beste erste Züge.

`pipeline.py` ergänzt Trainingsverlauf und Partiestatistik. Die Datei liegt neben dem Netz und wird mit
veröffentlicht; die Website zeigt sie unter „Info zum Training“. Nur die Einblicke neu berechnen:
`python3 pipeline.py --site-game Standardschach --insights --publish`. Die Werte sind, was **dieses** Netz
gelernt hat, kein bewiesenes Wissen über das Spiel.

## Stärke in Standardschach

`chess_elo.py` gibt der allgemeinen Engine Standardschach als gewöhnliche Spielbeschreibung (wie jedes
Spiel aus dem Editor). Sie spielt gegen Stockfish auf festen `UCI_Elo`-Stufen, beide mit gleicher
Bedenkzeit. Gemessen mit 500 ms je Zug und je 48 Partien (16 je Stufe, feste Eröffnungen mit beiden
Farben):

| Stand | Elo (95 %) |
|---|---|
| Regel-Bewertung, ohne Training | 2053 ±123 |
| Netz aus 2 Runden Self-Play, alte Suche | 2163 ±114 |
| besseres Netz, neue Suche und höheres Tempo | **2444 ±109** |

```bash
python3 chess_elo.py --net hand
python3 chess_elo.py --net runs/<Spiel>/best.gnn --levels 2200,2400,2600
```

Die Zahlen gelten auf der **`UCI_Elo`-Skala von Stockfish** bei dieser Bedenkzeit auf diesem PC. Stockfish
hat die Skala bei längeren Bedenkzeiten geeicht, und sie ist keine Wertung gegen Menschen. Auf dem Pi
rechnet die Engine langsamer. Die Ergebnisse liegen unter `measurements/`.

## Grenzen

- Das Duell mit 200 Partien erkennt nur Unterschiede ab etwa 50 Elo sicher. Verlässlicher ist der Verlauf
  „gegen Startnetz“ über mehrere Runden.
- Bei Spielen mit fast nur Remis lernt das Netz vor allem aus den Suchwerten. Die Pipeline weist darauf
  hin.
- Ein Netz wird immer für genau ein Spiel weitertrainiert. Das Startnetz `nets/round1.gnn` stammt aus
  Zufallsspielen (`run_pipeline.sh`).
