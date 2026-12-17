cd /home/MyProjects/toMateTo/nnue-chess/generalized
cmake --build build -j4 --target arena 2>&1 | tail -2
for pair in "6 5" "7 6"; do set -- $pair
 echo "== l$1 vs l$2"
 build/arena match --a "hand level=l$1 cpu=200" --b "hand level=l$2 cpu=200" --game games/2_BlizzardChess.txt --variants 8 --first-seed 1000000100 --pairs 6 --threads 4 2>&1 | grep -E "ERGEBNIS"
done; echo FERTIG
