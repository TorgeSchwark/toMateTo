# NNUE-Training auf der Grafikkarte (PyTorch)

Trainiert die Netze der Engine auf der GPU und exportiert sie in das
`.nnue`-Format, das die C++-Engine direkt lädt.

## Ablauf

```bash
cd nnue-chess

# 1. Stellungen aus Partien erzeugen (läuft im Hintergrund, fortsetzbar)
./gen_resume.sh ToMateTo6_games 100000000 8 12      # Name, Anzahl, Tiefe, Threads
python3 gen_progress.py                              # Fortschritt und Restzeit

# 2. in das Binärformat umwandeln (100 Mio. in etwa 1 Minute)
cd training_torch
g++ -O3 -std=c++20 -o data/dataset_to_bin dataset_to_bin.cpp
mkdir -p data/games && data/dataset_to_bin data/games 16 ../ToMateTo6_games.dataset

# 3. trainieren
../.venv/bin/python train_nnue.py --data data/games --run runs/games

# 4. rechnet die Engine dasselbe wie PyTorch?
../.venv/bin/python parity.py --run runs/games --data data/games

# 5. im Spiel gegen die bisherigen Netze (gleiche Engine, feste Tiefe)
cd ../investigation
python3 match.py --a dev:official@training_torch/runs/games/net.txt --b dev:official \
    --depth 8 --openings 200 --threefold --games 200 --workers 4 --out data/netzvergleich.jsonl
```

`runs/<Name>/net.txt` enthält den Aufruf zum Laden (`--net-buckets …`).
Er funktioniert mit `strength_match`, `nnue_uci` und
`website/deploy_engine.py nnue`.

## Was das Netz anders macht als die fünf einzelnen Netze

- **Eine gemeinsame erste Schicht** (HalfKP, 40960 × 512). So lernt sie aus
  allen Stellungen. Dahinter liegen **8 Ausgänge** für je 4 Figurenzahlen.
  Exportiert werden 8 Dateien mit gleicher erster Schicht. Die Engine braucht
  dafür keine Änderung.
- **Gemeinsame Anteile je (Figur, Feld)** über alle Königsfelder
  („factorization“). Seltene Königsstellungen lernen so schneller.
- Beim Training wird **genau dort gerundet, wo die Ganzzahl-Engine rundet.**
  `parity.py` prüft das an echten Stellungen gegen die Engine.
- Das Ziel mischt Suchwert und Spielergebnis (`--eval-share 0.75`).
  Stellungen ohne Ergebnis, etwa aus alten Datensätzen, zählen nur mit
  Suchwert.

## Gemessen (28.11.2026, RTX 3080 Ti Laptop)

- etwa 0,3 bis 0,6 Millionen Stellungen pro Sekunde, abhängig davon, ob
  nebenbei die CPU belegt ist. 800 Millionen Trainingsschritte dauern etwa
  43 Minuten.
- Auf dem **alten** Datensatz `ToMateTo5_data` trainiert (`runs/walk100_b8`):
  gegen die fünf alten Netze **+56 Elo** (95 %: +17 bis +97, 200 Partien,
  feste Tiefe 8). Das ist derselbe Datensatz, der Gewinn kommt also allein aus
  Aufbau und Training. Der Prüffehler sank nach etwa 5 Durchläufen nicht
  weiter, während der Trainingsfehler weiter fiel: Mehr verschiedene Daten
  sind der nächste Schritt.

## WSL und CUDA

Auf diesem Rechner liegt in WSL zusätzlich ein **Linux**-NVIDIA-Treiber
(Paket `libnvidia-compute-580`, vermutlich mit dem CUDA-Toolkit installiert).
NVIDIA rät unter WSL davon ab: Der Windows-Treiber lädt dann eine unpassende
`libnvidia-ptxjitcompiler`, und PyTorch stürzt beim ersten GPU-Zugriff ab.
`wsl_cuda.py` lädt vorher die passende Datei, nur für den eigenen Prozess.
Jedes Skript hier importiert es vor `torch`. Am System wird nichts geändert.

PyTorch liegt in `nnue-chess/.venv` (nicht in git):
`python3 -m venv .venv && .venv/bin/pip install torch`.
