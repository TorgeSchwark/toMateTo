#!/bin/bash
cd /home/MyProjects/toMateTo/nnue-chess/generalized
OUT=/tmp/ladder.log
: > $OUT
for pair in "2 1" "3 2" "4 3" "5 4" "6 5" "7 6" "8 7" "3 1" "5 3" "7 5" "8 6"; do
  set -- $pair
  echo "== l$1 vs l$2" >> $OUT
  build/arena match --a "hand level=l$1 cpu=200" --b "hand level=l$2 cpu=200" --game games/2_BlizzardChess.txt --variants 8 --first-seed 1000000100 --pairs 6 --threads 4 2>&1 | grep -E "ERGEBNIS|Dauer" >> $OUT
done
echo FERTIG >> $OUT
