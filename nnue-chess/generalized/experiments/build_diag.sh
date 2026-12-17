#!/bin/bash
# Baut diag_draws ohne CMake-Aenderung (eigener Ordner, stoert die laufende Pipeline nicht).
set -e
HERE="$(cd "$(dirname "$0")/.." && pwd)"
VMG="$HERE/../../variant_movegen/src"
OUT="${1:-/home/MyProjects/work_elon/build}"
mkdir -p "$OUT"
nice -n 10 g++ -O2 -std=c++20 -pthread -I"$HERE/src" -I"$VMG" \
  "$HERE/experiments/diag_draws.cpp" \
  "$HERE/src/encoding.cpp" "$HERE/src/tactics.cpp" "$HERE/src/policy.cpp" "$HERE/src/search.cpp" \
  "$HERE/src/levels.cpp" "$HERE/src/analyse.cpp" "$HERE/src/games.cpp" "$VMG/movegen.cpp" "$VMG/standard.cpp" \
  -o "$OUT/diag_draws"
echo "gebaut: $OUT/diag_draws"
