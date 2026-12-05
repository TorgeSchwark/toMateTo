#!/usr/bin/env bash
# Auf dem PC (in WSL) ausfuehren: kopiert alle Quelltexte, die der Pi zum
# Bauen braucht.
#
#     bash website/deploy/push_to_pi.sh pi@raspberrypi.local [ZIELORDNER]
#
# Es wird nichts geloescht (kein --delete). Veroeffentlichte Engine-Versionen
# und die Datenbank auf dem Pi (website/runtime) bleiben unberuehrt.
# Netze und Tablebases sind gross und werden separat kopiert (siehe README).
set -euo pipefail

TARGET="${1:?Aufruf: push_to_pi.sh benutzer@host [zielordner]}"
DESTINATION="${2:-toMateTo}"
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

rsync -avz --relative \
    --exclude 'runtime/' --exclude '__pycache__/' --exclude 'build/' --exclude '.venv/' \
    --exclude 'generalized/data/' --exclude 'generalized/runs/' --exclude 'generalized/transfer/' \
    website variant_movegen toMateTo_engine \
    nnue-chess/engine nnue-chess/include nnue-chess/third_party nnue-chess/tests \
    nnue-chess/generalized \
    "$TARGET:$DESTINATION/"

# Trainierte Netze der eigenen Spiele. Sie kommen nach runs/<Spiel>/incoming/:
# Der Pi uebernimmt sie nur, wenn darin MEHR Training steckt als in seinem
# eigenen Stand (er trainiert selbst weiter). Netze und Verlauf, keine Partien.
for run in nnue-chess/generalized/runs/*/; do
    run=${run%/}
    name=$(basename "$run")
    [[ -f "$run/state.json" && "$name" != *-quick && "$name" != _* ]] || continue
    files=()
    for file in state.json game.txt game.names history.csv best.gnn best.pol nets/start.gnn nets/start.pol insights.json; do
        [[ -f "$run/$file" ]] && files+=("$run/./$file")
    done
    ssh "$TARGET" "mkdir -p '$DESTINATION/$run/incoming'"
    rsync -avz --relative "${files[@]}" "$TARGET:$DESTINATION/$run/incoming/"
done

echo
echo "Fertig. Auf dem Pi die Netze veroeffentlichen:"
echo "    cd $DESTINATION/website && python3 deploy_engine.py variants"
