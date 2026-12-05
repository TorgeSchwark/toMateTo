#!/usr/bin/env bash
# Eine komplette Runde: Daten erzeugen -> trainieren -> gegen die
# Handbewertung auf neuen Spielen testen.
#
#   ./run_pipeline.sh NAME [MINUTEN_DATEN] [THREADS]
#   ./run_pipeline.sh runde3 30 14
#
# Spaetere Runden koennen mit einem Netz als Lehrer spielen und alle bisher
# erzeugten Daten mitbenutzen:
#   TEACHER=nets/runde2.gnn ./run_pipeline.sh runde3 30 14
set -euo pipefail
cd "$(dirname "$0")"

NAME="${1:?Aufruf: ./run_pipeline.sh NAME [MINUTEN] [THREADS]}"
MINUTES="${2:-20}"
THREADS="${3:-$(($(nproc) - 2))}"
[[ -e "data/$NAME.bin" ]] && { echo "data/$NAME.bin gibt es schon - anderen Namen waehlen." >&2; exit 1; }

cmake -S . -B build > /dev/null
cmake --build build -j "$THREADS" > build/last_build.log || { tail -n 30 build/last_build.log; exit 1; }
./build/test_gnn > build/last_tests.log || { grep -E 'FAIL' build/last_tests.log; exit 1; }

# Jede Runde bekommt eigene Zufallsspiele (alle unter 1 Milliarde: die Spiele
# ab 1 000 000 000 bleiben fuer die Tests reserviert).
ROUND_FILES=(data/*.variants)
FIRST_SEED=$(( 1 + 10000000 * $( [[ -e "${ROUND_FILES[0]}" ]] && echo ${#ROUND_FILES[@]} || echo 0 ) ))

echo "== Daten: $MINUTES Minuten, $THREADS Threads, ab Seed $FIRST_SEED"
./build/gen_data --out "data/$NAME" --minutes "$MINUTES" --threads "$THREADS" --games 4 --depth 3 \
    --first-seed "$FIRST_SEED" ${TEACHER:+--net "$TEACHER"}

echo "== Training mit allen Daten"
DATA_ARGS=()
for file in data/*.variants; do DATA_ARGS+=(--data "${file%.variants}"); done
mkdir -p nets
./build/train "${DATA_ARGS[@]}" --out "nets/$NAME.gnn" --epochs "${EPOCHS:-14}" --threads "$THREADS"

echo "== Test auf Spielen, die im Training nie vorkamen (50 ms je Zug)"
./build/match --net "nets/$NAME.gnn" --variants 100 --pairs 1 --movetime-ms 50 --threads "$THREADS"
