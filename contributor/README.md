# ToMateTo-Helfer

Ein Programm, mit dem jeder dem Projekt Rechenleistung leihen kann – ohne Technikkenntnisse.
Es erzeugt auf dem eigenen Rechner Rätsel für die Spiele der Website und schickt sie ein.

## Für Helfer

1. Programm von der [Mithelfen-Seite](https://tomateto-chess.com/contribute) laden und starten
   (Windows: `ToMateTo-Helfer.exe`). Es öffnet sich eine Seite im Browser.
2. **Verbinden**: Das Programm zeigt einen Code, den du auf tomateto-chess.com/contribute (angemeldet) eingibst.
3. Spiel und Dauer wählen, **Starten**, am Ende **Absenden**. Danach kommt eine Dankesmeldung.

## Für Programmierer

```bash
python3 contributor/helper.py            # braucht cmake + C++-Compiler (baut beim ersten Start)
python3 contributor/helper.py --server http://localhost:8080
```

Die `.exe` baut `.github/workflows/helper-windows.yml` (Actions → *Run workflow*).
Zugriffe: nur ausgehende Verbindungen zur Website; die lokale Seite hört nur auf 127.0.0.1 und
verlangt ein Zufallstoken. Der Schlüssel liegt in `~/.tomateto-helper/state.json`.

## Wie die Website sich absichert (website/contrib.py)

* **Kopplung statt Passwort**: Code im Programm → auf der Website bestätigen → Schlüssel (nur der Hash
  liegt auf dem Server, höchstens 5 Rechner je Konto, jederzeit widerrufbar).
* **Prüfaufgabe**: Vor dem Einsenden muss der Rechner drei Rätsel lösen, deren Lösung der Server kennt –
  ein Rechner ohne funktionierende Engine kann nichts einreichen (24 h gültig).
* **Nachspielen**: Jede eingereichte Zugfolge wird mit den Spielregeln durchgespielt: legale Züge, Lösung
  endet im Matt, bei Matt in 1 werden *alle* Mattzüge bestimmt (höchstens 3), ein längeres Rätsel darf kein
  schnelleres Matt haben. Rätsel mit mehr als einem Zug sind als „ungeprüft“ (Eindeutigkeit) markiert.
* **Grenzen**: 10 Rätsel je Anfrage, 300 je Tag und Konto, 5000 je Spiel; Konten (keine Gäste), Gesperrte
  werden abgewiesen. Jedes Rätsel speichert, von wem es kommt (`puzzles.contributor`); der Betreiber kann alle
  eines Konten entfernen (`Contrib.remove_all`).

## Noch nicht enthalten

Turnier-Partien und Engine-Training als Beitrag: Der Server kann Partien mit den Regeln vollständig prüfen
(Zugfolge nachspielen); trainierte Netze lassen sich dagegen nicht automatisch beurteilen und müssten erst
gegen das aktuelle Netz spielen, bevor sie angenommen werden. Beides ist im Programm als „kommt bald“
sichtbar.
