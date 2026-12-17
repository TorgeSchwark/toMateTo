# ToMateTo-Worker – Rechenleistung leihen

Wer das Repository hat, kann dem Server (z. B. tomateto.win) die Kerne seines Rechners zur Verfügung stellen.
Der Server schickt dann Rechenaufgaben an den Worker, statt sie selbst (auf dem Raspberry Pi) zu rechnen:

* Züge der Computergegner in **eigenen Spielen** (alle Stufen),
* **Analysen** und **Engine-Duelle** für eigene Spiele.

*(Noch nicht: Schach mit dem NNUE-Netz – dafür müssten die Netze der Schach-Engine ebenfalls übertragen werden.)*

## Starten

```bash
python3 worker/tomateto_worker.py --server https://tomateto.win --threads 16
```

* Beim ersten Start wird das Rechenprogramm gebaut (cmake + C++-Compiler nötig, einige Minuten) und der Worker meldet sich an.
* Der Betreiber muss ihn auf der **Admin-Seite** („Fremde Rechner“) freigeben. Vorher bekommt er keine Arbeit.
* `--threads` ist die Obergrenze; `--per-job` bestimmt die Threads je Zug (Standard: halb so viele, höchstens 8 –
  bei 16 Threads also 2 Aufgaben mit je 8 Threads).
* Es werden nur ausgehende Verbindungen aufgebaut; am Router ist nichts freizugeben.
* Beenden mit Strg+C. Der Server rechnet selbst weiter, sobald kein Worker mehr da ist oder einer zu langsam antwortet.

## Sicherheit

* Der Worker führt nur das selbst gebaute Rechenprogramm aus, mit Regeln, Zugliste und Stufe als Eingabe – keine Nutzerdaten.
* Netze lädt er vom Server und prüft die Prüfsumme. Das Token (`worker/state.json`) gehört nur dir.
* Der Server prüft jeden Zug eines Workers wie jeden anderen auf Legalität. Freigegeben werden sollten nur Rechner,
  denen der Betreiber vertraut: Ein Worker könnte absichtlich schwache Züge oder falsche Analysen liefern.
* Hat der Worker einen anderen Programmstand als der Server (`git pull` fehlt), bekommt er keine Arbeit.
