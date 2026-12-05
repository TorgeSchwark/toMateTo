#!/usr/bin/env bash
# Starts (or resumes) a gen_data dataset generation and keeps it going: if the
# process dies (crash, OOM kill, ...) it is restarted with --resume, which
# keeps everything already in <NAME>.dataset and only generates the rest.
# THREADS limits how many cores are used (default 0 = all). If the whole WSL VM
# goes down this script dies with it - just run it again, it picks up from the
# file.
#
# Usage: ./gen_resume.sh [NAME] [SAMPLES] [DEPTH] [THREADS]
#        ./gen_resume.sh ToMateTo5_data 100000000 7 0    (the defaults)
# Stop:  pkill -f gen_resume.sh; pkill -f 'full_cycle --mode gen_data --name NAME'
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

NAME="${1:-ToMateTo5_data}"
SAMPLES="${2:-100000000}"
DEPTH="${3:-7}"
THREADS="${4:-0}"
LOG="gen_${NAME}.log"

if [[ "${GEN_RESUME_CHILD:-}" != "1" ]]; then
    # Detach from the calling shell so closing the terminal doesn't kill it.
    GEN_RESUME_CHILD=1 setsid nohup "$0" "$NAME" "$SAMPLES" "$DEPTH" "$THREADS" >>"$LOG" 2>&1 < /dev/null &
    echo "gen_resume started in background (pid $!), log: nnue-chess/$LOG"
    exit 0
fi

while true; do
    echo "== $(date '+%F %T') starting/resuming $NAME (depth $DEPTH, target $SAMPLES) =="
    ./build/full_cycle --mode gen_data --name "$NAME" --depth "$DEPTH" --samples "$SAMPLES" --threads "$THREADS" --resume
    code=$?
    if [[ $code -eq 0 ]]; then
        echo "== $(date '+%F %T') finished =="
        exit 0
    fi
    echo "== $(date '+%F %T') full_cycle exited with $code - retrying in 10s =="
    sleep 10
done
