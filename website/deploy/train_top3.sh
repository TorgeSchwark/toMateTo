#!/usr/bin/env bash
# Auf dem Laptop (in WSL): Top 3 vom Pi holen, ueber Nacht trainieren, Netze
# zurueck auf den Pi. Alle Optionen: python3 website/deploy/train_top3.py -h
#
#     bash website/deploy/train_top3.sh pi@raspberrypi.local [--hours 8]
#     bash website/deploy/train_top3.sh --status
set -euo pipefail
exec python3 -u -B "$(dirname "${BASH_SOURCE[0]}")/train_top3.py" "$@"
